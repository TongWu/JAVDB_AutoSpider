"""CLI: send one ed2k link to aMule.

Usage (quote the link, it contains ``|``):
    python3 -m apps.cli.amule.submit --video-code SNIS-170 --link 'ed2k://|file|...|/'
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
# config.py and reports/ are resolved from the repo root.
os.chdir(REPO_ROOT)

from javdb.infra.logging import setup_logging  # noqa: E402
from javdb.integrations.amule.service import submit_ed2k  # noqa: E402


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Send one ed2k link to aMule")
    parser.add_argument("--link", required=True, help="ed2k file link; quote it, it contains '|'")
    parser.add_argument("--video-code", required=True, help="Video code recorded with the link, e.g. SNIS-170")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    setup_logging()
    result = submit_ed2k(args.link, args.video_code)
    print(f"{args.video_code}: {result.status}" + (f" - {result.detail}" if result.detail else ""))
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
