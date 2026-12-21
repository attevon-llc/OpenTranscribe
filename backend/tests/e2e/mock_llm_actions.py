"""Reads of the mock LLM and of the task list for the gallery's LLM-action tests.

``models_seen`` asks the mock container which models it was called for. ``speaker_id_diagnosis``
explains a speaker-ID timeout (D-068 c: one run stored nothing and left no record of whether the
task was queued, ran, failed or never asked the mock).
"""

from __future__ import annotations

import requests

from tests.fixtures.mock_llm import HOST_PORT as MOCK_LLM_HOST_PORT


def models_seen() -> list[str]:
    """Models the mock container has been asked for, oldest first."""
    resp = requests.get(f"http://127.0.0.1:{MOCK_LLM_HOST_PORT}/_mock/requests", timeout=10)
    resp.raise_for_status()
    return [str(call["model"]) for call in resp.json()["requests"]]


def speaker_id_diagnosis(backend_url: str, token: str, file_uuid: str, model: str) -> str:
    """What the speaker-ID task did for ``file_uuid``, for a timeout's failure message.

    Separates "never ran" (no task row), "ran and failed" (status plus ``error_message``),
    "still queued or running" and "ran but never asked the mock for ``model``". Each read
    reports its own failure in the text rather than raising, so it never replaces the timeout
    it explains.
    """
    lines = []
    try:
        resp = requests.get(
            f"{backend_url}/api/tasks",
            headers={"Authorization": f"Bearer {token}"},
            params={"task_type": "speaker_identification", "limit": "100"},
            timeout=30,
        )
        rows = [
            {k: t.get(k) for k in ("id", "status", "error_message", "created_at", "completed_at")}
            for t in (resp.json().get("items", []) if resp.ok else [])
            if (t.get("media_file") or {}).get("uuid") == file_uuid
        ]
        lines.append(f"speaker_identification tasks: HTTP {resp.status_code} {rows}")
    except (requests.RequestException, ValueError) as exc:
        lines.append(f"speaker_identification tasks: unreadable ({exc})")
    try:
        lines.append(f"mock asked for {model}: {models_seen().count(model)} time(s)")
    except (requests.RequestException, ValueError) as exc:
        lines.append(f"mock request log: unreadable ({exc})")
    return "\n".join(lines)
