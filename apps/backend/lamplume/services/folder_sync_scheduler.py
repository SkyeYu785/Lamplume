"""In-process scheduler for automatic folder synchronization.

Enabled folder sources are scanned once at startup and then on a configurable
interval. Manual syncs still go through the same job table and execution lock,
so scheduled and manual work never overlap.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any

from .. import db
from ..config import get_settings
from . import sources

logger = logging.getLogger(__name__)

# Failure backoff: 1 minute, 5 minutes, then 30 minutes.
_BACKOFF_SECONDS = (60.0, 300.0, 1800.0)
# Wake at least this often so wall-clock sleep/resume and manual job completion
# are noticed without busy polling.
_MAX_WAIT_SECONDS = 30.0
_BLOCKED_WAIT_SECONDS = 5.0


def _parse_iso(value: Any) -> float | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _format_iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat(timespec="seconds")


class FolderSyncScheduler:
    def __init__(
        self,
        interval_seconds: float | None = None,
        startup_ids: set[str] | None = None,
    ) -> None:
        self._interval_override = interval_seconds
        self._startup_ids: set[str] = set(startup_ids or ())
        self._states: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ #
    # lifecycle
    # ------------------------------------------------------------------ #
    def start(self) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return False
        settings = get_settings()
        if not settings.folder_sync_auto_enabled:
            logger.info("folder auto-sync scheduler is disabled")
            return False
        try:
            rows = db.query_all(
                "SELECT id FROM folder_sources WHERE enabled = 1 ORDER BY created_at"
            )
            startup_ids = {str(row["id"]) for row in rows}
        except Exception:  # noqa: BLE001 - startup must not fail on schedule priming
            logger.warning("failed to prime folder auto-sync sources", exc_info=True)
            startup_ids = set()
        with self._lock:
            self._startup_ids = startup_ids
            self._states = {}
        self._stop.clear()
        self._wake.clear()
        thread = threading.Thread(
            target=self._run, name="lamplume-folder-scheduler", daemon=True
        )
        self._thread = thread
        thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)

    def notify(self) -> None:
        self._wake.set()

    # ------------------------------------------------------------------ #
    # status
    # ------------------------------------------------------------------ #
    def next_scan_at(self, source_id: str) -> str | None:
        with self._lock:
            state = self._states.get(source_id)
            if not state:
                return None
            due = state.get("next_due")
        return _format_iso(float(due)) if due is not None else None

    # ------------------------------------------------------------------ #
    # scheduling internals
    # ------------------------------------------------------------------ #
    def _interval_seconds(self) -> float:
        if self._interval_override is not None:
            return max(1.0, float(self._interval_override))
        return float(max(1, get_settings().folder_sync_interval_minutes) * 60)

    def _refresh_states(self, rows: list[dict[str, Any]], now: float) -> None:
        enabled = {str(row["id"]): row for row in rows if row.get("enabled")}
        interval = self._interval_seconds()
        with self._lock:
            for source_id in list(self._states):
                if source_id not in enabled:
                    del self._states[source_id]
            for source_id, row in enabled.items():
                last_scan = _parse_iso(row.get("last_scan_at")) or 0.0
                state = self._states.get(source_id)
                if state is not None:
                    # A manual sync (or another runner) advanced last_scan_at;
                    # push the next scheduled check out instead of immediately
                    # firing a redundant no-op scan.
                    if last_scan > float(state.get("seen_last_scan") or 0.0):
                        state["seen_last_scan"] = last_scan
                        state["failures"] = 0
                        state["next_due"] = last_scan + interval
                        state["trigger"] = "scheduled"
                    continue
                if source_id in self._startup_ids:
                    self._startup_ids.discard(source_id)
                    self._states[source_id] = {
                        "next_due": now,
                        "trigger": "startup",
                        "failures": 0,
                        "seen_last_scan": last_scan,
                    }
                    continue
                due = (last_scan + interval) if last_scan else now
                self._states[source_id] = {
                    "next_due": due,
                    "trigger": "scheduled",
                    "failures": 0,
                    "seen_last_scan": last_scan,
                }

    def run_due_once(self, now: float | None = None) -> str | None:
        """Run at most one due source synchronously; returns the job id."""
        current = time.time() if now is None else float(now)
        try:
            rows = db.query_all(
                "SELECT id, enabled, last_scan_at FROM folder_sources ORDER BY created_at"
            )
        except Exception:  # noqa: BLE001 - e.g. database temporarily locked
            logger.warning("folder auto-sync scheduler failed to list sources", exc_info=True)
            return None
        self._refresh_states(rows, current)
        with self._lock:
            candidates = sorted(
                (float(state["next_due"]), source_id)
                for source_id, state in self._states.items()
                if float(state["next_due"]) <= current
            )
        for _due, source_id in candidates:
            if self._stop.is_set():
                return None
            if sources.active_folder_sync_job(source_id) is not None:
                continue
            with self._lock:
                state = self._states.get(source_id)
                if state is None:
                    continue
                trigger = str(state.get("trigger") or "scheduled")
            try:
                job = sources.begin_folder_sync_job(source_id, trigger=trigger)
            except KeyError:
                continue
            if job is None:
                continue
            try:
                sources.run_folder_sync_job(source_id, job["id"])
            except Exception:  # noqa: BLE001 - runner normally records failures itself
                logger.warning(
                    "folder auto-sync job %s crashed", job["id"], exc_info=True
                )
            row = db.query_one(
                "SELECT status FROM folder_sync_jobs WHERE id = ?", (job["id"],)
            )
            status = str(row["status"]) if row is not None else "failed"
            finished = time.time()
            with self._lock:
                state = self._states.get(source_id)
                if state is not None:
                    if status == "failed":
                        failures = int(state.get("failures") or 0) + 1
                        state["failures"] = failures
                        state["next_due"] = finished + _BACKOFF_SECONDS[
                            min(failures - 1, len(_BACKOFF_SECONDS) - 1)
                        ]
                    else:
                        state["failures"] = 0
                        state["next_due"] = finished + self._interval_seconds()
                        state["seen_last_scan"] = max(
                            float(state.get("seen_last_scan") or 0.0), finished
                        )
                    state["trigger"] = "scheduled"
            return str(job["id"])
        return None

    def _wait_timeout(self) -> float:
        now = time.time()
        with self._lock:
            dues = [float(state["next_due"]) for state in self._states.values()]
        if not dues:
            return _MAX_WAIT_SECONDS
        if any(due <= now for due in dues):
            # Due sources are blocked by an active job; re-check shortly.
            return _BLOCKED_WAIT_SECONDS
        return max(0.5, min(min(dues) - now, _MAX_WAIT_SECONDS))

    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                worked = False
                try:
                    worked = self.run_due_once() is not None
                except Exception:  # noqa: BLE001 - keep the scheduler alive
                    logger.warning("folder auto-sync scheduler tick failed", exc_info=True)
                if worked:
                    continue
                self._wake.wait(timeout=self._wait_timeout())
                self._wake.clear()
        finally:
            try:
                db.close_conn()
            except Exception:  # noqa: BLE001
                pass


_scheduler = FolderSyncScheduler()


def start() -> bool:
    return _scheduler.start()


def stop() -> None:
    _scheduler.stop()


def notify() -> None:
    _scheduler.notify()


def next_scan_at(source_id: str) -> str | None:
    return _scheduler.next_scan_at(source_id)


def get_scheduler() -> FolderSyncScheduler:
    return _scheduler
