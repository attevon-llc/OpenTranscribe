"""A stored recording reaches the engine as a presigned URL, never as ``pb.S3Object``.

The engine server has no object-store client (``ot-engine-server/src/ingest/audio.rs`` builds its
ingest with ``object_store: None``), so a request that names a bucket and key is answered
``unavailable: source unavailable``. It surfaced as the selective re-diarize of a stored
file: the file went to ``error`` four milliseconds after the engine job was submitted. Every
request that names a stored object goes through ``engine_client.media.object_source``.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fixtures.engine_object_source import PresignCalls

from app.core.config import settings
from app.engine_client import align
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.media import OBJECT_SOURCE_TTL_S
from app.engine_client.media import object_source

pytestmark = pytest.mark.unit


def test_the_object_is_named_by_a_presigned_url_of_the_media_bucket(
    object_presign: PresignCalls,
) -> None:
    source = object_source("user_1/file_2/a.wav")

    assert source.WhichOneof("location") == "presigned_url"
    assert source.presigned_url == PresignCalls.url(
        settings.MEDIA_BUCKET_NAME, "user_1/file_2/a.wav"
    )
    assert object_presign.calls == [
        (settings.MEDIA_BUCKET_NAME, "user_1/file_2/a.wav", OBJECT_SOURCE_TTL_S)
    ]


def test_another_bucket_is_signed_for_that_bucket(object_presign: PresignCalls) -> None:
    source = object_source("derived/x.wav", bucket="derived")

    assert source.presigned_url == PresignCalls.url("derived", "derived/x.wav")
    assert object_presign.calls[0][0] == "derived"


def test_forced_alignment_of_a_span_sends_the_same_kind_of_source(monkeypatch) -> None:
    sent: list[pb.AlignRequest] = []

    class _Client:
        def align(self, request: pb.AlignRequest, *, timeout_s: float):
            sent.append(request)
            return SimpleNamespace(words=[], provenance=SimpleNamespace(word_timing="aligned"))

    monkeypatch.setattr(align, "get_client", lambda: _Client())

    align.align_span(
        key="user_1/file_2/a.wav",
        audio_stream_index=None,
        start_s=0.0,
        end_s=1.0,
        text="hello",
        language="en",
        deadline_s=5.0,
    )

    (request,) = sent
    assert request.source.presigned_url == PresignCalls.url(
        settings.MEDIA_BUCKET_NAME, "user_1/file_2/a.wav"
    )
    assert not request.source.HasField("s3")
