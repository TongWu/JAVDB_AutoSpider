"""CLI: show aMule's connection state and downloads.

Usage:
    python3 -m apps.cli.amule.status          # read-only
    python3 -m apps.cli.amule.status --save   # also record finished downloads
    python3 -m apps.cli.amule.status --all    # also list downloads added elsewhere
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
from javdb.integrations.amule.client import AmuleApiError, number_in  # noqa: E402
from javdb.integrations.amule.service import is_configured, read_status  # noqa: E402


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Show aMule's connection state and downloads")
    parser.add_argument("--save", action="store_true", help="Record finished downloads as amule_success in PikpakHistory")
    parser.add_argument("--all", action="store_true", help="Also list downloads this project did not add")
    return parser.parse_args(argv)


def _free_space(status: dict) -> str:
    free = number_in(status, "disk", "incoming_free_bytes")
    return "unknown" if free is None else f"{free / 1024 ** 3:.1f} GiB"


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    setup_logging()
    if not is_configured():
        print("AMULE_API_URL / AMULE_API_PASSWORD not set")
        return 1
    try:
        status, downloads = read_status(save=args.save)
    except (AmuleApiError, ValueError) as exc:
        print(f"Could not read aMule: {exc}")
        return 1
    ed2k, kad = (
        str(status[n].get("state") or "unknown") if isinstance(status.get(n), dict) else "unknown"
        for n in ("ed2k", "kad")
    )
    # Names of other downloads are private and would end up in Actions logs.
    shown = [d for d in downloads if d.tracked or args.all]
    print(f"ed2k: {ed2k}  kad: {kad}  free: {_free_space(status)}  downloads: {len(shown)}"
          f"  not from this project: {sum(not d.tracked for d in downloads)}")
    for d in shown:
        marks = ("" if d.tracked else "  [not from this project]") + ("  STALLED" if d.stalled else "")
        print(f"{d.ed2k_hash}  {d.state:<12} {d.percent:5.1f}%  sources={d.sources}  {d.name}{marks}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
