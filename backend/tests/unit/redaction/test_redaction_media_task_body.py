"""The masked-media task body: skipped, withheld, failed and rendered, each announced once."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services.files import download_events
from app.services.redaction import masked_render
from app.services.redaction.export_policy import ExportRedactionNotReadyError
from app.services.storage import presigned
from app.tasks.redaction import redaction_media_task as task_mod

_COPY = SimpleNamespace(
    object_key="cache/masked/abc.m4a",
    file_uuid="file-uuid-1",
    download_name="call-redacted.m4a",
    content_type="audio/mp4",
)


@pytest.fixture
def seen(monkeypatch):
    s = SimpleNamespace(events=[], released=[])
    monkeypatch.setattr(
        download_events, "publish_download_event", lambda *a, **k: s.events.append(k)
    )
    monkeypatch.setattr(
        task_mod,
        "release_download_prep_guard",
        lambda file_id, mode, fp: s.released.append((file_id, mode, fp)),
    )
    monkeypatch.setattr(
        presigned, "get_presigned_download_url", lambda key, **_k: f"https://x/{key}"
    )
    return s


def _run(download_mode: str | None = "audio_mask") -> dict:
    result: dict = task_mod.render_masked_media_task.run(
        5, 9, None, ["PERSON"], "fp1", "file-uuid-1", download_mode
    )
    return result


def _render_returns(monkeypatch, value=None, raises: Exception | None = None):
    def render(*_a, **_k):
        if raises:
            raise raises
        return value

    monkeypatch.setattr(masked_render, "render_masked_media", render)


def test_success_returns_the_cache_key_and_announces_the_url(seen, monkeypatch):
    _render_returns(monkeypatch, _COPY)

    assert _run() == {"status": "success", "cache_key": "cache/masked/abc.m4a"}
    assert [(e["status"], e["url"], e["filename"]) for e in seen.events] == [
        ("completed", "https://x/cache/masked/abc.m4a", "call-redacted.m4a")
    ]
    assert seen.released == [(5, "audio_mask", "fp1")]


def test_a_missing_file_is_skipped_and_announced_as_an_error(seen, monkeypatch):
    _render_returns(monkeypatch, None)

    assert _run() == {"status": "skipped"}
    assert [(e["status"], e["message"]) for e in seen.events] == [("error", "File not found")]
    assert seen.released == [(5, "audio_mask", "fp1")]


def test_an_engine_error_is_reported_without_leaking_its_text(seen, monkeypatch):
    _render_returns(monkeypatch, raises=RuntimeError("engine said /secret/path"))

    result = _run()

    assert result == {"status": "error", "message": "Failed to render the redacted media."}
    assert [e["message"] for e in seen.events] == ["Failed to prepare download."]
    assert seen.released == [(5, "audio_mask", "fp1")]


def test_a_withheld_render_returns_the_policy_message(seen, monkeypatch):
    _render_returns(monkeypatch, raises=ExportRedactionNotReadyError("detection still running"))

    assert _run() == {"status": "error", "message": "detection still running"}
    assert [e["message"] for e in seen.events] == ["detection still running"]


def test_without_a_download_mode_nothing_is_announced_but_the_guard_is_released(seen, monkeypatch):
    _render_returns(monkeypatch, _COPY)

    assert _run(download_mode=None)["status"] == "success"
    assert seen.events == []
    assert seen.released == [(5, "audio_mask", "fp1")]
