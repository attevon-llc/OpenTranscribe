"""Every code path that destroys a recording names WHY, and the table below is that record (#1213).

``derived_message_policy.state_for`` turns the reason into what happens to the chat answers
derived from the file, and the legal tier also strips the scopes. A destroy path added without a
decision would silently take the ordinary tier. This test walks ``app/`` for every call to the
destroy entry points and compares the trigger each passes with the table: a new call fails until
a person has written down which tier it belongs to.

Wrappers that pass no ``trigger`` are the ordinary tier by construction (the default); the
only erasure caller is the GDPR step, and the only legal-removal caller is the takedown removal.
"""

from __future__ import annotations

import ast
import functools
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

APP = Path(__file__).resolve().parents[3] / "app"
ENTRY_POINTS = {"purge_media_file", "auto_delete_media_file", "apply_on_destroy"}
ORDINARY = "(default: ordinary)"

#: ``(path under app/, entry point, trigger as written)`` -> why that destroy has that tier.
EXPECTED: dict[tuple[str, str, str], str] = {
    ("scripts/corpus_injection/purge.py", "purge_media_file", ORDINARY): "operator corpus purge",
    ("api/endpoints/files/cancel_upload.py", "purge_media_file", ORDINARY): "upload cancelled",
    ("tasks/live/live_handoff.py", "purge_media_file", ORDINARY): "live session handed off",
    ("services/files/file_hash.py", "purge_media_file", ORDINARY): "duplicate upload removed",
    ("services/trash/trash_purge.py", "purge_media_file", ORDINARY): "owner purge, empty, due",
    ("tasks/files/cleanup.py", "auto_delete_media_file", ORDINARY): "retention expiry",
    (
        "services/files/file_cleanup_service.py",
        "purge_media_file",
        ORDINARY,
    ): "auto_delete_media_file, the retention alias",
    (
        "services/files/file_cleanup_service.py",
        "apply_on_destroy",
        "trigger=trigger or DestroyTrigger.ORDINARY",
    ): "purge_media_file's own hook; the caller's trigger, ordinary when none",
    (
        "services/accounts/user_deletion_service.py",
        "apply_on_destroy",
        "trigger=DestroyTrigger.ORDINARY",
    ): "an administrator removes an account (the user's own chats go with it)",
    (
        "services/privacy/gdpr_erasure_steps.py",
        "purge_media_file",
        "trigger=DestroyTrigger.ERASURE",
    ): "GDPR erasure: the legal tier",
    (
        "services/takedown/takedown_removal.py",
        "purge_media_file",
        "trigger=DestroyTrigger.LEGAL_REMOVAL",
    ): "removal under an upheld takedown: the legal tier, the only takedown path that takes the chat",
}


def _callee(node: ast.Call) -> str | None:
    func = node.func
    name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
    return name if name in ENTRY_POINTS else None


def _trigger(node: ast.Call) -> str:
    for keyword in node.keywords:
        if keyword.arg == "trigger":
            return f"trigger={ast.unparse(keyword.value)}"
    return ORDINARY


@functools.cache
def _calls() -> frozenset[tuple[str, str, str]]:
    found: set[tuple[str, str, str]] = set()
    for path in sorted(APP.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and (name := _callee(node)):
                found.add((path.relative_to(APP).as_posix(), name, _trigger(node)))
    return frozenset(found)


def test_every_destroy_call_is_in_the_table_with_the_trigger_it_names():
    found = _calls()

    unlisted = sorted(found - EXPECTED.keys())
    assert not unlisted, (
        "a recording is destroyed here without a decision about its chat answers; add the call "
        f"to EXPECTED with the tier it belongs to (issue #1213): {unlisted}"
    )


def test_the_table_has_no_stale_row():
    stale = sorted(EXPECTED.keys() - _calls())
    assert not stale, f"these rows name a call that no longer exists: {stale}"


def test_the_only_erasure_caller_is_the_gdpr_step():
    erasers = {key[0] for key in EXPECTED if "ERASURE" in key[2]}
    assert erasers == {"services/privacy/gdpr_erasure_steps.py"}
    assert {key[0] for key in _calls() if "ERASURE" in key[2]} == erasers


def test_the_only_legal_removal_caller_is_the_takedown_removal():
    removers = {key[0] for key in EXPECTED if "LEGAL_REMOVAL" in key[2]}
    assert removers == {"services/takedown/takedown_removal.py"}
    assert {key[0] for key in _calls() if "LEGAL_REMOVAL" in key[2]} == removers
