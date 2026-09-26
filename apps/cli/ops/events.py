"""Run the event-spine consumer (ADR-036).

Reads new PipelineEvent rows by cursor and projects into the selected consumer's
projection table. --replay resets the cursor + projection and rebuilds from seq 0."""

from __future__ import annotations

import argparse
import logging
import sys

from javdb.infra.logging import setup_logging
from javdb.pipeline.events.consumer import AcquisitionOutcomeShadowConsumer, RunEventSummaryConsumer
from javdb.storage import db as _db
from javdb.storage.db import get_db
from javdb.storage.repos.pipeline_event_repo import (
    AcquisitionOutcomeShadowRepo,
    PipelineEventRepo,
    RunEventSummaryRepo,
)

logger = logging.getLogger(__name__)


def _positive_int(value: str) -> int:
    """argparse type: reject non-positive --batch (a 0/negative page size would
    make run_once read zero rows forever and never satisfy n < batch)."""
    ivalue = int(value)
    if ivalue < 1:
        raise argparse.ArgumentTypeError(f"must be >= 1, got {ivalue}")
    return ivalue


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="apps.cli.ops.events",
        description="Project pipeline events into a consumer projection (ADR-036).",
    )
    p.add_argument("--replay", action="store_true",
                   help="Reset the consumer cursor + projection, then rebuild from seq 0.")
    p.add_argument("--batch", type=_positive_int, default=500,
                   help="Events to read per page (must be >= 1).")
    p.add_argument(
        "--consumer",
        default="run_event_summary",
        choices=["run_event_summary", "acquisition_outcome_shadow"],
        help="Which consumer projection to run.",
    )
    p.add_argument("--log-level", default="INFO", choices=("DEBUG", "INFO", "WARNING", "ERROR"))
    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    setup_logging(log_level=args.log_level)
    with get_db(_db.REPORTS_DB_PATH) as conn:
        event_repo = PipelineEventRepo(conn)
        if args.consumer == "acquisition_outcome_shadow":
            shadow_repo = AcquisitionOutcomeShadowRepo(conn)
            consumer = AcquisitionOutcomeShadowConsumer(shadow_repo)
            if args.replay:
                event_repo.reset_cursor(consumer.name)
                shadow_repo.reset()
                logger.info("Replay: cursor + shadow projection reset")
        else:
            summary_repo = RunEventSummaryRepo(conn)
            consumer = RunEventSummaryConsumer(summary_repo)
            if args.replay:
                summary_repo.reset_for_replay(consumer.name)
                # Commit the reset on its own. D1 keeps it once sent, so a later
                # page failure must not roll the dual-mode SQLite mirror back to
                # a generation that fences out every later mirror write.
                conn.commit()
                logger.info("Replay: cursor generation + projection reset")
        total = 0
        while True:
            n = consumer.run_once(event_repo=event_repo, batch=args.batch)
            total += n
            if n < args.batch:
                break
    logger.info("Projected %d event(s)", total)
    return 0


if __name__ == "__main__":
    sys.exit(main())
