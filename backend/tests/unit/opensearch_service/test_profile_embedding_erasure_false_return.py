"""GDPR profile-embedding erasure must not report success when the delete did not happen (E-5).

``remove_profile_embedding`` returns ``False`` for "the cluster could not answer" (and the
client being absent); ``_erase_profile_embedding`` only recorded an error when something raised,
so an unreachable OpenSearch left the biometric document in place while the erasure counted
as complete. An already-absent document is the erased state, so it must read as success: the
reconciliation sweep re-runs an erasure and would otherwise never finish it.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from opensearchpy.exceptions import ConnectionError as OpenSearchConnectionError
from opensearchpy.exceptions import NotFoundError

from app.services.privacy import gdpr_voiceprint_erasure


def _erase(monkeypatch, returns: bool) -> list[dict]:
    import app.services.opensearch_service as os_service

    monkeypatch.setattr(os_service, "remove_profile_embedding", MagicMock(return_value=returns))
    errors: list[dict] = []
    gdpr_voiceprint_erasure._erase_profile_embedding("p-uuid", errors)
    return errors


def test_a_false_from_the_delete_is_recorded_as_a_failure(monkeypatch):
    errors = _erase(monkeypatch, returns=False)

    assert [e["stage"] for e in errors] == ["profile_embedding"]
    assert errors[0]["profile_uuid"] == "p-uuid"


def test_a_true_from_the_delete_records_nothing(monkeypatch):
    assert _erase(monkeypatch, returns=True) == []


class _Client:
    def __init__(self, error: Exception | None) -> None:
        self.error = error
        self.deleted: list[tuple[str, str]] = []

    def delete(self, **kwargs: str) -> dict:
        if self.error is not None:
            raise self.error
        self.deleted.append((kwargs["index"], kwargs["id"]))
        return {"result": "deleted"}


@pytest.fixture
def remove(monkeypatch):
    from app.services.opensearch_service import client as os_client
    from app.services.opensearch_service import profiles

    def run(error: Exception | None) -> tuple[bool, _Client]:
        fake = _Client(error)
        monkeypatch.setattr(os_client, "opensearch_client", fake)
        monkeypatch.setattr(profiles, "get_speaker_index", lambda: "speakers_test")
        monkeypatch.setattr(profiles, "_safe_index_exists", lambda _name: False)
        return profiles.remove_profile_embedding("p-uuid"), fake

    return run


def test_a_deleted_document_is_success(remove):
    ok, fake = remove(None)

    assert ok is True
    assert fake.deleted == [("speakers_test", "profile_p-uuid")]


def test_an_already_absent_document_is_success(remove):
    ok, _ = remove(NotFoundError(404, "not_found", {}))

    assert ok is True


def test_an_unreachable_cluster_is_failure(remove):
    ok, _ = remove(OpenSearchConnectionError("N/A", "down", Exception()))

    assert ok is False
