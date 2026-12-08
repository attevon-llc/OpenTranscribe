"""Every way a transcript upload is refused names one closed ``reason_code`` and a fixed sentence."""

import json

import pytest

from app.core.exceptions import UnprocessableInputError
from app.services.transcript_import.reasons import SENTENCES
from app.services.transcript_import.reasons import ImportReason
from app.services.transcript_import.service import ImportRequest
from app.services.transcript_import.submit import submit_import

SECRET = "S3CRET-TOKEN-123"
BAD_JSON_SHAPE = json.dumps({"segments": [{"text": SECRET}]}).encode()
BAD_SEGMENT_TIME = json.dumps(
    {
        "schema_version": 2,
        "segments": [{"start_time": 0, "end_time": 10**9, "text": SECRET}],
    }
).encode()


def _never_enqueue(*_args):
    raise AssertionError("a rejected file must not be queued")


def _refuse(data: bytes, **request) -> UnprocessableInputError:
    request.setdefault("format", "srt")
    with pytest.raises(UnprocessableInputError) as refused:
        submit_import(
            data=data,
            request=ImportRequest(filename="x", **request),
            user_id=1,
            organization_id=None,
            enqueue=_never_enqueue,
        )
    return refused.value


@pytest.mark.parametrize(
    ("data", "request_fields", "reason"),
    [
        (b"\xff\xfe\x00 not json", {"format": "ot_json"}, ImportReason.NOT_UTF8),
        (b"\xff\xfe not text", {"format": "srt"}, ImportReason.BAD_ENCODING),
        (b"this is not a caption file", {"format": "vtt"}, ImportReason.INVALID_CAPTION_FILE),
        (BAD_JSON_SHAPE, {"format": "ot_json"}, ImportReason.NOT_AN_EXPORT),
        (BAD_SEGMENT_TIME, {"format": "ot_json"}, ImportReason.NOT_AN_EXPORT),
        (b"WEBVTT\n", {"format": "vtt"}, ImportReason.NO_TEXT),
        (
            b"1\n00:00:01,000 --> 00:00:02,000\nhi\n",
            {"format": "docx"},
            ImportReason.UNKNOWN_FORMAT,
        ),
        (
            b"1\n00:00:01,000 --> 00:00:02,000\nhi\n",
            {"format": "srt", "language": "zz"},
            ImportReason.UNSUPPORTED_LANGUAGE,
        ),
    ],
)
def test_each_refusal_carries_its_reason_code_and_a_fixed_sentence(data, request_fields, reason):
    refused = _refuse(data, **request_fields)
    assert refused.detail == {"reason_code": reason.value, "message": SENTENCES[reason]}
    assert SECRET not in str(refused)


def test_every_reason_has_a_sentence():
    assert set(SENTENCES) == set(ImportReason)
