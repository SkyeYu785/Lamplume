"""API key authentication for the local service.

When ``LAMPLUME_API_KEY`` is configured (the desktop launcher always sets it),
every ``/v1/*`` request except the loopback-only console session endpoint must
carry ``Authorization: Bearer <key>`` (or ``X-API-Key``).  Health probes, OpenAPI
docs and the static console assets stay public.

Standalone runs without ``LAMPLUME_API_KEY`` keep authentication disabled so
existing CLI usage and tests remain compatible.
"""

from __future__ import annotations

import os
import secrets
import threading
from typing import Optional
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from starlette.responses import JSONResponse

SESSION_PATH = "/v1/console/session"
CONTROL_PATH = "/internal/auth/key"
PUBLIC_PATHS = frozenset({"/health", "/health/live", "/health/ready"})

_lock = threading.Lock()
_api_key: Optional[str] = (os.getenv("LAMPLUME_API_KEY") or "").strip() or None
_control_token: str = (os.getenv("LAMPLUME_CONTROL_TOKEN") or "").strip()

router = APIRouter()


class ApiKeyUpdate(BaseModel):
    api_key: str


def current_api_key() -> Optional[str]:
    with _lock:
        return _api_key


def set_api_key(value: Optional[str]) -> None:
    global _api_key
    cleaned = (value or "").strip()
    with _lock:
        _api_key = cleaned or None


def current_control_token() -> str:
    with _lock:
        return _control_token


def set_control_token(value: Optional[str]) -> None:
    global _control_token
    with _lock:
        _control_token = (value or "").strip()


def requires_api_key(method: str, path: str) -> bool:
    if method.upper() == "OPTIONS":
        return False
    if current_api_key() is None:
        return False
    if path in PUBLIC_PATHS or path == SESSION_PATH:
        return False
    return path == "/v1" or path.startswith("/v1/")


def is_authorized(request: Request) -> bool:
    expected = current_api_key()
    if expected is None:
        return True
    header = request.headers.get("authorization", "")
    scheme, _, credentials = header.partition(" ")
    token = credentials.strip() if scheme.lower() == "bearer" else ""
    if not token:
        token = request.headers.get("x-api-key", "").strip()
    return bool(token) and secrets.compare_digest(token, expected)


def _host_only(value: str) -> str:
    host = value.strip().lower()
    if not host:
        return ""
    if host.startswith("["):
        end = host.find("]")
        return host[1:end] if end > 0 else host
    return host.split(":", 1)[0]


def _is_loopback_host(host: str) -> bool:
    return host in {"127.0.0.1", "localhost", "::1", "::ffff:127.0.0.1"}


def _origin_is_local(request: Request) -> bool:
    origin = request.headers.get("origin")
    if not origin:
        return True
    parsed = urlparse(origin)
    return _is_loopback_host((parsed.hostname or "").lower())


def is_loopback_request(request: Request) -> bool:
    client = request.client
    if client is None or not _is_loopback_host(client.host.strip().lower()):
        return False
    host_header = request.headers.get("host", "")
    if not _is_loopback_host(_host_only(host_header)):
        return False
    return _origin_is_local(request)


@router.get(SESSION_PATH, include_in_schema=False)
def console_session(request: Request):
    if not is_loopback_request(request):
        raise HTTPException(status_code=403, detail="仅允许本机访问")
    key = current_api_key()
    if key is None:
        raise HTTPException(status_code=404, detail="未启用 API Key 鉴权")
    return JSONResponse({"api_key": key}, headers={"Cache-Control": "no-store"})


@router.post(CONTROL_PATH, include_in_schema=False)
def update_api_key(payload: ApiKeyUpdate, request: Request):
    if not is_loopback_request(request):
        raise HTTPException(status_code=403, detail="仅允许本机访问")
    expected = current_control_token()
    provided = request.headers.get("x-lamplume-control-token", "").strip()
    if not expected or not provided or not secrets.compare_digest(provided, expected):
        raise HTTPException(status_code=403, detail="控制令牌无效")
    new_key = payload.api_key.strip()
    if len(new_key) < 16:
        raise HTTPException(status_code=400, detail="API Key 长度不足")
    set_api_key(new_key)
    return {"ok": True}
