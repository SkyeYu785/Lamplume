"""``python -m lamplume`` entry point."""

from __future__ import annotations

import argparse
import os


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Lamplume (灯翎) local RAG service")
    parser.add_argument("--host", default=os.getenv("LAMPLUME_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("LAMPLUME_PORT", "8000")))
    parser.add_argument("--data-dir", default=os.getenv("LAMPLUME_DATA_DIR", ""))
    parser.add_argument("--web-dist", default=os.getenv("LAMPLUME_WEB_DIST", ""), help="KB/QA console dist directory")
    parser.add_argument("--eval-web-dist", default=os.getenv("LAMPLUME_EVAL_WEB_DIST", ""), help="evaluation console dist directory")
    parser.add_argument("--no-kb-console", action="store_true", help="disable the KB/QA web console")
    parser.add_argument("--no-eval-console", action="store_true", help="disable the evaluation web console")
    parser.add_argument("--log-level", default=os.getenv("LAMPLUME_LOG_LEVEL", "info"))
    parser.add_argument("--reload", action="store_true", default=os.getenv("LAMPLUME_RELOAD", "0").lower() in {"1", "true", "yes"})
    return parser


def main() -> None:
    args = _build_parser().parse_args()

    # Settings are read at import time, so every override must be applied before
    # uvicorn imports lamplume.main:app.
    os.environ["LAMPLUME_HOST"] = args.host
    os.environ["LAMPLUME_PORT"] = str(args.port)
    os.environ["LAMPLUME_LOG_LEVEL"] = args.log_level
    if args.data_dir:
        os.environ["LAMPLUME_DATA_DIR"] = os.path.abspath(args.data_dir)
    if args.web_dist:
        os.environ["LAMPLUME_WEB_DIST"] = os.path.abspath(args.web_dist)
    if args.eval_web_dist:
        os.environ["LAMPLUME_EVAL_WEB_DIST"] = os.path.abspath(args.eval_web_dist)
    if args.no_kb_console:
        os.environ["LAMPLUME_ENABLE_KB_CONSOLE"] = "false"
    if args.no_eval_console:
        os.environ["LAMPLUME_ENABLE_EVAL_CONSOLE"] = "false"

    from .services.embedding import require_embedding_configured

    try:
        require_embedding_configured()
    except RuntimeError as exc:
        raise SystemExit(f"灯翎 Lamplume 无法启动：{exc}") from exc

    import uvicorn

    uvicorn.run(
        "lamplume.main:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        log_level=args.log_level,
    )


if __name__ == "__main__":
    main()
