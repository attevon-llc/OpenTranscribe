"""Who may mutate a shared file: viewers are refused, editors and owners get through.

``get_file_by_uuid_with_permission`` (``app/services/access/uuid_helpers.py``) takes a keyword-only
``min_permission`` (default ``"viewer"``). Every endpoint that changes a file, spends LLM
budget or cancels work passes ``"editor"``, so a read-only collaborator on a shared file
cannot trigger destructive work. The route table below drives one refusal test and one
admission test; the AST guard further down keeps the set of gated endpoints honest.
"""

from __future__ import annotations

import ast
import pathlib
from collections import Counter
from dataclasses import dataclass
from typing import Any

import pytest
from fixtures.media_rows import add_media_file
from fixtures.tag_recorders import share_file

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.media import TranscriptSegment
from app.services.media.video_processing_service import VideoProcessingService
from app.services.storage.minio_bucket_admin import MinIOService
from app.services.storage.storage_versions import RemovalResult

API_ENDPOINTS_DIR = pathlib.Path(__file__).resolve().parents[2] / "app" / "api" / "endpoints"

# An editor's request must get past the permission gate and must not crash. The exact status
# depends on storage, ffmpeg or retry-ceiling state the test environment does not control.
ADMITTED = "admitted"


@dataclass(frozen=True)
class Route:
    """One mutating endpoint: how to call it, what it needs, and what an editor gets back."""

    name: str
    method: str
    path: str
    editor_status: int | str | None
    body: dict[str, Any] | None = None
    with_segment: bool = False
    status: FileStatus = FileStatus.COMPLETED
    active_task_id: str | None = None
    editor_detail: str | None = None

    def __str__(self) -> str:
        return self.name


# ``editor_status=None`` means the editor case is not asserted for that route.
ROUTES = [
    Route("reprocess", "POST", "/api/files/{file}/reprocess", ADMITTED, body={}),
    Route("my-files-retry", "POST", "/api/my-files/{file}/retry", None),
    Route("retry-summary", "POST", "/api/files/{file}/retry-summary", None, with_segment=True),
    Route("summarize", "POST", "/api/files/{file}/summarize", None, body={}, with_segment=True),
    Route(
        "identify-speakers",
        "POST",
        "/api/files/{file}/identify-speakers",
        400,
        with_segment=True,
        editor_detail="No speakers",
    ),
    Route("auto-label", "POST", "/api/files/{file}/auto-label", None, with_segment=True),
    Route("update", "PUT", "/api/files/{file}", 200, body={"title": "renamed-by-editor"}),
    Route(
        "edit-segment",
        "PUT",
        "/api/files/{file}/transcript/segments/{segment}",
        200,
        body={"text": "edited by editor"},
        with_segment=True,
    ),
    Route(
        "cancel",
        "POST",
        "/api/files/{file}/cancel",
        200,
        status=FileStatus.PROCESSING,
        active_task_id="11111111-1111-1111-1111-111111111111",
    ),
    Route("retry", "POST", "/api/files/{file}/retry", 200, status=FileStatus.ERROR),
    Route("recover", "POST", "/api/files/{file}/recover", ADMITTED, status=FileStatus.ERROR),
    Route("clear-cache", "DELETE", "/api/files/{file}/cache", 204),
    Route("refresh-analytics", "POST", "/api/files/{file}/analytics/refresh", ADMITTED),
    Route("generate-waveform", "POST", "/api/files/{file}/waveform/generate", ADMITTED),
]
EDITOR_ROUTES = [r for r in ROUTES if r.editor_status is not None]
OWNER_ROUTES = [r for r in ROUTES if r.name in {"reprocess", "update"}]


@pytest.fixture(autouse=True)
def deleted_keys(monkeypatch) -> list[list[str]]:
    """Cut the two external seams a permitted request would otherwise reach.

    ``cancel_active_task`` calls ``celery_app.control.revoke()``, a broker round trip that
    SKIP_CELERY does not stub. ``clear_video_cache`` talks to MinIO through ``delete_objects``,
    which CI has no server for; the recorded key batches are returned for the cache test.
    """
    from app.core.celery import celery_app

    deleted: list[list[str]] = []

    def fake_delete_objects(self, bucket, names):
        deleted.append(list(names))
        return RemovalResult(len(names))

    monkeypatch.setattr(celery_app.control, "revoke", lambda *a, **k: None)
    monkeypatch.setattr(VideoProcessingService, "_ensure_cache_bucket_exists", lambda self: None)
    monkeypatch.setattr(MinIOService, "list_objects", lambda self, b, prefix, recursive=True: [])
    monkeypatch.setattr(MinIOService, "delete_objects", fake_delete_objects)
    return deleted


def _seed(db, owner, route: Route) -> tuple[MediaFile, TranscriptSegment | None]:
    media_file = add_media_file(
        db,
        owner.id,
        prefix="mutation_perm",
        status=route.status,
        active_task_id=route.active_task_id,
    )
    segment = None
    if route.with_segment:
        segment = TranscriptSegment(
            media_file_id=media_file.id, start_time=0.0, end_time=1.0, text="hello world"
        )
        db.add(segment)
        db.commit()
        db.refresh(media_file)
    return media_file, segment


def _call(actor, route: Route, media_file, segment):
    url = route.path.format(file=media_file.uuid, segment=segment.uuid if segment else "")
    kwargs = {} if route.body is None else {"json": route.body}
    return actor.request(route.method, url, **kwargs)


def _outcome_matches(response, route: Route) -> bool:
    if route.editor_status == ADMITTED:
        matches = response.status_code not in (401, 403) and response.status_code < 500
    else:
        matches = response.status_code == route.editor_status
    if matches and route.editor_detail:
        matches = route.editor_detail in response.json()["detail"]
    return matches


@pytest.mark.parametrize("route", ROUTES, ids=str)
def test_viewer_is_refused(route, as_owner, as_guest):
    media_file, segment = _seed(as_owner.db, as_owner.user, route)
    share_file(as_owner.db, as_owner.user, as_guest.user, media_file, permission="viewer")

    response = _call(as_guest, route, media_file, segment)

    assert response.status_code == 403, response.text


@pytest.mark.parametrize("route", EDITOR_ROUTES, ids=str)
def test_editor_is_admitted(route, as_owner, as_guest):
    media_file, segment = _seed(as_owner.db, as_owner.user, route)
    share_file(as_owner.db, as_owner.user, as_guest.user, media_file, permission="editor")

    response = _call(as_guest, route, media_file, segment)

    assert _outcome_matches(response, route), (
        route.editor_status,
        response.status_code,
        response.text,
    )


@pytest.mark.parametrize("route", OWNER_ROUTES, ids=str)
def test_owner_is_admitted(route, as_owner):
    media_file, segment = _seed(as_owner.db, as_owner.user, route)

    response = _call(as_owner, route, media_file, segment)

    assert _outcome_matches(response, route), (
        route.editor_status,
        response.status_code,
        response.text,
    )


def test_editor_rename_is_stored(as_owner, as_guest):
    route = next(r for r in ROUTES if r.name == "update")
    media_file, _ = _seed(as_owner.db, as_owner.user, route)
    share_file(as_owner.db, as_owner.user, as_guest.user, media_file, permission="editor")

    response = _call(as_guest, route, media_file, None)

    assert response.json()["title"] == "renamed-by-editor"


def test_editor_cache_clear_deletes_this_files_derived_keys(as_owner, as_guest, deleted_keys):
    route = next(r for r in ROUTES if r.name == "clear-cache")
    media_file, _ = _seed(as_owner.db, as_owner.user, route)
    share_file(as_owner.db, as_owner.user, as_guest.user, media_file, permission="editor")

    _call(as_guest, route, media_file, None)

    # One batch, holding this file's derived keys (plus legacy audio keys naming no file id).
    assert len(deleted_keys) == 1
    assert any(k.startswith(f"derived/{media_file.id}_") for k in deleted_keys[0])


@pytest.mark.parametrize("permission", ["viewer", "editor"])
def test_shared_file_survives_a_delete_attempt(permission, as_owner, as_guest):
    """Delete is not an editor right (issue #1103): only the owner, an org admin of the file's
    organization, or a platform admin may delete. Full matrix in ``test_delete_permissions.py``."""
    media_file = add_media_file(as_owner.db, as_owner.user.id, prefix="mutation_perm")
    share_file(as_owner.db, as_owner.user, as_guest.user, media_file, permission=permission)

    response = as_guest.delete(f"/api/files/{media_file.uuid}")

    assert response.status_code == 403
    # ``client`` shares ``db_session`` (savepoint-isolated), so a re-fetch sees what the
    # request did: a 403 that still removed the row would be worse than no check.
    as_owner.db.expire_all()
    assert as_owner.db.get(MediaFile, media_file.id) is not None


# ---------------------------------------------------------------------------
# Anti-drift guard: every ``min_permission="editor"`` call site in the codebase
# must be represented in ``MUTATING_ENDPOINTS`` below. This is an AST scan (not a
# text grep) so it cannot be fooled by the string appearing in a docstring/comment
# (``crud.py``'s ``get_media_file_by_uuid`` docstring literally contains the text
# ``min_permission="editor"`` as documentation).
#
# ⚠️ The table is anchored on ``(module, enclosing function)``, NOT on file:line.
# It used to be keyed by line number, and that made it a tripwire for code motion
# rather than for new call sites: ANY edit anywhere above a tracked call — an
# unrelated exception-echo fix, a new endpoint added earlier in the file, a merge —
# shifted every row below it and failed the build. It was re-anchored five separate
# times in this file's history (see the deleted comments in git log), twice in a
# single day by two different agents, each time restating "a file:line table has to
# be re-derived". The enclosing function is what actually IDENTIFIES a call site:
# it survives line motion, and it changes exactly when the call site genuinely moves
# to a different endpoint. The line numbers are still collected, but only to put a
# jump target in the failure message — they are never compared.
#
# A function may legitimately hold more than one ``min_permission="editor"`` call,
# so the comparison is a MULTISET (``Counter``), not a set: adding a second call
# inside an already-tracked function is still a new call site and still fails.
# ---------------------------------------------------------------------------

# Key identifying one call site: (path relative to app/api/endpoints, enclosing scope).
SiteKey = tuple[str, str]
# A located call site: its key plus the line it currently sits on (diagnostics only).
Site = tuple[SiteKey, int]

MODULE_SCOPE = "<module>"


def _scope_ranges(tree: ast.Module) -> list[tuple[int, int, str]]:
    """``(first_line, last_line, dotted_name)`` for every def/class in ``tree``.

    Dotted so a call moved into a nested helper reads as the distinct site it is
    (``recover_file.\\_do_recover``) rather than silently inheriting its parent's key.
    """
    ranges: list[tuple[int, int, str]] = []

    def descend(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                name = f"{prefix}.{child.name}" if prefix else child.name
                ranges.append((child.lineno, child.end_lineno or child.lineno, name))
                descend(child, name)
            else:
                descend(child, prefix)

    descend(tree, "")
    return ranges


def _enclosing_scope(ranges: list[tuple[int, int, str]], lineno: int) -> str:
    """Innermost def/class containing ``lineno``, or ``<module>`` for a top-level call."""
    containing = [r for r in ranges if r[0] <= lineno <= r[1]]
    if not containing:
        return MODULE_SCOPE
    return min(containing, key=lambda r: r[1] - r[0])[2]


def _find_min_permission_editor_sites() -> list[Site]:
    """AST-scan every module under ``app/api/endpoints`` for a real
    ``min_permission="editor"`` keyword argument (not a docstring mention).

    Returns ``((relative_path, enclosing_scope), lineno)`` pairs, sorted. Only the
    key half is compared against ``MUTATING_ENDPOINTS``; ``lineno`` rides along so a
    failure can still name a file:line to jump to.
    """
    sites: list[Site] = []
    for path in sorted(API_ENDPOINTS_DIR.rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        ranges = _scope_ranges(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            for kw in node.keywords:
                if (
                    kw.arg == "min_permission"
                    and isinstance(kw.value, ast.Constant)
                    and kw.value.value == "editor"
                ):
                    key = (
                        str(path.relative_to(API_ENDPOINTS_DIR)),
                        _enclosing_scope(ranges, node.lineno),
                    )
                    sites.append((key, node.lineno))
    return sorted(sites)


# One row per real ``min_permission="editor"`` call site (25 as of issue #588), keyed
# by the module and the endpoint function the call sits in. The 10 in
# ``files/{crud,management,__init__,waveform}.py`` are the ones issue #588 part 2 added;
# the rest (``files/reprocess.py``, ``files/summary_status.py``, ``media_collections/media_collections.py``,
# ``summaries/summarization.py``, ``jobs/tasks_file_repair.py``, ``summaries/topics.py``, ``files/user_files.py``) came from part 1
# and are listed here so the guard's inventory matches the codebase exactly.
#
# ⚠️ EDIT THIS TABLE ONLY WHEN AN ENDPOINT GAINS OR LOSES A CALL SITE. Moving code around
# inside a module must NOT require a change here — if it does, the anchoring regressed and
# that, not the row, is the bug. Re-derive rather than hand-edit:
#   cd backend && python3 -c "import tests.api.test_file_mutation_permissions as t; \
#     [print(k) for k, _ in t._find_min_permission_editor_sites()]"
MUTATING_ENDPOINTS: list[SiteKey] = [
    ("files/__init__.py", "clear_video_cache"),
    ("files/__init__.py", "refresh_analytics"),
    ("files/crud.py", "update_media_file"),
    # ``delete_media_file`` left this table in issue #1103: delete is no longer an
    # editor right and resolves through ``services/access/delete_permissions.py`` instead
    # (owner, org admin of the file's organization, or platform admin).
    ("files/crud.py", "update_single_transcript_segment"),
    ("files/management.py", "cancel_file_processing"),
    ("files/management.py", "retry_file_processing"),
    ("files/management.py", "recover_file"),
    ("files/bulk_actions.py", "_process_single_file_action"),
    ("files/reprocess.py", "process_file_reprocess"),
    # The async summary routes off-load their checks to a sync helper (concurrency part 2),
    # so the call site's enclosing function is the helper, not the route.
    ("files/summary_status.py", "_retry_preconditions"),
    ("files/waveform.py", "generate_waveform_for_file"),
    # Speaker writes: a speaker is reached through its file (``require_speaker_access``).
    ("speakers/speaker_profiles_matching.py", "assign_speaker_to_profile"),
    ("speakers/speakers.py", "create_speaker"),
    ("speakers/speakers_suggestions.py", "verify_speaker_identification"),
    ("speakers/speakers_suggestions.py", "confirm_speaker_gender"),
    ("speakers/speakers_merge.py", "merge_speakers"),  # source and target
    ("speakers/speakers_merge.py", "merge_speakers"),
    ("speakers/speakers.py", "update_speaker"),
    ("speakers/speakers.py", "delete_speaker"),
    ("media_collections/media_collections.py", "update_collection"),
    ("media_collections/media_collections_membership.py", "add_media_to_collection"),
    ("media_collections/media_collections_membership.py", "remove_media_from_collection"),
    ("summaries/summarization.py", "_summarize_preconditions"),
    ("summaries/summarization.py", "_identify_speakers_preconditions"),
    ("summaries/summarization.py", "delete_summary"),
    # Distinct from files/management.py's and files/user_files.py's same-named endpoints —
    # the module is half the key, so the three never collapse into one row.
    ("jobs/tasks_file_repair.py", "retry_file_processing"),
    ("jobs/tasks_file_repair.py", "fix_inconsistent_file"),  # admin-only, tenant gate (#1122)
    ("summaries/topics.py", "batch_extract_topics"),
    ("summaries/topics.py", "auto_label_single_file"),
    ("summaries/topics.py", "extract_topics"),
    ("summaries/topics.py", "apply_topic_suggestions"),
    ("summaries/topics.py", "dismiss_topic_suggestions"),
    ("files/user_files.py", "retry_file_processing"),
]


def test_min_permission_editor_sites_match_the_codebase():
    """Fails on any DRIFT between the code and ``MUTATING_ENDPOINTS`` — a call site that
    already carries ``min_permission="editor"`` and was never added to the table, or a
    table row whose call site was removed from the code. The failure names the current
    file:line of every offending site even though the comparison ignores line numbers.

    ⚠️ Scope boundary, not an unprotected-endpoint detector: ``_find_min_permission_
    editor_sites`` only finds call sites that ALREADY pass ``min_permission="editor"``.
    A brand-new mutating endpoint added with NO permission check at all produces no AST
    match, so it is absent from both ``actual`` and ``expected`` — ``missing_from_table``
    and ``missing_from_code`` are both empty, and this test PASSES having said nothing
    about whether that endpoint is protected. This is a regression ratchet for sites this
    table already knows about, not a scan for sites it does not (issue #620 item 8e).
    """
    located = _find_min_permission_editor_sites()
    assert located, (
        'The AST scan found NO min_permission="editor" call sites at all. Either every '
        "mutating endpoint lost its permission gate, or the scanner stopped matching — "
        "both are failures, and an empty scan must never read as 'no drift'."
    )

    lines_by_key: dict[SiteKey, list[int]] = {}
    for key, lineno in located:
        lines_by_key.setdefault(key, []).append(lineno)

    actual = Counter(key for key, _ in located)
    expected = Counter(MUTATING_ENDPOINTS)

    def _describe(counts: Counter[SiteKey]) -> str:
        return ", ".join(
            f"{module}::{scope} (x{n}, line(s) {lines_by_key.get((module, scope), ['?'])})"
            for (module, scope), n in sorted(counts.items())
        )

    missing_from_table = actual - expected
    missing_from_code = expected - actual

    assert not missing_from_table, (
        f'Found min_permission="editor" call site(s) not tracked in MUTATING_ENDPOINTS: '
        f"{_describe(missing_from_table)}. Add them to the table above — and note the key is "
        f"(module, enclosing function), so this is a REAL new site, not a line shift."
    )
    assert not missing_from_code, (
        f"MUTATING_ENDPOINTS references site(s) no longer present in the code: "
        f"{_describe(missing_from_code)}. Remove the stale row(s)."
    )
    assert actual == expected


# ---------------------------------------------------------------------------
# Bulk action funnel: ``POST /files/management/bulk-action`` sends every action through one
# ``min_permission="editor"`` call in ``_process_single_file_action``. A viewer gets a per-file
# soft failure (not a top-level 403, see files/management.py) for each action, and a file
# targeted by "delete" survives.
# ---------------------------------------------------------------------------

BULK_ACTIONS = [
    "delete",
    "retry",
    "cancel",
    "recover",
    "reprocess",
    "summarize",
    "redact",
    "identify_speakers",
    "add_tag",
    "remove_tag",
]


def test_the_bulk_action_table_lists_every_action():
    assert len(BULK_ACTIONS) == len(set(BULK_ACTIONS)) == 10


@pytest.mark.parametrize("action", BULK_ACTIONS)
def test_viewer_cannot_bulk_act_on_shared_file(action, as_owner, as_guest):
    route = Route("bulk", "POST", "", None, with_segment=True)
    media_file, _ = _seed(as_owner.db, as_owner.user, route)
    share_file(as_owner.db, as_owner.user, as_guest.user, media_file, permission="viewer")
    body: dict[str, Any] = {"file_uuids": [str(media_file.uuid)], "action": action}
    if action.endswith("_tag"):
        body["tag_name"] = "some-tag"

    response = as_guest.post("/api/files/management/bulk-action", json=body)

    assert response.status_code == 200, response.text
    result = response.json()[0]
    assert result["success"] is False
    # Delete has its own permission rule and a per-file FORBIDDEN code (#1103).
    assert result["error"] == ("FORBIDDEN" if action == "delete" else "HTTP_ERROR")
    as_owner.db.expire_all()
    assert as_owner.db.get(MediaFile, media_file.id) is not None
