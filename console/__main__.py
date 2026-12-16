"""Serve the orrery console: ``uv run --group console python -m console``."""

from __future__ import annotations

import argparse
import logging

import uvicorn

from console.api import create_app
from console.config import Settings


def main(argv: list[str] | None = None) -> int:
    """Start the HTTP server."""
    settings = Settings.from_env()
    ap = argparse.ArgumentParser(prog="python -m console", description=__doc__)
    ap.add_argument("--host", default=settings.host, help="bind address (default %(default)s)")
    ap.add_argument("--port", type=int, default=settings.port, help="port (default %(default)s)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    uvicorn.run(create_app(settings), host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
