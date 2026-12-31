"""Re-fetch detail pages to backfill TorrentHistory ResolutionType / FileCount.

BFR-052 #9: the Rust magnet categorizer never returned resolution_* /
file_count_*, so TorrentHistory rows written while the Rust wheel was installed
have ResolutionType NULL and FileCount 0, and MovieHistory.HiResIndicator was
never set. This one-off tool re-fetches each affected movie's detail page
through the spider's own detail backend (proxy pool aware), matches every row's
magnet to the page by info-hash, and fills only the missing ResolutionType /
FileCount, then recomputes HiResIndicator. Nothing else is written.

Dry run by default: fetches and prints what would change. ``--apply`` writes
(D1 under STORAGE_BACKEND=d1). Resumable: pass the printed ``next_after_id`` as
``--after-id`` for the next run; ``count=0`` means the scan is done.

A failed write exits 1 and prints ``write_failed_ids=``. ``--recompute-hires``
is the recovery mode: no fetch, it only rewrites HiResIndicator from the stored
TorrentHistory rows of movies with a row written since ``--since`` (same cursor,
dry run unless ``--apply``, idempotent). ``--movie-ids`` limits either mode to
exactly those MovieHistory Ids (the recovery path for failed ids).

Bulk rules (ADR-067): with a proxy, it stops before the next batch from 19:40 to
22:30 Singapore time, after any new ban, and at 2,400 requests per proxy; pass
the printed ``requests_per_proxy`` as ``--requests-so-far`` to the next run of
the same job. A stop is not an error: it prints ``stop_reason=`` and exits 0.

  python3 -m apps.cli.ops.backfill_torrent_quality --after-id 0 --limit 500
  python3 -m apps.cli.ops.backfill_torrent_quality --after-id 0 --limit 500 --apply
  python3 -m apps.cli.ops.backfill_torrent_quality --recompute-hires --since 2026-09-01 --apply
  python3 -m apps.cli.ops.backfill_torrent_quality --movie-ids 12,34 --apply
  python3 -m apps.cli.ops.backfill_torrent_quality --recompute-hires --movie-ids 12,34 --apply
"""

from __future__ import annotations

import argparse
import os
import time
from itertools import groupby
from urllib.parse import urljoin

from javdb.infra.logging import get_logger, setup_logging
from javdb.integrations.qb.client import extract_hash_from_magnet
from javdb.parsing.magnet_categorize import infer_resolution
from javdb.storage.db import HISTORY_DB_PATH, get_db
from javdb.storage.repos.history_repo import HistoryRepo

logger = get_logger(__name__)


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--apply", action="store_true",
                   help="Write the changes (default: dry run, print only)")
    p.add_argument("--recompute-hires", action="store_true",
                   help="Recovery mode: only recompute MovieHistory.HiResIndicator "
                        "from stored TorrentHistory rows (no fetch)")
    p.add_argument("--after-id", type=int, default=0,
                   help="Cursor: start after this MovieHistory Id (default: 0)")
    p.add_argument("--movie-ids", action="extend", default=None,
                   type=lambda s: [int(x) for x in s.split(",") if x.strip()],
                   help="Only these MovieHistory Ids > 0 (comma-separated, repeatable; "
                        "not with --after-id; raises --limit to fit them)")
    p.add_argument("--limit", type=int, default=500,
                   help="Max movies to re-fetch in this run (default: 500)")
    p.add_argument("--batch-size", type=int, default=50,
                   help="Movies fetched and written per batch (default: 50)")
    p.add_argument("--since", default="",
                   help="Only TorrentHistory rows written on/after this date "
                        "(e.g. the date the Rust wheel went live; default: all)")
    p.add_argument("--requests-so-far", type=int, default=0,
                   help="Requests per proxy that earlier runs of this job already used "
                        "(default: 0)")
    proxy = p.add_mutually_exclusive_group()
    proxy.add_argument("--use-proxy", action="store_true", help="Force the proxy on")
    proxy.add_argument("--no-proxy", action="store_true", help="Force the proxy off")
    p.add_argument("--github-output", default=os.environ.get("GITHUB_OUTPUT"),
                   help="Append count/next_after_id here (default: $GITHUB_OUTPUT)")
    return p


def plan_updates(rows: list[dict], page_magnets: list[dict]) -> tuple[list, int]:
    """Return ``([(torrent_id, resolution, file_count), ...], unresolved)``.

    Each row is matched to the page magnet with the same info-hash; only a
    missing value is filled (an existing ResolutionType / FileCount is kept).
    ``unresolved`` counts rows whose magnet is no longer on the page.
    """
    by_hash = {h: m for m in page_magnets if (h := extract_hash_from_magnet(m.get("href", "")))}
    updates, unresolved = [], 0
    for row in rows:
        h = extract_hash_from_magnet(row.get("MagnetUri") or "")
        magnet = by_hash.get(h) if h else None
        if magnet is None:
            unresolved += 1
            continue
        resolution = row.get("ResolutionType")
        if resolution is None:
            resolution = infer_resolution(magnet.get("name", ""), magnet.get("tags", []))
        file_count = row.get("FileCount") or int(magnet.get("file_count") or 0)
        if (resolution, file_count) != (row.get("ResolutionType"), row.get("FileCount") or 0):
            updates.append((row["TorrentId"], resolution, file_count))
    return updates, unresolved


def fetch_movie_details(movies: list[dict], *, use_proxy: bool, dry_run: bool = True):
    """Yield ``(movie, MovieDetail | None)`` via the spider's detail backend
    (parallel over the proxy pool when configured, else sequential)."""
    import requests

    import javdb.spider.runtime.state as state
    from javdb.spider.app.run_service import create_detail_backend
    from javdb.spider.fetch.fetch_engine import EngineTask
    from javdb.spider.runtime.config import BASE_URL, PROXY_MODE, PROXY_POOL
    from javdb.spider.runtime.context import SpiderRuntime

    runtime = state.bind_active_runtime(SpiderRuntime())
    runtime.login.dry_run = dry_run  # ADR-063 D9: a dry run never sends the all-blocked email
    backend = None
    try:
        state.setup_proxy_pool(use_proxy)
        state.initialize_request_handler()
        backend = create_detail_backend(
            runtime=runtime,
            use_parallel=bool(use_proxy and PROXY_MODE == "pool" and PROXY_POOL and len(PROXY_POOL) > 1),
            use_cookie=False,
            is_adhoc_mode=False,
            session=requests.Session(),
            use_proxy=use_proxy,
            use_cf_bypass=False,
        )
        for i, movie in enumerate(movies, 1):
            backend.submit_task(EngineTask(
                url=urljoin(BASE_URL, movie["Href"]),
                entry_index=f"{i}/{len(movies)}",
                meta={"movie": movie},
            ))
        backend.start()
        backend.mark_done()
        for result in backend.results():
            detail = (result.data or {}).get("movie_detail") if result.success else None
            yield result.task.meta["movie"], detail
            result.acknowledge("reported" if result.success else "failed",
                               runtime_state_changed=False)
    finally:
        if backend is not None:
            backend.shutdown()
        try:
            runtime.close()
        finally:
            state.clear_active_runtime(runtime)


def run(args, fetch=fetch_movie_details) -> dict:
    if args.recompute_hires:
        return recompute_hires(args)
    from javdb.proxy.policy import resolve_proxy_override, should_proxy_module
    from javdb.spider.runtime.bulk import BulkGuard, BulkStop
    from javdb.spider.runtime.config import PROXY_MODE, PROXY_MODULES

    use_proxy = should_proxy_module(
        "spider", resolve_proxy_override(args.use_proxy, args.no_proxy),
        PROXY_MODULES, proxy_mode=PROXY_MODE,
    )
    stats = {"count": 0, "fetch_failed": 0, "rows_updated": 0, "rows_unresolved": 0,
             "next_after_id": args.after_id, "failed_ids": [], "write_failed_ids": []}
    verb = "Updated" if args.apply else "Would update"
    guard = BulkGuard(args.requests_so_far) if use_proxy else None

    def may_go_on() -> bool:
        if guard is None:
            return True
        try:
            while pause := guard.check():
                logger.warning("JavDB pushed back; pausing for %.0f min (next_after_id=%s)",
                               pause / 60, stats["next_after_id"])
                time.sleep(pause)
        except BulkStop as stop:
            logger.warning("Stopped before the next batch: %s", stop)
            stats["stop_reason"] = str(stop)
            return False
        return True

    # Ask first, also after the last batch: the next process of the same job
    # cannot see what happened in this one.
    while may_go_on() and stats["count"] < args.limit:
        batch = min(args.batch_size, args.limit - stats["count"])
        with get_db(HISTORY_DB_PATH) as conn:
            rows = HistoryRepo.list_torrents_missing_quality(
                conn, since=args.since, after_id=stats["next_after_id"], limit=batch,
                movie_ids=args.movie_ids,
            )
        if not rows:
            break
        movies = _group_movies(rows)
        for movie, detail in fetch(movies, use_proxy=use_proxy, dry_run=not args.apply):
            if detail is None:
                stats["fetch_failed"] += 1
                stats["failed_ids"].append(movie["MovieId"])
                logger.warning("Fetch failed: %s (%s)", movie["VideoCode"], movie["Href"])
                continue
            updates, unresolved = plan_updates(movie["rows"], detail.get_magnets_as_legacy())
            stats["rows_unresolved"] += unresolved
            if args.apply:  # also with no row update: HiResIndicator may still be stale
                try:
                    with get_db(HISTORY_DB_PATH) as conn:
                        HistoryRepo.backfill_torrent_quality(conn, movie["MovieId"], updates)
                except Exception as e:
                    stats["write_failed_ids"].append(movie["MovieId"])
                    # The cursor moves past this movie, so name the exact rerun.
                    logger.error("Write failed: %s (%s); after fixing the cause rerun it with "
                                 "--movie-ids %d --apply, then always "
                                 "--recompute-hires --movie-ids %d --apply (same --since)",
                                 movie["VideoCode"], e, movie["MovieId"], movie["MovieId"])
                    continue
            if not updates:
                continue
            stats["rows_updated"] += len(updates)
            logger.info("%s %s: %s", verb, movie["VideoCode"],
                        ", ".join(f"#{t} res={r} files={f}" for t, r, f in updates))
        stats["count"] += len(movies)
        stats["next_after_id"] = movies[-1]["MovieId"]
    if guard is not None:
        stats["requests_per_proxy"] = guard.requests_per_proxy()
    return stats


def recompute_hires(args) -> dict:
    """Recovery mode: fix HiResIndicator where it disagrees with the stored rows."""
    stats = {"count": 0, "flags_fixed": 0, "next_after_id": args.after_id,
             "write_failed_ids": []}
    verb = "Fixed" if args.apply else "Would fix"
    while stats["count"] < args.limit:
        batch = min(args.batch_size, args.limit - stats["count"])
        with get_db(HISTORY_DB_PATH) as conn:
            movies = HistoryRepo.list_hires_recompute_candidates(
                conn, since=args.since, after_id=stats["next_after_id"], limit=batch,
                movie_ids=args.movie_ids,
            )
        if not movies:
            break
        for movie in movies:
            if bool(movie["HiResIndicator"]) == bool(movie["ExpectedHiRes"]):
                continue
            if args.apply:
                try:
                    with get_db(HISTORY_DB_PATH) as conn:
                        HistoryRepo.recompute_hires(conn, movie["MovieId"])
                except Exception as e:
                    stats["write_failed_ids"].append(movie["MovieId"])
                    logger.error("Write failed: %s (%s)", movie["VideoCode"], e)
                    continue
            stats["flags_fixed"] += 1
            logger.info("%s %s: HiResIndicator %d -> %d", verb, movie["VideoCode"],
                        bool(movie["HiResIndicator"]), bool(movie["ExpectedHiRes"]))
        stats["count"] += len(movies)
        stats["next_after_id"] = movies[-1]["MovieId"]
    return stats


def _group_movies(rows: list[dict]) -> list[dict]:
    movies = []
    for movie_id, group in groupby(rows, key=lambda r: r["MovieId"]):
        group = list(group)
        movies.append({"MovieId": movie_id, "Href": group[0]["Href"],
                       "VideoCode": group[0].get("VideoCode") or "", "rows": group})
    return movies


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    setup_logging()
    if args.limit <= 0 or args.batch_size <= 0 or args.after_id < 0:
        raise SystemExit("--limit and --batch-size must be > 0 and --after-id >= 0")
    if args.movie_ids is not None:
        if not args.movie_ids or min(args.movie_ids) <= 0:
            raise SystemExit("--movie-ids needs one or more MovieHistory Ids > 0")
        if args.after_id:
            raise SystemExit("--movie-ids and --after-id are mutually exclusive")
        # No cursor to resume with, so every listed id must fit in this run.
        args.limit = max(args.limit, len(args.movie_ids))
    stats = run(args)
    mode = "APPLY" if args.apply else "DRY RUN"
    if args.recompute_hires:
        print(f"[{mode}] recompute-hires movies={stats['count']} "
              f"flags_fixed={stats['flags_fixed']}")
    else:
        print(f"[{mode}] movies={stats['count']} fetch_failed={stats['fetch_failed']} "
              f"rows_updated={stats['rows_updated']} rows_unresolved={stats['rows_unresolved']}")
        if stats["failed_ids"]:
            print("fetch_failed_ids=" + ",".join(map(str, stats["failed_ids"])))
    write_failed = stats.get("write_failed_ids") or []
    if write_failed:
        print("write_failed_ids=" + ",".join(map(str, write_failed)))
    outputs = "".join(
        f"{key}={stats[key]}\n"
        for key in ("count", "next_after_id", "requests_per_proxy", "stop_reason")
        if key in stats
    )
    print(outputs, end="")
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as f:
            f.write(outputs)
    return 1 if write_failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
