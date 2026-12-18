#!/usr/bin/env python3
"""Fix files incorrectly marked as ERROR due to system issues.

This script analyzes all ERROR files and:
1. Marks files that have transcripts but are ERROR as COMPLETED
2. Resets retriable system errors (duplicate key, worker lost, OOM) to PENDING
3. Tags permanent errors (private/removed) with error_category for tracking

Usage:
    docker exec opentranscribe-backend python3 /app/scripts/fix_error_status.py
    docker exec opentranscribe-backend python3 /app/scripts/fix_error_status.py --dry-run
"""

import argparse
import logging
import sys
from pathlib import Path

# Add backend to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.transcript_segment import TranscriptSegment
from app.services.files.file_status import update_media_file_status
from app.services.jobs.file_retry import reset_file_for_retry
from app.utils.error_classification import ErrorCategory
from app.utils.error_classification import categorize_error
from app.utils.error_classification import should_retry

logger = logging.getLogger(__name__)
# Items that failed during this run; main() exits nonzero if any.
failures: list[str] = []

RETRIABLE_CATEGORIES = (
    ErrorCategory.DUPLICATE_KEY,
    ErrorCategory.WORKER_LOST,
    ErrorCategory.OOM_ERROR,
    ErrorCategory.GPU_OOM,
    ErrorCategory.SYSTEM_ERROR,
    ErrorCategory.UNKNOWN,
)


def _categorize_files(
    db: Session, error_files: list[MediaFile]
) -> tuple[
    list[tuple[MediaFile, ErrorCategory, int]],
    list[tuple[MediaFile, ErrorCategory]],
    list[tuple[MediaFile, ErrorCategory]],
]:
    """Categorize error files into completed, retriable, and permanent."""
    completed = []
    retriable = []
    permanent = []

    for file in error_files:
        segment_count = (
            db.query(TranscriptSegment).filter(TranscriptSegment.media_file_id == file.id).count()
        )
        error_category = categorize_error(file.last_error_message or "")

        if segment_count > 0:
            completed.append((file, error_category, segment_count))
        elif error_category in RETRIABLE_CATEGORIES and should_retry(
            error_category, file.retry_count or 0
        ):
            retriable.append((file, error_category))
        else:
            permanent.append((file, error_category))

    return completed, retriable, permanent


def _fix_completed_files(
    db: Session, files: list[tuple[MediaFile, ErrorCategory, int]], dry_run: bool
) -> int:
    """Mark files with transcripts as COMPLETED."""
    print("=== Fixing Actually-Completed Files ===")
    count = 0
    for file, category, segments in files:
        try:
            filename = str(file.filename)[:50] if file.filename else "unknown"
            if dry_run:
                print(
                    f"  [DRY RUN] Would mark COMPLETED: {file.uuid} - "
                    f"{filename} ({segments} segments, {category.value})"
                )
            else:
                file.error_category = category.value
                update_media_file_status(db, int(file.id), FileStatus.COMPLETED)
                print(
                    f"  Marked COMPLETED: {file.uuid} - "
                    f"{filename} ({segments} segments, {category.value})"
                )
            count += 1
        except Exception as e:  # per-file isolation loop: roll back, count, exit nonzero
            logger.exception("fixing %s failed", file.uuid)
            print(f"  ERROR fixing {file.uuid}: {e}")
            db.rollback()
            failures.append(str(file.uuid))

    print(f"\nFixed {count}/{len(files)} actually-completed files\n")
    return count


def _reset_retriable_files(
    db: Session, files: list[tuple[MediaFile, ErrorCategory]], dry_run: bool
) -> int:
    """Reset retriable errors for retry."""
    print("=== Resetting Retriable Errors ===")
    count = 0
    for file, category in files:
        try:
            filename = str(file.filename)[:50] if file.filename else "unknown"
            if dry_run:
                print(f"  [DRY RUN] Would reset: {file.uuid} - {filename} ({category.value})")
                count += 1
            else:
                file.error_category = category.value
                db.commit()

                if reset_file_for_retry(db, int(file.id), reset_retry_count=True):
                    from app.tasks.transcription.dispatch import dispatch_transcription_pipeline

                    dispatch_transcription_pipeline(
                        file_uuid=str(file.uuid), retry=True, reuse_requested_options=True
                    )
                    count += 1
                    print(f"  Reset: {file.uuid} - {filename} ({category.value})")
                else:
                    print(f"  Failed to reset {file.uuid}")
                    failures.append(str(file.uuid))
        except Exception as e:  # per-file isolation loop: roll back, count, exit nonzero
            logger.exception("resetting %s failed", file.uuid)
            print(f"  ERROR resetting {file.uuid}: {e}")
            db.rollback()
            failures.append(str(file.uuid))

    print(f"\nReset {count}/{len(files)} retriable files\n")
    return count


def _tag_permanent_errors(
    db: Session, files: list[tuple[MediaFile, ErrorCategory]], dry_run: bool
) -> int:
    """Tag permanent errors with error_category for tracking."""
    print("=== Tagging Permanent Errors ===")
    category_counts: dict[str, int] = {}
    for file, category in files:
        category_counts[category.value] = category_counts.get(category.value, 0) + 1
        if not dry_run:
            file.error_category = category.value

    if not dry_run:
        try:
            db.commit()
        except SQLAlchemyError:
            logger.exception("committing permanent-error tags failed")
            db.rollback()
            failures.append("tag-commit")

    print(f"Tagged {len(files)} permanent failures:")
    for cat, count in sorted(category_counts.items(), key=lambda x: -x[1]):
        print(f"  {cat}: {count}")

    return len(files)


def main() -> int:
    """Run the repair command; return the exit code."""
    parser = argparse.ArgumentParser(description="Fix files incorrectly marked as ERROR")
    parser.add_argument(
        "--dry-run", action="store_true", help="Show what would be done without making changes"
    )
    args = parser.parse_args()

    engine = create_engine(settings.DATABASE_URL)
    session_factory = sessionmaker(bind=engine)
    db = session_factory()

    try:
        error_files = db.query(MediaFile).filter(MediaFile.status == FileStatus.ERROR).all()
        print(f"Found {len(error_files)} files in ERROR status\n")

        completed, retriable, permanent = _categorize_files(db, error_files)

        print("=== ERROR Files Analysis ===")
        print(f"Actually COMPLETED (has transcript): {len(completed)}")
        print(f"Retriable system errors: {len(retriable)}")
        print(f"Permanent failures: {len(permanent)}")
        print()

        if args.dry_run:
            print("=== DRY RUN MODE - No changes will be made ===\n")

        completed_count = _fix_completed_files(db, completed, args.dry_run)
        retry_count = _reset_retriable_files(db, retriable, args.dry_run)
        tagged_count = _tag_permanent_errors(db, permanent, args.dry_run)

        print("\n=== Summary ===")
        print(f"Files marked COMPLETED: {completed_count}")
        print(f"Files reset for retry: {retry_count}")
        print(f"Files tagged as permanent error: {tagged_count}")
        if args.dry_run:
            print("\n(DRY RUN - no changes were made)")
        if failures:
            print(f"\n{len(failures)} item(s) FAILED: {', '.join(failures[:10])}")
            return 1
        return 0
    finally:
        db.close()
        engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    sys.exit(main())
