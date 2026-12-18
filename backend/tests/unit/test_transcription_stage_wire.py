"""The ``stage`` key on ``transcription_status`` progress frames.

The notification card used to guess a transcription's sub-stage from hard-coded percent
bands. The backend now sends the stage itself, from ONE vocabulary
(``app.core.enums.TranscriptionStage``). Pinned here:

  1. Every ``send_progress_notification`` call site in ``app/`` names its stage, and it
     is the one in the table below. A new call site without a row fails, so a stage can
     never again be left for the client to infer.
  2. The stage reaches the wire payload, and is omitted when there is none.
  3. The backend's stage values equal the frontend's step keys, in order.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from app.core.enums import FileStatus
from app.core.enums import TranscriptionStage
from app.services.notifications import transcription_notifications as notif

_BACKEND = Path(__file__).resolve().parents[2]
_APP = _BACKEND / "app"
_FRONTEND_JOB = _BACKEND.parent / "frontend/src/lib/notifications/processingJob.ts"

_FORWARDED = "<forwarded>"

# (file, enclosing function, message literal or _FORWARDED) -> stage expression.
# Rationale for the non-obvious rows lives on TranscriptionStage's docstring.
_EXPECTED_CALL_SITES: dict[tuple[str, str, str], str] = {
    # preprocess (CPU): download, ffmpeg, temp upload
    ("tasks/transcription/preprocess.py", "_run_preprocess", "Preparing media file"): "PREPARE",
    (
        "tasks/transcription/preprocess.py",
        "_run_preprocess",
        "Staging audio for transcription",
    ): "PREPARE",
    (
        "tasks/transcription/preprocess.py",
        "_run_preprocess",
        "Audio ready for transcription",
    ): "PREPARE",
    (
        "tasks/transcription/preprocess.py",
        "_preprocess_media",
        "Extracting audio from video",
    ): "PREPARE",
    ("tasks/transcription/preprocess.py", "_preprocess_media", "Processing audio file"): (
        "PREPARE"
    ),
    # cloud transcription (the engine chain below reports its own frames)
    (
        "tasks/transcription/core.py",
        "_transcribe_with_cloud_provider",
        "Starting AI transcription",
    ): ("TRANSCRIBE"),
    (
        "tasks/transcription/cloud_asr.py",
        "_run_cloud_asr_pipeline",
        "Running cloud ASR transcription",
    ): "TRANSCRIBE",
    # Cloud providers report (progress, message) only; all of it is transcription.
    ("tasks/transcription/cloud_asr.py", "cloud_progress_callback", _FORWARDED): "TRANSCRIBE",
    # the engine chain: ProgressThrottle files each engine frame under its own stage
    ("tasks/transcription/engine_task.py", "notify", _FORWARDED): "stage",
    # finalize: segments + DB save
    (
        "tasks/transcription/finalize.py",
        "_process_and_save_critical",
        "Processing speaker segments",
    ): "FINALIZE",
    (
        "tasks/transcription/finalize.py",
        "_process_and_save_critical",
        "Saving transcript to database",
    ): "FINALIZE",
    # postprocess: the speakers tail
    (
        "tasks/transcription/postprocess.py",
        "_finalize",
        "Processing speaker identification",
    ): "SPEAKERS",
    (
        "tasks/transcription/postprocess.py",
        "_finalize",
        "Transcription complete, detecting speakers...",
    ): "SPEAKERS",
    ("tasks/transcription/postprocess.py", "_finalize", "Finalizing transcription"): "SPEAKERS",
    (
        "tasks/transcription/postprocess.py",
        "_dispatch_post_stage",
        "Queuing speaker detection",
    ): "SPEAKERS",
    (
        "tasks/transcription/postprocess.py",
        "_dispatch_embedding_stage",
        "Dispatching speaker embedding extraction",
    ): "SPEAKERS",
    # post stage / manual re-detect: diarize -> finalize -> speakers
    (
        "tasks/diarization/rediarize_task.py",
        "rediarize_task",
        "Starting speaker detection",
    ): "DIARIZE",
    ("tasks/diarization/rediarize_task.py", "rediarize_task", "Preparing audio"): "DIARIZE",
    (
        "tasks/diarization/rediarize_task.py",
        "rediarize_task",
        "Running speaker detection",
    ): "DIARIZE",
    ("tasks/diarization/rediarize_task.py", "rediarize_task", "Assigning speakers"): "FINALIZE",
    (
        "tasks/diarization/rediarize_task.py",
        "rediarize_task",
        "Saving updated transcript",
    ): "FINALIZE",
    (
        "tasks/diarization/rediarize_task.py",
        "rediarize_task",
        "Processing speaker voiceprints",
    ): "SPEAKERS",
    # a requeued run starts over from preprocess
    (
        "services/transcription/transcription_retry.py",
        "_retry_file",
        "Retrying after a temporary problem",
    ): "PREPARE",
}


def _enclosing_functions(tree: ast.AST) -> dict[ast.AST, str]:
    owner: dict[ast.AST, str] = {}

    def visit(node: ast.AST, current: str) -> None:
        for child in ast.iter_child_nodes(node):
            name = (
                child.name if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) else current
            )
            owner[child] = name
            visit(child, name)

    visit(tree, "<module>")
    return owner


def _stage_expr(call: ast.Call) -> str | None:
    for kw in call.keywords:
        if kw.arg == "stage":
            value = kw.value
            if (
                isinstance(value, ast.Attribute)
                and isinstance(value.value, ast.Name)
                and value.value.id == "TranscriptionStage"
            ):
                return value.attr
            return ast.unparse(value)
    return None


def _calls_named(name: str):
    for path in sorted(_APP.rglob("*.py")):
        source = path.read_text()
        if f"{name}(" not in source:
            continue
        tree = ast.parse(source, filename=str(path))
        owner = _enclosing_functions(tree)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == name
            ):
                yield path, owner.get(node, "<module>"), node


# Keys that legitimately occur more than once (one per branch); every other key occurs once.
_REPEATED_CALL_SITES = {
    ("tasks/transcription/postprocess.py", "_finalize", "Processing speaker identification"): 2,
}


def test_every_progress_call_site_names_its_expected_stage():
    found: dict[tuple[str, str, str], list[str | None]] = {}
    for path, func, call in _calls_named("send_progress_notification"):
        message = call.args[3] if len(call.args) > 3 else None
        literal = (
            message.value
            if isinstance(message, ast.Constant) and isinstance(message.value, str)
            else _FORWARDED
        )
        key = (path.relative_to(_APP).as_posix(), func, literal)
        found.setdefault(key, []).append(_stage_expr(call))

    missing = sorted(set(_EXPECTED_CALL_SITES) - set(found))
    unexpected = sorted(set(found) - set(_EXPECTED_CALL_SITES))
    assert not missing, f"expected call sites not found (renamed?): {missing}"
    assert not unexpected, (
        f"new send_progress_notification call sites need a stage and a row here: {unexpected}"
    )
    counts = {k: len(v) for k, v in found.items() if len(v) != _REPEATED_CALL_SITES.get(k, 1)}
    assert not counts, f"call-site multiplicity changed; add a row or update the count: {counts}"
    wrong = {k: v for k, v in found.items() if any(s != _EXPECTED_CALL_SITES[k] for s in v)}
    assert not wrong, f"call sites with the wrong stage (found): {wrong}"


def test_oom_retry_frame_carries_prepare():
    calls = [
        (func, call)
        for path, func, call in _calls_named("send_notification_via_redis")
        if path.name == "task_recovery_retry.py"
    ]
    assert len(calls) == 1
    assert _stage_expr(calls[0][1]) == "PREPARE"


# ------------------------------------------------------------------- wire payload


@pytest.fixture
def captured(monkeypatch):
    sent: list[dict] = []
    monkeypatch.setattr(
        "app.services.files.file_availability.is_notification_suppressed", lambda *a, **k: False
    )
    monkeypatch.setattr(
        notif,
        "get_file_metadata",
        lambda fid: {
            "file_uuid": "u-1",
            "filename": "a.wav",
            "content_type": "audio/wav",
            "file_size": 1,
        },
    )
    monkeypatch.setattr(notif, "_invalidate_user_files", lambda uid: None)

    def _send(user_id, event_type, data, **kwargs):
        sent.append({"event_type": event_type, "data": data})
        return True

    monkeypatch.setattr(notif, "send_ws_event_for_file", _send)
    return sent


def test_progress_frame_carries_the_stage_value(captured):
    notif.send_progress_notification(7, 3, 0.52, "Analyzing", stage=TranscriptionStage.DIARIZE)

    assert len(captured) == 1
    assert captured[0]["event_type"] == "transcription_status"
    data = captured[0]["data"]
    assert data["stage"] == "diarize"
    assert type(data["stage"]) is str
    assert data["progress"] == 52
    assert data["status"] == FileStatus.PROCESSING.value


def test_frame_without_a_stage_omits_the_key(captured):
    notif.send_notification_via_redis(7, 3, FileStatus.COMPLETED, "done", progress=100)
    notif.send_progress_notification(7, 3, 0.10, "legacy caller")

    assert [("stage" in c["data"]) for c in captured] == [False, False]


def test_retry_wrapper_forwards_the_stage(captured):
    notif.send_notification_with_retry(
        7, 3, FileStatus.PROCESSING, "x", progress=5, stage=TranscriptionStage.PREPARE
    )
    assert captured[0]["data"]["stage"] == "prepare"


# ---------------------------------------------------------------- frontend parity


def test_stage_values_equal_the_frontend_step_keys_in_order():
    source = _FRONTEND_JOB.read_text()
    match = re.search(r"(?:export )?const TRANSCRIPTION_STAGES = \[([^\]]*)\] as const", source)
    assert match, f"TRANSCRIPTION_STAGES not found in {_FRONTEND_JOB}"
    frontend_keys = re.findall(r"'([a-z_]+)'", match.group(1))
    assert frontend_keys == [s.value for s in TranscriptionStage]
