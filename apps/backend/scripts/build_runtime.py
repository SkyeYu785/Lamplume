"""Build the self-contained Python runtime for the desktop app.

The runtime is a python-build-standalone CPython distribution (downloaded by
``uv``) plus every Python dependency of Lamplume (including Chroma) installed
into its site-packages.  Tauri ships the resulting ``runtime/`` folder as a
resource, so the installed app never needs a system Python or pip.

Supports Windows x64 and macOS/Linux (arm64/x64).

Usage (from the repo root):

    uv run python apps/backend/scripts/build_runtime.py
    # or
    .venv/bin/python apps/backend/scripts/build_runtime.py              # macOS / Linux
    .venv\\Scripts\\python.exe apps\\backend\\scripts\\build_runtime.py    # Windows

By default the script is incremental: an existing ``runtime/`` reuses the
Python distribution, and only reinstalls dependencies when ``pyproject.toml``
changed; otherwise it just refreshes the local ``lamplume`` package.  Pass
``--force`` to rebuild the runtime from scratch.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parents[1]
RUNTIME = REPO_ROOT / "apps" / "desktop" / "runtime"
STATE_FILE = RUNTIME / ".lamplume-runtime-state.json"
PYTHON_SERIES = "3.12"
IS_WINDOWS = sys.platform == "win32"
PYTHON_EXE = Path("python.exe") if IS_WINDOWS else Path("bin") / "python3"
SITE_PACKAGES = (
    Path("Lib") / "site-packages"
    if IS_WINDOWS
    else Path("lib") / f"python{PYTHON_SERIES}" / "site-packages"
)

# Optional extras bundled into the desktop runtime so the installed app works
# out of the box (OCR for images and scanned PDFs).
RUNTIME_EXTRAS = ("ocr",)
INSTALL_TARGET = "." + "".join(f"[{extra}]" for extra in RUNTIME_EXTRAS)

# Chroma declares these as hard dependencies, but the embedded PersistentClient
# path used by Lamplume never imports them (they only serve server-side
# kubernetes discovery, Chroma's bundled ONNX default embedder, and
# HuggingFace embedding functions).  Keep the list here so it is easy to audit.
# ``onnxruntime`` is intentionally NOT trimmed because RapidOCR needs it.
TRIM_SITE_PACKAGES = (
    "kubernetes",
    "tokenizers",
    "huggingface_hub",
    "hf_xet",
)

# GUI / interactive stdlib pieces that a headless FastAPI service never uses.
TRIM_STDLIB = (
    (
        "tcl",
        "Lib/tkinter",
        "Lib/idlelib",
        "Lib/turtledemo",
        "Lib/ensurepip",
        "DLLs/_tkinter.pyd",
        "tcl86t.dll",
        "tk86t.dll",
    )
    if IS_WINDOWS
    else (
        f"lib/python{PYTHON_SERIES}/tkinter",
        f"lib/python{PYTHON_SERIES}/idlelib",
        f"lib/python{PYTHON_SERIES}/turtledemo",
        f"lib/python{PYTHON_SERIES}/ensurepip",
        f"lib/python{PYTHON_SERIES}/test",
        "lib/tcl8.6",
        "lib/tk8.6",
        "lib/itcl4.2.2",
        "lib/thread2.8.6",
    )
)


def run(command: list[str], *, cwd: Path = BACKEND_ROOT) -> None:
    print("+", " ".join(command), flush=True)
    subprocess.run(command, cwd=cwd, check=True)


def find_managed_python(uv: str, series: str) -> Path:
    raw = subprocess.check_output(
        [uv, "python", "list", "--only-installed", "--managed-python", "--output-format", "json"],
        text=True,
    )
    entries = json.loads(raw)
    prefix = f"cpython-{series}."
    matches = [entry for entry in entries if str(entry.get("key", "")).startswith(prefix)]
    if not matches:
        raise RuntimeError(
            f"uv has no managed CPython {series} installed; run: uv python install {series}"
        )
    matches.sort(key=lambda entry: tuple(int(part) for part in entry["version"].split(".")), reverse=True)
    return Path(matches[0]["path"])


def deps_fingerprint() -> str:
    digest = hashlib.sha256((BACKEND_ROOT / "pyproject.toml").read_bytes())
    digest.update(INSTALL_TARGET.encode("utf-8"))
    return digest.hexdigest()


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def remove_paths(site_packages: Path, patterns: tuple[str, ...]) -> None:
    for pattern in patterns:
        for path in site_packages.glob(pattern):
            if path.is_dir():
                shutil.rmtree(path)
            elif path.exists():
                path.unlink()


def trim_runtime(site_packages: Path) -> None:
    # Drop pip/setuptools from the shipped runtime: it is not needed to run
    # the app and can add tens of megabytes.
    remove_paths(site_packages, ("pip", "pip-*.dist-info", "setuptools", "setuptools-*.dist-info"))
    for name in TRIM_SITE_PACKAGES:
        remove_paths(site_packages, (name, f"{name}-*.dist-info"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true", help="rebuild runtime/ from scratch")
    parser.add_argument("--skip-install", action="store_true", help="only copy the Python distribution")
    args = parser.parse_args()

    uv = shutil.which("uv")
    if not uv:
        print("uv is required to build the runtime (https://docs.astral.sh/uv/).", file=sys.stderr)
        return 2

    if args.force and RUNTIME.exists():
        shutil.rmtree(RUNTIME)

    runtime_python = RUNTIME / PYTHON_EXE
    copied_distribution = not runtime_python.is_file()
    if copied_distribution:
        run([uv, "python", "install", PYTHON_SERIES])
        python = find_managed_python(uv, PYTHON_SERIES)
        # On Windows the interpreter lives at <root>/python.exe; on Unix it is
        # <root>/bin/python3.x, so the distribution root is two levels up.
        source = python.parent if IS_WINDOWS else python.parent.parent
        print(f"using {source}")
        if RUNTIME.exists():
            shutil.rmtree(RUNTIME)
        print(f"copying standalone Python distribution to {RUNTIME} ...", flush=True)
        # Keep the small precompiled stdlib .pyc files shipped by the distribution:
        # they measurably reduce cold start.
        shutil.copytree(source, RUNTIME)
    else:
        print(f"reusing existing Python distribution in {RUNTIME}", flush=True)

    if not args.skip_install:
        site_packages = RUNTIME / SITE_PACKAGES
        fingerprint = deps_fingerprint()
        state = load_state()
        deps_ready = (
            not copied_distribution
            and state.get("pyproject_sha256") == fingerprint
            and state.get("python_series") == PYTHON_SERIES
            and state.get("extras") == list(RUNTIME_EXTRAS)
            and (site_packages / "lamplume").is_dir()
            and (site_packages / "fastapi").is_dir()
            and (site_packages / "rapidocr_onnxruntime").is_dir()
        )

        if deps_ready:
            print("dependencies unchanged; refreshing lamplume package only ...", flush=True)
            remove_paths(site_packages, ("lamplume", "lamplume-*.dist-info", "lamplume-*.egg-info"))
            run(
                [
                    uv,
                    "pip",
                    "install",
                    "--python",
                    str(runtime_python),
                    "--target",
                    str(site_packages),
                    "--no-deps",
                    "--reinstall-package",
                    "lamplume",
                    "--link-mode",
                    "copy",
                    "--compile-bytecode",
                    ".",
                ]
            )
        else:
            print("installing dependencies into runtime ...", flush=True)
            if site_packages.exists():
                shutil.rmtree(site_packages)
            site_packages.mkdir(parents=True, exist_ok=True)
            # ``--target`` installs the built Lamplume wheel and its dependencies at
            # the top level, which is already on the standalone interpreter's
            # sys.path.  No PYTHONPATH or pip is needed at runtime.
            run(
                [
                    uv,
                    "pip",
                    "install",
                    "--python",
                    str(runtime_python),
                    "--target",
                    str(site_packages),
                    "--link-mode",
                    "copy",
                    "--compile-bytecode",
                    INSTALL_TARGET,
                ]
            )
            trim_runtime(site_packages)
            save_state(
                {
                    "pyproject_sha256": fingerprint,
                    "python_series": PYTHON_SERIES,
                    "extras": list(RUNTIME_EXTRAS),
                }
            )

    if copied_distribution:
        for relative in TRIM_STDLIB:
            path = RUNTIME / relative
            if path.is_dir():
                shutil.rmtree(path)
            elif path.exists():
                path.unlink()

    # Keep the directory tracked even if the runtime is later cleared.
    (RUNTIME / ".gitkeep").touch()

    total = sum(path.stat().st_size for path in RUNTIME.rglob("*") if path.is_file())
    print(f"runtime ready: {RUNTIME} ({total / 1024 / 1024:.1f} MiB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
