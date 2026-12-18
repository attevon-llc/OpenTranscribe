"""The playback registration body the backend sends is the one the engine's route accepts.

``engine/crates/ot-engine-server/tests/playback_routes.rs`` PUTs this same fixture to the real
route; here the backend's own ``SessionSpec.body()`` must equal it. A normal upload has no chosen
audio track (``media_file.audio_stream_index`` NULL), so the body carries ``null``; the engine once
declared that field a bare ``u32`` and answered 422 to every session.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.engine_client.playback import SessionSpec

_FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "playback"
    / "session_open_default_track.json"
)


def test_default_track_body_is_the_shared_fixture() -> None:
    fixture = json.loads(_FIXTURE.read_text())
    spec = SessionSpec(
        file_uuid=fixture["file_uuid"],
        source_url=fixture["source_url"],
        route=fixture["route"],
        audio_stream_index=None,
        max_height=fixture["max_height"],
        video_encoder=fixture["video_encoder"],
    )
    assert spec.body() == fixture
    assert fixture["audio_stream_index"] is None
