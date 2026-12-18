"""Privacy export archives are an erasure-receipt store: counted, deleted, per scope (issue #1132).

An account erasure takes the user's whole ``exports/<user uuid>/`` prefix; an organization-member
erasure takes only the archives stamped with that organization, by exact key. The receipt counts
the same targets before and after, so a survivor reads as a residual.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.services.erasure_receipt import destroy_extras
from app.services.erasure_receipt import stores_external
from app.services.erasure_receipt.types import Captured
from app.services.erasure_receipt.types import ErasureScope
from app.services.storage import storage_versions

USER_UUID = "0192f3a0-0000-7000-8000-000000000001"
PREFIX = f"exports/{USER_UUID}/"
ORG_KEY = f"exports/{USER_UUID}/0192f3a0-0000-7000-8000-0000000000aa.zip"


def test_the_store_is_registered_for_user_and_member_erasures_only():
    (store,) = [s for s in stores_external.EXTERNAL_STORES if s.key == "s3.media.exports"]
    assert (store.group, store.disposition) == ("s3", "deleted")
    assert store.scopes == ("user", "org_member")


@pytest.fixture
def removals(monkeypatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake(client, bucket, *, names=None, prefix=None):
        calls.append(
            {"bucket": bucket, "names": sorted(names) if names else None, "prefix": prefix}
        )

    monkeypatch.setattr(storage_versions, "remove_completely", fake)
    return calls


def test_an_account_erasure_removes_the_whole_prefix(removals):
    errors: list[dict[str, Any]] = []
    destroy_extras.erase_exports(Captured(export_targets=[PREFIX]), errors)

    assert errors == []
    assert [(c["prefix"], c["names"]) for c in removals] == [(PREFIX, None)]


def test_a_member_erasure_removes_exactly_the_named_archives(removals):
    destroy_extras.erase_exports(Captured(export_targets=[ORG_KEY]), [])
    assert [(c["prefix"], c["names"]) for c in removals] == [(None, [ORG_KEY])]


def test_nothing_captured_removes_nothing(removals):
    destroy_extras.erase_exports(Captured(), [])
    assert removals == []


def test_a_survivor_is_a_recorded_error_and_the_next_target_is_still_tried(monkeypatch):
    tried: list[str] = []

    def fake(client, bucket, *, names=None, prefix=None):
        tried.append(prefix or ",".join(names))
        if prefix:
            raise RuntimeError(f"left a version of {USER_UUID}")

    monkeypatch.setattr(storage_versions, "remove_completely", fake)
    errors: list[dict[str, Any]] = []
    destroy_extras.erase_exports(Captured(export_targets=[PREFIX, ORG_KEY]), errors)

    assert tried == [PREFIX, ORG_KEY]
    assert errors == [
        {"stage": "export_archive", "error": "export_archive cleanup failed (RuntimeError)"}
    ]
    assert USER_UUID not in repr(errors)  # the subject's uuid never reaches the receipt


@pytest.mark.parametrize("kind", ["user", "org_member"])
def test_erase_extras_runs_it_for_both_scopes(monkeypatch, kind):
    seen: list[list[str]] = []
    monkeypatch.setattr(destroy_extras, "erase_exports", lambda c, e: seen.append(c.export_targets))
    for name in (
        "erase_lockout",
        "erase_object_prefixes",
        "erase_derived_cache",
        "erase_temp_objects",
        "erase_live_archives",
        "abort_multipart",
        "erase_mirror",
    ):
        monkeypatch.setattr(destroy_extras, name, lambda *a, **k: None)

    destroy_extras.erase_extras(
        ErasureScope(kind=kind, user_id=1, organization_id=2), Captured(export_targets=[PREFIX]), []
    )
    assert seen == [[PREFIX]]


def test_the_receipt_counts_the_same_targets_with_exact_keys_exact(monkeypatch):
    """A prefix counts everything under it; a key counts only itself (not ``<key>.bak``)."""
    listed = [
        SimpleNamespace(object_name=ORG_KEY, is_dir=False),
        SimpleNamespace(object_name=ORG_KEY + ".bak", is_dir=False),
        SimpleNamespace(object_name=ORG_KEY, is_dir=False),  # a second VERSION of the key
    ]
    asked: list[tuple[str, bool]] = []

    class Client:
        def list_objects(self, bucket, *, prefix, recursive, include_version):
            asked.append((prefix, include_version))
            return iter(listed)

    monkeypatch.setattr(stores_external, "_client", lambda: Client())
    scope = ErasureScope(kind="org_member", user_id=1, organization_id=2)

    assert stores_external._s3_exports(scope, Captured(export_targets=[ORG_KEY])) == 2
    assert stores_external._s3_exports(scope, Captured(export_targets=[PREFIX])) == 3
    assert stores_external._s3_exports(scope, Captured()) == 0
    assert all(version for _, version in asked)  # noncurrent versions and delete markers count
