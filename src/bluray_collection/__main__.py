"""Run the API: bluray-collection-api [--data-dir DIR] [--watch-dir DIR] [--host HOST] [--port PORT]"""

from __future__ import annotations

import argparse
import logging
import os
import sys


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="bluray-collection-api",
        description="Serve your blu-ray.com collection export as a REST API.",
    )
    parser.add_argument(
        "--data-dir",
        default=os.environ.get("BLURAY_DATA_DIR", "data"),
        help="Folder holding your export files (default: $BLURAY_DATA_DIR, else ./data).",
    )
    parser.add_argument(
        "--watch-dir",
        default=os.environ.get("BLURAY_WATCH_DIR") or None,
        help="Import blu-ray.com exports downloaded into this folder, e.g. ~/Downloads "
        "(default: $BLURAY_WATCH_DIR, else off).",
    )
    parser.add_argument(
        "--host", default="127.0.0.1", help="Address to listen on (default: 127.0.0.1, this computer only)."
    )
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)

    if args.host not in ("127.0.0.1", "localhost", "::1") and not os.environ.get("BLURAY_API_KEY"):
        print(
            "Warning: listening beyond this computer without BLURAY_API_KEY set; "
            "anyone who can reach this port can read and replace your collection.",
            file=sys.stderr,
        )

    # Show what the Downloads watcher does, in the same style as uvicorn's own messages.
    logging.basicConfig(level=logging.INFO, format="%(levelname)s:     %(message)s")

    import uvicorn

    from .api import create_app

    uvicorn.run(create_app(data_dir=args.data_dir, watch_dir=args.watch_dir), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
