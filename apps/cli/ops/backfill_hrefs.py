"""Export one backfill batch of zero-torrent movies as an ``--href-file``.

Daily runs from 2026-09-07 to 2026-11-19 parsed no magnets (JavDB detail-page
redesign), yet still upserted MovieHistory. This lists, in ``Id`` order, the
movies touched since ``--since`` that own no TorrentHistory row, ``--limit`` at
a time after ``--after-id``, and writes ``<href>\\t<video_code>`` lines for
``python3 -m apps.cli.spider --href-file``. Pass the printed ``next_after_id``
to the next batch; ``count=0`` means the backfill is done.

  python3 -m apps.cli.ops.backfill_hrefs --output hrefs.tsv --after-id 0 --limit 300
"""

from __future__ import annotations

import argparse
import os

from javdb.storage.db import HISTORY_DB_PATH, get_db
from javdb.storage.repos.history_repo import HistoryRepo

DEFAULT_SINCE = "2026-09-07"


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--output", required=True, help="Path of the href file to write")
    p.add_argument("--since", default=DEFAULT_SINCE,
                   help=f"Only movies updated on/after this date (default: {DEFAULT_SINCE})")
    p.add_argument("--after-id", type=int, default=0,
                   help="Cursor: start after this MovieHistory Id (default: 0)")
    p.add_argument("--limit", type=int, default=300, help="Batch size (default: 300)")
    p.add_argument("--github-output", default=os.environ.get("GITHUB_OUTPUT"),
                   help="Append count/next_after_id here (default: $GITHUB_OUTPUT)")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.limit <= 0 or args.after_id < 0:
        raise SystemExit("--limit must be > 0 and --after-id >= 0")

    with get_db(HISTORY_DB_PATH) as conn:
        rows = HistoryRepo.list_zero_torrent_movies(
            conn, since=args.since, after_id=args.after_id, limit=args.limit,
        )

    with open(args.output, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(f"{r['Href']}\t{r.get('VideoCode') or ''}\n")

    next_after_id = rows[-1]["Id"] if rows else args.after_id
    print(f"count={len(rows)}")
    print(f"next_after_id={next_after_id}")
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as f:
            f.write(f"count={len(rows)}\nnext_after_id={next_after_id}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
