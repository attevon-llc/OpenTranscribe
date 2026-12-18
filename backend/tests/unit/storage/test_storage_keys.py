"""Characterisation of the object keys, tag sets and action names the storage service builds.

These strings are persisted (object keys in the bucket, tags on objects) or matched by an
operator's IAM policy (action names), so a change to any of them strands data or breaks a
deployment. The literals below are written out on purpose: a test that compared the builder
with itself could not fail.
"""

from __future__ import annotations

import pytest

from app.services.storage import minio_service


def test_temp_audio_key_is_under_the_preprocess_prefix() -> None:
    assert minio_service.TEMP_PREPROCESS_PREFIX == "temp/preprocess"
    key = minio_service._temp_audio_object_name("0190-file-uuid")
    assert key == "temp/preprocess/0190-file-uuid/audio.wav"
    # Erasure deletes and counts by this prefix (erasure_receipt/destroy_extras.py).
    assert key.startswith(f"{minio_service.TEMP_PREPROCESS_PREFIX}/0190-file-uuid/")


def test_storage_action_names_match_the_iam_actions() -> None:
    assert minio_service.TAG_READ_ACTION == "s3:GetObjectTagging"
    assert minio_service.TAG_WRITE_ACTION == "s3:PutObjectTagging"
    assert minio_service.DELETE_ACTION == "s3:DeleteObject"
    assert minio_service.LIST_ACTION == "s3:ListBucket"


@pytest.mark.parametrize(
    ("quarantined", "expected"),
    [
        (True, {"owner": "x", "ot-quarantine": "true"}),
        (False, {"owner": "x"}),
    ],
)
def test_quarantine_tag_set_changes_only_the_quarantine_key(
    quarantined: bool, expected: dict[str, str]
) -> None:
    tags = minio_service._tags_with_quarantine(
        {"owner": "x", "ot-quarantine": "stale"}, quarantined
    )
    assert dict(tags) == expected
    assert minio_service._carries_quarantine_tag(tags) is quarantined
