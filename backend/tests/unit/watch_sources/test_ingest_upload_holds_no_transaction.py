"""The MinIO upload of a watch import runs with no transaction open (known red KR-A013).

``_finalize_media_ingest`` used to create the ``MediaFile`` row, then upload the file while the
caller's session held that uncommitted row, so a 15 GB import over a slow link kept a transaction
idle for minutes (and needed ``SET LOCAL idle_in_transaction_session_timeout = 0`` to survive).
The row is now committed first and the upload gets plain data only.
"""

from __future__ import annotations

import uuid as uuid_pkg

import pytest

from app.core.exceptions import StorageError
from app.models.media import MediaFile
from app.models.watch_source import WatchSource
from app.models.watch_source import WatchSourceFile


def _source_and_row(db, owner, filename: str):
    source = WatchSource(
        uuid=uuid_pkg.uuid4(),
        name=f"src_{uuid_pkg.uuid4().hex[:8]}",
        source_type="local",
        user_id=owner.id,
        created_by=owner.id,
        auto_transcribe=False,
    )
    db.add(source)
    db.commit()
    row = WatchSourceFile(
        uuid=uuid_pkg.uuid4(),
        watch_source_id=source.id,
        remote_path=f"/watch/{filename}",
        filename=filename,
        status="importing",
    )
    db.add(row)
    db.flush()
    return source, row


@pytest.fixture
def local_file(monkeypatch, tmp_path):
    import app.services.watch_sources.processing as processing

    monkeypatch.setattr(
        processing, "validate_uploaded_file", lambda fp, mime, fn: (True, "video/mp4")
    )
    monkeypatch.setattr(processing, "_notify_file_created", lambda *a, **k: None)
    path = tmp_path / "sample.mp4"
    path.write_bytes(b"\x00" * 128)
    return str(path)


def test_the_row_is_committed_before_the_upload_starts(
    db_session, normal_user, local_file, monkeypatch
):
    import app.services.storage.objects as objects_minio_service
    from app.services.watch_sources.processing import ingest_prepared_file

    source, row = _source_and_row(db_session, normal_user, "sample.mp4")
    events: list[str] = []
    real_commit = db_session.commit

    def commit() -> None:
        events.append("commit")
        real_commit()

    monkeypatch.setattr(db_session, "commit", commit)
    monkeypatch.setattr(
        objects_minio_service, "upload_file_tuned", lambda **kwargs: events.append("upload")
    )

    result = ingest_prepared_file(db_session, source, local_file, filename="sample.mp4", row=row)

    assert result.status == "imported"
    assert "upload" in events and "commit" in events
    assert events.index("commit") < events.index("upload"), (
        "the upload ran with the new MediaFile row still uncommitted"
    )


def test_a_failed_upload_leaves_no_half_imported_media_row(
    db_session, normal_user, local_file, monkeypatch
):
    import app.services.storage.objects as objects_minio_service
    from app.services.watch_sources.processing import ingest_prepared_file

    def refuse(**kwargs):
        raise StorageError("bucket unavailable")

    monkeypatch.setattr(objects_minio_service, "upload_file_tuned", refuse)
    source, row = _source_and_row(db_session, normal_user, "failing.mp4")
    before = db_session.query(MediaFile).filter(MediaFile.user_id == normal_user.id).count()

    with pytest.raises(StorageError):
        ingest_prepared_file(db_session, source, local_file, filename="failing.mp4", row=row)

    after = db_session.query(MediaFile).filter(MediaFile.user_id == normal_user.id).count()
    assert after == before, "a failed upload left a MediaFile row with no object behind it"
