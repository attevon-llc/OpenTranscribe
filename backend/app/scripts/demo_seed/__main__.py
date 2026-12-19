"""Seed the public demo from a bundle (issue #628): ``validate``, ``import``, ``export``, ``subset``.

    python -m app.scripts.demo_seed export --bundle /out --manifest /seed/manifest.json
    python -m app.scripts.demo_seed validate --bundle /seed
    python -m app.scripts.demo_seed import --bundle /seed [--if-empty]
    python -m app.scripts.demo_seed subset --bundle /seed --items a,b [--bundle-version V] [--out D]
    python -m app.scripts.demo_seed relabel --bundle /seed --out /seed.labels-fixed [--names n.json]

``import`` runs only inside ``scripts/ops/demo/demo-reset.sh``'s seed phase: a one-off backend
container with ``DEMO_MODE=false``, the public port closed, and a database that ``down -v``
has just emptied. It refuses to run with ``DEMO_MODE`` on.

Rows come from the same builder the evaluation corpus uses
(``corpus_injection.injector.inject_meeting``: ``MediaFile`` / ``Speaker`` /
``TranscriptSegment`` with status COMPLETED, no speech recognition). This adds what a visitor
needs and the evaluation corpus does not: the real media object in storage (a player that
404s is worse than no demo), the speakers' display names, and the production indexing and
redaction tasks run in this process (``mode="eager"``), so the demo is settled when the
command exits. Before the first item it waits for neural search (``neural_ready.py``): an item
indexed before the embedding model is ready stays keyword-only for good. It exits non-zero, and
the reset keeps the public port closed, if neural search never became ready, if any file is
still pending a redaction scan afterwards or the demo account does not own exactly the
manifest's items.

The demo account is ``DEMO_USER_EMAIL`` / ``DEMO_USER_PASSWORD`` (both required), an
ordinary ``user``: never an administrator.

``subset`` (``subset.py``) prints ``<media file><TAB><bytes>`` for a validated selection of
items and, with ``--out``, writes that selection as a bundle of its own. The visual-baseline
wrapper (``scripts/test/e2e/update-visual-baselines.sh``) imports such a slice into a throwaway
stack's admin account with ``--if-empty``, which leaves an account that already owns files
alone, so a reused capture stack is never seeded twice (#43).
"""

from __future__ import annotations

import argparse
import mimetypes
import sys
from datetime import UTC
from datetime import datetime
from pathlib import Path

from sqlalchemy.orm import Session

from app.core.demo_info import DEMO_LICENSE_KEY
from app.scripts.cli_db import release_cli_statement_timeout
from app.scripts.corpus_injection.model import InjectionRecord
from app.scripts.demo_seed import processing
from app.scripts.demo_seed.bundle import BundleError
from app.scripts.demo_seed.bundle import SeedItem
from app.scripts.demo_seed.bundle import load_bundle
from app.scripts.demo_seed.conversations import SeedConversation
from app.scripts.demo_seed.conversations import load_conversations
from app.scripts.demo_seed.neural_ready import wait_for_neural_search
from app.services.transcript_import.model import MeetingDoc

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2


def _ensure_demo_user(db: Session, email: str, password: str) -> int:
    from app.auth.identity_email_queries import find_user_by_identity_email
    from app.auth.roles import role_implies_superuser
    from app.core.role_names import ROLE_USER
    from app.core.security import get_password_hash
    from app.models.user import User

    user = find_user_by_identity_email(db, email)
    if user is None:
        user = User(
            email=email,
            full_name="Demo Visitor",
            hashed_password=get_password_hash(password),
            role=ROLE_USER,
            is_superuser=role_implies_superuser(ROLE_USER),
            email_verified=True,
            password_changed_at=datetime.now(UTC),
            approval_status="approved",
            approved_at=datetime.now(UTC),
        )
        db.add(user)
        db.flush()
    return int(user.id)


def _to_doc(item: SeedItem, bundle_version: str) -> MeetingDoc:
    from app.services.transcript_import.model import TIMING_REAL
    from app.services.transcript_import.model import MeetingDoc
    from app.services.transcript_import.model import TimingInfo
    from app.services.transcript_import.model import Turn

    segments = item.segments()
    turns = [
        Turn(turn_index=n, speaker=s.speaker, text=s.text, start=s.start, end=s.end)
        for n, s in enumerate(segments)
    ]
    timing = TimingInfo(
        source=TIMING_REAL,
        reference=f"demo-seed:{bundle_version}:{item.id}",
        aligned_turns=len(turns),
        total_turns=len(turns),
    )
    return MeetingDoc(
        corpus="demo",
        meeting_id=item.id,
        title=item.title,
        turns=turns,
        language=item.language,
        timing=timing,
        extra={
            "license": item.license,
            "attribution": item.attribution,
            "source_url": item.source_url,
        },
    )


def _name_speakers(db: Session, media_file_id: int, names: dict[str, str]) -> None:
    """Give the injected speakers the bundle's names, recorded as a person's.

    The bundle's curator typed these names, so they are ``human`` (a voiceprint purge or
    switching voiceprints off must never hide them); no account in this database is the
    curator's, so no user is recorded.
    """
    from app.scripts.demo_seed.queries import speakers_named
    from app.utils.speaker_identity_detail import ORIGIN_TYPED
    from app.utils.speaker_identity_source import record_human_identity

    for speaker in speakers_named(db, media_file_id, names):
        speaker.display_name = names[speaker.name]
        speaker.verified = True
        record_human_identity(speaker, user_id=None, origin=ORIGIN_TYPED)


def _seed_item(item: SeedItem, bundle_version: str, user_id: int) -> str:
    """Rows, then the media upload with no session open, then a short write and the tasks.

    Returns the seeded file's UUID, which conversations cite.
    """
    import app.services.storage.objects as objects_minio_service
    from app.db.base import SessionLocal
    from app.scripts.corpus_injection import injector
    from app.scripts.demo_seed import queries

    with SessionLocal() as db:
        record, _ = injector.inject_meeting(
            db,
            _to_doc(item, bundle_version),
            user_id,
            seed=bundle_version,
            tool_version="demo_seed",
            force=True,
        )
        _name_speakers(db, record.media_file_id, item.speaker_names())
        media_file = queries.get_media_file(db, record.media_file_id)
        if media_file is None:
            raise RuntimeError(f"{item.id}: the injected media row vanished before upload")
        storage_path = media_file.storage_path
        file_uuid = str(media_file.uuid)
        # The licence the item was published under, in a key the product may read (the
        # injector's own ``rag_eval`` block is the evaluation harness's, not the product's);
        # `GET /auth/demo/attributions` serves it so CC BY credit shows wherever the file is.
        media_file.metadata_important = {
            **(media_file.metadata_important or {}),
            DEMO_LICENSE_KEY: {
                "license": item.license,
                "license_url": item.license_url,
                "attribution": item.attribution,
                "source_url": item.source_url,
            },
        }
        db.commit()

    content_type = mimetypes.guess_type(item.media.name)[0] or "application/octet-stream"
    size = item.media.stat().st_size
    with item.media.open("rb") as fh:
        objects_minio_service.upload_file(fh, size, storage_path, content_type)

    with SessionLocal() as db:
        queries.set_upload_facts(
            db,
            record.media_file_id,
            filename=item.media.name,
            content_type=content_type,
            file_size=size,
        )
        db.commit()
    _finish_item(item.id, record, user_id, storage_path, content_type)
    return file_uuid


def _finish_item(
    item_id: str, record: InjectionRecord, user_id: int, storage_path: str, content_type: str
) -> None:
    """What a pipeline run records, a thumbnail, then the production indexing and redaction."""
    from app.db.base import SessionLocal
    from app.scripts.corpus_injection import injector

    with SessionLocal() as db:
        processing.record_import_processing(db, record.media_file_id, user_id)
    if not processing.generate_import_thumbnail(
        record.media_file_id, user_id, storage_path, content_type
    ):
        raise RuntimeError(f"{item_id}: no thumbnail could be made from the media")
    injector.dispatch_indexing(record, user_id, mode="eager")
    with SessionLocal() as db:
        injector.dispatch_redaction(db, record, user_id, mode="eager")


def _seed_conversations(
    db: Session, user_id: int, conversations: list[SeedConversation], uuid_by_item: dict[str, str]
) -> None:
    """Store each conversation as finished, with the citations pointing at the seeded files."""
    from datetime import timedelta

    from app.models.chat import ChatConversation
    from app.models.chat import ChatMessage

    now = datetime.now(UTC)
    for n, conv in enumerate(conversations):
        stamp = now - timedelta(minutes=n)
        row = ChatConversation(
            user_id=user_id,
            title=conv.title,
            context={"file_uuids": [uuid_by_item[i] for i in conv.item_ids]},
            last_message_at=stamp,
        )
        db.add(row)
        db.flush()
        for msg in conv.messages:
            citations = [
                {
                    "id": k + 1,
                    "kind": c.get("kind", "chunk"),
                    "file_uuid": uuid_by_item[c["item_id"]],
                    "title": c.get("title", ""),
                    "chunk_index": c.get("chunk_index", 0),
                    "start_time": c.get("start_time", 0.0),
                    "end_time": c.get("end_time"),
                    "speaker": c.get("speaker"),
                    "snippet": c.get("snippet", ""),
                }
                for k, c in enumerate(msg.get("citations") or [])
            ]
            db.add(
                ChatMessage(
                    conversation_id=row.id,
                    role=msg["role"],
                    content=msg["content"],
                    reasoning_content=msg.get("reasoning_content"),
                    citations=citations or None,
                    provider=msg.get("provider"),
                    model=msg.get("model"),
                    status="complete",
                )
            )


def _file_into_collections(
    db: Session, user_id: int, items: list[SeedItem], uuid_by_item: dict[str, str]
) -> None:
    """One personal collection per named bundle collection, owned by the demo user."""
    from app.models.collection import Collection
    from app.models.collection import CollectionMember
    from app.scripts.demo_seed.bundle import COLLECTIONS
    from app.scripts.demo_seed.queries import media_id_by_uuid

    rows: dict[str, Collection] = {}
    for item in items:
        if item.collection not in rows:
            row = Collection(
                name=COLLECTIONS[item.collection],
                user_id=user_id,
                is_public=False,
                source="manual",
            )
            db.add(row)
            db.flush()
            rows[item.collection] = row
        media_id = media_id_by_uuid(db, uuid_by_item[item.id])
        db.add(
            CollectionMember(
                collection_id=rows[item.collection].id, media_file_id=media_id, source="manual"
            )
        )
    db.flush()


def _pending_redactions(db: Session) -> int:
    from app.scripts.demo_seed.queries import count_pending_redactions

    return count_pending_redactions(db)


def _seeded_file_count(db: Session, user_id: int) -> int:
    from app.scripts.demo_seed.queries import count_user_files

    return count_user_files(db, user_id)


def _import(bundle: Path, if_empty: bool = False) -> int:
    from app.core.config import settings
    from app.db.base import SessionLocal

    if settings.DEMO_MODE:
        print("refusing to seed with DEMO_MODE on: run it from demo-reset.sh", file=sys.stderr)
        return EXIT_USAGE
    email, password = settings.DEMO_USER_EMAIL, settings.DEMO_USER_PASSWORD
    if not email or not password:
        print("DEMO_USER_EMAIL and DEMO_USER_PASSWORD are required", file=sys.stderr)
        return EXIT_USAGE
    version, items = load_bundle(bundle)
    with SessionLocal() as db:
        user_id = _ensure_demo_user(db, email, password)
        db.commit()
        owned_before = _seeded_file_count(db, user_id) if if_empty else 0
    if owned_before:
        print(f"the account already owns {owned_before} file(s); not importing (--if-empty)")
        return EXIT_OK
    conversations = load_conversations(bundle, {i.id for i in items})
    if not wait_for_neural_search():
        return EXIT_FAILED
    uuid_by_item: dict[str, str] = {}
    for item in items:
        uuid_by_item[item.id] = _seed_item(item, version, user_id)
        print(f"seeded {item.id} ({item.license})")
    with SessionLocal() as db:
        _file_into_collections(db, user_id, items, uuid_by_item)
        _seed_conversations(db, user_id, conversations, uuid_by_item)
        db.commit()
    print(f"seeded {len(conversations)} conversation(s)")
    with SessionLocal() as db:
        pending = _pending_redactions(db)
        owned = _seeded_file_count(db, user_id)
    if pending:
        print(f"{pending} file(s) still pending a redaction scan", file=sys.stderr)
        return EXIT_FAILED
    # The manifest is the file count (design #628 4.2; there is no separate minimum setting): after
    # `down -v` the demo account must own exactly the bundle's items, or the site opens short.
    if owned != len(items):
        print(
            f"the demo account owns {owned} file(s), the bundle lists {len(items)}", file=sys.stderr
        )
        return EXIT_FAILED
    print(f"demo seed {version}: {len(items)} item(s)")
    return EXIT_OK


def _export(bundle: Path, manifest: Path | None) -> int:
    from app.db.base import SessionLocal
    from app.scripts.demo_seed.export import export_transcripts

    if manifest is None:
        print("export needs --manifest", file=sys.stderr)
        return EXIT_USAGE
    with SessionLocal() as db:
        written = export_transcripts(db, bundle, manifest)
    print(f"exported {len(written)} transcript(s) to {bundle}")
    return EXIT_OK


def _subset(args: argparse.Namespace) -> int:
    from app.scripts.demo_seed.subset import select_items
    from app.scripts.demo_seed.subset import write_subset

    if not args.items:
        print("subset needs --items", file=sys.stderr)
        return EXIT_USAGE
    ids = [i.strip() for i in args.items.split(",") if i.strip()]
    if args.out is None:
        _, items = select_items(args.bundle, ids, args.bundle_version)
    else:
        _, items = write_subset(args.bundle, args.out, ids, args.bundle_version)
    for item in items:
        print(f"{item.media.name}\t{item.media.stat().st_size}")
    return EXIT_OK


def _relabel(bundle: Path, out: Path | None, names: Path | None) -> int:
    from app.scripts.demo_seed import relabel

    if out is None or out.exists():
        print("relabel needs --out naming a directory that does not exist yet", file=sys.stderr)
        return EXIT_USAGE
    count = relabel.relabel_bundle(bundle, out, relabel.load_names(bundle, names))
    print(f"relabelled {count} conversation(s) into {out}")
    return EXIT_OK


# `validate`, `subset` and `relabel` are DB-free: they run on a host with no database or /app.
DB_COMMANDS = frozenset({"import", "export"})


def main(argv: list[str] | None = None) -> int:
    """CLI entry point; returns the exit code."""
    parser = argparse.ArgumentParser(prog="python -m app.scripts.demo_seed")
    parser.add_argument("command", choices=("validate", "import", "export", "subset", "relabel"))
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, help="export: the manifest naming the items")
    parser.add_argument(
        "--if-empty", action="store_true", help="import: only into an account owning no file"
    )
    parser.add_argument("--items", help="subset: comma-separated item ids, in order")
    parser.add_argument("--bundle-version", help="subset: refuse any other bundle version")
    parser.add_argument(
        "--out", type=Path, help="subset: write the selection as a bundle here; relabel: the copy"
    )
    parser.add_argument("--names", type=Path, help="relabel: JSON {item id: {label: name}}")
    args = parser.parse_args(argv)
    if args.command in DB_COMMANDS:
        release_cli_statement_timeout()
    try:
        if args.command == "subset":
            return _subset(args)
        if args.command == "relabel":
            return _relabel(args.bundle, args.out, args.names)
        if args.command == "export":
            return _export(args.bundle, args.manifest)
        if args.command == "validate":
            version, items = load_bundle(args.bundle)
            conversations = load_conversations(args.bundle, {i.id for i in items})
            print(
                f"bundle {version}: {len(items)} item(s), all licences allowed, "
                f"{len(conversations)} conversation(s)"
            )
            return EXIT_OK
        return _import(args.bundle, if_empty=args.if_empty)
    except BundleError as exc:
        for problem in exc.problems:
            print(f"bundle: {problem}", file=sys.stderr)
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
