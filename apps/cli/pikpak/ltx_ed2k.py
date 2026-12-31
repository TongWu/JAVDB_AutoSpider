"""Submit queued LTX ed2k links to aMule, with PikPak as fallback (ADR-066)."""
from __future__ import annotations

import argparse
import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
os.chdir(REPO_ROOT)

from javdb.infra.logging import setup_logging

# Before the bridge is imported: its own setup_logging would truncate the bridge log.
setup_logging(log_file="logs/ltx_ed2k.log")

from javdb.integrations.pikpak.ltx_ed2k import submit_queued


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Submit LTX releases that JavDB lists only as ed2k links to aMule, with PikPak as fallback"
    )
    parser.add_argument("--dry-run", action="store_true", help="List what would be submitted; send and write nothing")
    parser.add_argument("--session-id", default=None, help="Report session ID recorded on the PikpakHistory rows")
    parser.add_argument(
        "--root-folder",
        default=None,
        help="PikPak root folder; files go under {root}/LTX ed2k. Defaults to PIKPAK_ROOT_FOLDER from config.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    import atexit

    from javdb.storage.db import close_db

    atexit.register(close_db)
    args = parse_args(argv)
    return submit_queued(session_id=args.session_id, root_folder=args.root_folder, dry_run=args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
