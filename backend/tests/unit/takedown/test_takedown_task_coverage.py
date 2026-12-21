"""Every per-file content task stands down on a file under takedown (D-046).

Owner ruling 2026-12-21: a quarantined file is refused processing, whether or not the takedown
placed a legal hold (an organization takedown never does). The per-file content tasks are the
ones the legal-hold freeze gate classifies as content writers
(``fixtures/hold_freeze_task_tables.TASK_FREEZE_GUARDED``); every Celery task must be in that
gate, so a new content task lands in that table and then fails HERE until it is classified for
the takedown too.

Each one either names the CHAIN (each link calls the next by name) to a function that calls a
takedown guard (``TAKEDOWN_GUARD_CALLS``: the shared task backstops
``tasks/holds/hold_skip`` and ``legal.processing_gate.refusal_for_file``, or a takedown
predicate), or is exempt with a written reason. The shared backstops are pinned to reach the
takedown read itself, so a backstop that stops checking fails too. Self-tested below.
"""

from __future__ import annotations

from fixtures.hold_freeze_task_tables import TASK_FREEZE_GUARDED

from tests.unit.holds._hold_freeze_scanner import Index
from tests.unit.holds._hold_freeze_scanner import app_index
from tests.unit.holds._hold_freeze_scanner import build_index
from tests.unit.holds._hold_freeze_scanner import fn_name

#: The calls that decide "this file is under takedown, stand down".
TAKEDOWN_GUARD_CALLS = frozenset(
    {
        # The shared task backstops (pinned below to reach the takedown read).
        "file_is_frozen",
        "file_is_held",
        "refusal_for_file",
        "takedown_refusal_for_file",
        # The takedown predicates and the availability rule (quarantined OR trashed).
        "is_under_takedown",
        "refuse_if_under_takedown",
        "under_takedown_pred",
        "is_unavailable",
        "available_pred",
        "file_is_available",
    }
)

#: Each shared backstop -> the function that makes its takedown read.
BACKSTOPS: dict[str, tuple[str, ...]] = {
    "tasks/holds/hold_skip.py::file_is_frozen": ("tasks/holds/hold_skip.py::_under_takedown",),
    "tasks/holds/hold_skip.py::file_is_held": ("tasks/holds/hold_skip.py::_under_takedown",),
    "legal/processing_gate.py::refusal_for_file": ("legal/processing_gate.py::_under_takedown",),
    "legal/processing_gate.py::takedown_refusal_for_file": (
        "legal/processing_gate.py::_under_takedown",
    ),
}
#: What the backstops' last link must call.
TAKEDOWN_READS = frozenset({"is_quarantined"})

_SVC_LABEL = "services/tags/auto_label_service.py"

#: Content task -> chain to a function that calls a takedown guard.
TAKEDOWN_GUARDED: dict[str, tuple[str, ...]] = {
    "tasks/summaries/summarization.py::summarize_transcript_task": (),
    "tasks/summaries/topic_extraction.py::extract_topics_task": (),
    "tasks/summaries/topic_extraction.py::batch_extract_topics_task": (
        "tasks/summaries/topic_extraction.py::extract_topics_task",
    ),
    "tasks/speakers/speaker_identification_task.py::identify_speakers_llm_task": (),
    "tasks/tags/auto_labeling.py::group_batch_files_task": (
        f"{_SVC_LABEL}::group_batch_by_topics",
    ),
    "tasks/tags/auto_labeling.py::retroactive_auto_label_task": (
        "tasks/tags/auto_labeling.py::auto_label_batch_task",
        f"{_SVC_LABEL}::auto_apply_suggestions",
    ),
    "tasks/tags/auto_labeling.py::auto_label_batch_task": (
        f"{_SVC_LABEL}::auto_apply_suggestions",
    ),
    "tasks/redaction/redaction_task.py::redaction_detect_task": (),
    "tasks/redaction/redaction_task.py::redaction_reindex_all_task": (
        "tasks/redaction/redaction_task.py::_dispatch_reindex",
        "tasks/redaction/redaction_task.py::redaction_detect_task",
    ),
    "tasks/diarization/rediarize_task.py::rediarize_task": (),
    "tasks/speakers/speaker_attribute_task.py::detect_speaker_attributes_task": (),
    "tasks/embeddings/speaker_attribute_migration_task.py::detect_speaker_attributes_batch_task": (
        "tasks/embeddings/speaker_attribute_migration_task.py::write_prepared_gender",
    ),
    "tasks/embeddings/speaker_attribute_migration_task.py::migrate_speaker_attributes_task": (
        "tasks/embeddings/speaker_attribute_migration_task.py::_orchestrate_attributes",
        "tasks/embeddings/speaker_attribute_migration_task.py::detect_speaker_attributes_batch_task",
        "tasks/embeddings/speaker_attribute_migration_task.py::write_prepared_gender",
    ),
    "tasks/speakers/speaker_update_task.py::process_speaker_update_background": (
        "tasks/speakers/speaker_update_task.py::_run_matching_step",
        "tasks/speakers/speaker_update_task.py::_rescore_against_profile",
        "services/speakers/speaker_update.py::trigger_retroactive_matching",
        "services/speakers/speaker_update.py::_load_candidates",
        "services/speakers/speaker_label_queries.py::candidate_speaker_rows",
    ),
}

#: Content task -> why a quarantined file needs no takedown check in it.
TAKEDOWN_EXEMPT: dict[str, str] = {
    "tasks/storage/recovery_tasks.py::youtube_metadata_backfill": (
        "fills a missing title from the source's stored metadata: no transcript, audio or "
        "model is involved, and the title is not content the takedown is about"
    ),
    "tasks/storage/recovery_tasks.py::media_duration_backfill": (
        "fills a missing duration from the stored object's header: no transcript, audio "
        "decoding or model is involved"
    ),
}


def chain_problems(
    index: Index, key: str, chain: tuple[str, ...], calls: frozenset[str]
) -> list[str]:
    """Why ``key -> chain`` does not reach one of ``calls``; empty when it does."""
    links = [key, *chain]
    missing = [link for link in links if link not in index.calls]
    if missing:
        return [f"{key}: {link} does not exist" for link in missing]
    problems = [
        f"{key}: {caller} no longer calls {fn_name(callee)}"
        for caller, callee in zip(links, links[1:], strict=False)
        if fn_name(callee) not in index.calls[caller]
    ]
    if not index.calls[links[-1]] & calls:
        problems.append(f"{key}: {links[-1]} calls no takedown guard ({sorted(calls)})")
    return problems


def classification_problems(index: Index, content_tasks: set[str]) -> list[str]:
    """Unclassified, doubly classified, stale or unguarded content tasks."""
    problems: list[str] = []
    for key in sorted(content_tasks):
        homes = [key in TAKEDOWN_GUARDED, key in TAKEDOWN_EXEMPT]
        if not any(homes):
            problems.append(
                f"{key}: a content task not classified for the takedown; add a chain to "
                "TAKEDOWN_GUARDED (call tasks/holds/hold_skip.file_is_frozen or "
                "legal.processing_gate.refusal_for_file) or an exemption with a reason"
            )
        elif all(homes):
            problems.append(f"{key}: in both TAKEDOWN_GUARDED and TAKEDOWN_EXEMPT")
    for key in sorted((set(TAKEDOWN_GUARDED) | set(TAKEDOWN_EXEMPT)) - content_tasks):
        problems.append(f"{key}: stale entry, not a content task of the freeze gate")
    for key, chain in TAKEDOWN_GUARDED.items():
        if key in content_tasks:
            problems.extend(chain_problems(index, key, chain, TAKEDOWN_GUARD_CALLS))
    problems.extend(f"{k}: empty reason" for k, why in TAKEDOWN_EXEMPT.items() if not why.strip())
    return problems


def test_every_content_task_stands_down_on_a_file_under_takedown():
    problems = classification_problems(app_index(), set(TASK_FREEZE_GUARDED))
    assert not problems, "\n".join(problems)


def test_each_shared_backstop_still_reads_the_takedown():
    index = app_index()
    problems = [
        p
        for key, chain in BACKSTOPS.items()
        for p in chain_problems(index, key, chain, TAKEDOWN_READS)
    ]
    assert not problems, "\n".join(problems)


# --- self-test -------------------------------------------------------------------------------


_SYNTHETIC = {
    "tasks/x.py": (
        "@celery_app.task(name='x')\n"
        "def guarded(file_uuid):\n"
        "    if file_is_frozen(file_uuid=file_uuid):\n"
        "        return None\n"
        "    return work(file_uuid)\n"
        "@celery_app.task(name='y')\n"
        "def unguarded(file_uuid):\n"
        "    return work(file_uuid)\n"
        "def work(file_uuid):\n"
        "    return file_uuid\n"
    )
}


def test_selftest_a_content_task_with_no_takedown_guard_is_reported():
    index = build_index(_SYNTHETIC)

    assert chain_problems(index, "tasks/x.py::unguarded", (), TAKEDOWN_GUARD_CALLS)
    assert not chain_problems(index, "tasks/x.py::guarded", (), TAKEDOWN_GUARD_CALLS)


def test_selftest_an_unclassified_content_task_is_reported():
    problems = classification_problems(build_index(_SYNTHETIC), {"tasks/x.py::unguarded"})

    assert any("tasks/x.py::unguarded: a content task not classified" in p for p in problems)


def test_selftest_a_broken_chain_is_reported():
    index = build_index(_SYNTHETIC)

    assert chain_problems(
        index, "tasks/x.py::unguarded", ("tasks/x.py::guarded",), TAKEDOWN_GUARD_CALLS
    ) == ["tasks/x.py::unguarded: tasks/x.py::unguarded no longer calls guarded"]
