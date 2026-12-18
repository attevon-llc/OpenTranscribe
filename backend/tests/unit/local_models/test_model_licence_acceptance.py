"""Model licence acceptance (D15): the record file, its import and the catalog gate.

The engine writes ``acceptances.jsonl`` (Rust, ``models/acceptance.rs``) and the application
appends to it from the admin UI; the application imports it into ``model_licence_acceptance``.
DB-backed tests need Postgres (``scripts/test/run-backend-tests.sh --throwaway-db``).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.core import local_asr_catalog as catalog
from app.services.local_models import licence_acceptance as svc

pytestmark = pytest.mark.unit

V1 = hashlib.sha256(b"licence v1").hexdigest()
V2 = hashlib.sha256(b"licence v2").hexdigest()


def _gated(version: str = V1) -> catalog.LocalAsrModel:
    base = catalog.get("parakeet-tdt-0.6b-v3")
    assert base is not None
    return dataclasses.replace(base, acceptance_required=True, licence_sha256=version)


def _engine_line(model_id: str, version: str, **by) -> str:
    """A line as the Rust engine writes it (key order and compact separators)."""
    who = {"kind": "os_user", "os_user": "ops", "host": "box", "user_uuid": None, **by}
    record = {
        "schema": svc.SCHEMA,
        "model_id": model_id,
        "licence_id": "example-model-licence",
        "licence_sha256": version,
        "accepted_at": "2026-12-05T10:00:00Z",
        "accepted_by": who,
        "method": "flag",
        "tool_version": "0.8.0",
    }
    return json.dumps(record, separators=(",", ":"))


@pytest.fixture
def record_dir(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr(svc, "MODEL_LICENCES_DIR", str(tmp_path))
    return Path(tmp_path)


def _count(db, entry: catalog.LocalAsrModel) -> int:
    """Rows recording ``entry``'s licence version.

    Scoped to the entry because the table is not empty by default: an app startup (any
    ``TestClient``) commits the deployment's own record file from ``/model-licences``.
    """
    return int(
        db.execute(
            text(
                "SELECT count(*) FROM model_licence_acceptance"
                " WHERE model_id = :model_id AND licence_sha256 = :version"
            ),
            {"model_id": entry.engine_id, "version": entry.licence_sha256},
        ).scalar_one()
    )


def test_no_record_means_the_model_is_not_accepted(db_session, record_dir):
    entry = _gated()
    assert svc.import_file(db_session) == svc.ImportResult(0, 0)  # a missing file is empty
    assert svc.is_accepted(db_session, entry) is False
    assert svc.accepted_map(db_session, (entry,)) == {entry.id: False}


def test_a_model_without_a_licence_to_accept_is_always_offered(db_session, record_dir):
    plain = catalog.get("large-v3-turbo")
    assert plain is not None and not plain.acceptance_required
    assert svc.is_accepted(db_session, plain) is True
    assert svc.accepted_map(db_session, (plain,)) == {}


def test_an_engine_line_is_imported_once_and_accepts_that_version_only(db_session, record_dir):
    entry = _gated(V1)
    (record_dir / svc.LOG_FILE).write_text(_engine_line(entry.engine_id, V1) + "\n")
    assert svc.import_file(db_session).inserted == 1
    assert svc.import_file(db_session).inserted == 0  # idempotent on the line's sha256
    assert _count(db_session, entry) == 1
    assert svc.is_accepted(db_session, entry) is True
    # The licence changed and the manifest was re-pinned: the old acceptance does not count.
    assert svc.is_accepted(db_session, _gated(V2)) is False


def test_a_malformed_line_is_skipped_and_counted_and_never_consent(db_session, record_dir):
    entry = _gated()
    good = _engine_line(entry.engine_id, V1)
    bad = [
        "{not json",
        _engine_line(entry.engine_id, "xyz"),  # not a sha256
        good.replace('"flag"', '"telepathy"'),
        good.replace(svc.SCHEMA, "other/v9"),
        _engine_line(entry.engine_id, V1, kind="app_user"),  # an app user needs a uuid
    ]
    (record_dir / svc.LOG_FILE).write_text("\n".join([*bad, good, ""]))
    result = svc.import_file(db_session)
    assert (result.inserted, result.skipped_malformed) == (1, len(bad))


def test_the_admin_line_has_the_engine_wire_shape_and_is_imported(db_session, record_dir):
    entry = _gated()
    user = uuid4()
    svc.append_admin_acceptance(entry, user_uuid=user)
    line = (record_dir / svc.LOG_FILE).read_text()
    assert line.endswith("\n") and "\n" not in line[:-1]
    raw = json.loads(line)
    assert list(raw) == [
        "schema",
        "model_id",
        "licence_id",
        "licence_sha256",
        "accepted_at",
        "accepted_by",
        "method",
        "tool_version",
    ]
    assert list(raw["accepted_by"]) == ["kind", "os_user", "host", "user_uuid"]
    assert raw["method"] == "admin_ui" and raw["accepted_by"]["user_uuid"] == str(user)
    assert svc.import_file(db_session).inserted == 1
    assert svc.is_accepted(db_session, entry) is True


def test_appending_for_a_model_that_needs_no_acceptance_is_refused(record_dir):
    plain = catalog.get("large-v3-turbo")
    assert plain is not None
    with pytest.raises(ValueError, match="no licence"):
        svc.append_admin_acceptance(plain, user_uuid=uuid4())
    assert not (record_dir / svc.LOG_FILE).exists()
