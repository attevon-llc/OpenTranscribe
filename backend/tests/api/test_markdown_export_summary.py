"""``GET /api/files/{uuid}/export`` carries the AI summary (plan v0.10.0 section 11).

The policy gate for the summary is covered with every other format in
``test_transcript_export_redaction_gate.py`` (``md+summary``, ``json+summary``). This file pins
the endpoint behaviour around it: the summary is in the document by default, ``include_summary=
false`` leaves it out, the owner's reveal reaches the summary too, and a masking outage withholds
the export (503) instead of serving it summary-less.
"""

from __future__ import annotations

import json

import pytest
import yaml
from fastapi import status
from fixtures.redaction_export_world import PROFANITY
from fixtures.redaction_export_world import SENSITIVE_SUMMARY
from fixtures.redaction_export_world import enable_user_redaction
from fixtures.redaction_export_world import make_redactable_file
from fixtures.redaction_export_world import set_export_locked

from app.services.redaction.summary_redaction import SummaryMaskingUnavailableError


def _get(client, headers, media_file, **params):
    return client.get(f"/api/files/{media_file.uuid}/export", headers=headers, params=params)


def _front_matter(text: str) -> dict:
    loaded = yaml.safe_load(text.split("\n---\n", 1)[0][4:])
    assert isinstance(loaded, dict)
    return loaded


def test_md_includes_the_summary_and_names_the_template_by_default(
    client, user_token_headers, normal_user, db_session
):
    media_file = make_redactable_file(db_session, normal_user, summary_data=SENSITIVE_SUMMARY)

    response = _get(client, user_token_headers, media_file, format="md")

    assert response.status_code == status.HTTP_200_OK, response.text
    assert response.text.index("## Summary") < response.text.index("## Transcript")
    assert _front_matter(response.text)["summary_template"] == "Standup"
    assert PROFANITY in response.text  # no redaction configured


def test_md_include_summary_false_is_the_transcript_only_document(
    client, user_token_headers, normal_user, db_session
):
    media_file = make_redactable_file(db_session, normal_user, summary_data=SENSITIVE_SUMMARY)

    response = _get(client, user_token_headers, media_file, format="md", include_summary="false")

    assert response.status_code == status.HTTP_200_OK
    assert "## Summary" not in response.text
    assert "summary_template" not in _front_matter(response.text)


def test_a_file_without_a_summary_exports_without_a_summary_section(
    client, user_token_headers, normal_user, db_session
):
    media_file = make_redactable_file(db_session, normal_user)

    response = _get(client, user_token_headers, media_file, format="md")

    assert response.status_code == status.HTTP_200_OK
    assert "## Summary" not in response.text


def test_the_summary_is_masked_with_the_transcript_and_revealed_with_it(
    client, super_admin_token_headers, user_token_headers, normal_user, db_session
):
    enable_user_redaction(client, user_token_headers)
    set_export_locked(client, super_admin_token_headers, False)
    media_file = make_redactable_file(db_session, normal_user, summary_data=SENSITIVE_SUMMARY)

    masked = _get(client, user_token_headers, media_file, format="md")
    revealed = _get(client, user_token_headers, media_file, format="md", redact="false")

    assert PROFANITY not in masked.text
    assert "## Summary" in masked.text
    assert masked.text.count(PROFANITY) == 0
    # The owner's reveal returns the transcript AND the summary original, never one of them.
    assert revealed.text.count(PROFANITY) == 3


def test_a_masking_outage_withholds_the_export_instead_of_dropping_the_summary(
    client, user_token_headers, normal_user, db_session, monkeypatch
):
    enable_user_redaction(client, user_token_headers)
    media_file = make_redactable_file(db_session, normal_user, summary_data=SENSITIVE_SUMMARY)

    def down(summary, cfg):
        raise SummaryMaskingUnavailableError("detector down")

    monkeypatch.setattr("app.services.transcripts.transcript_export_summary.mask_summary", down)

    for fmt in ("md", "json"):
        response = _get(client, user_token_headers, media_file, format=fmt)
        assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE, fmt
        assert PROFANITY not in response.text

    # The same outage does not touch a request that asks for no summary.
    ok = _get(client, user_token_headers, media_file, format="md", include_summary="false")
    assert ok.status_code == status.HTTP_200_OK


@pytest.mark.parametrize("fmt", ["txt", "csv", "srt", "vtt"])
def test_other_formats_ignore_the_summary_and_the_outage(
    client, user_token_headers, normal_user, db_session, monkeypatch, fmt
):
    enable_user_redaction(client, user_token_headers)
    media_file = make_redactable_file(db_session, normal_user, summary_data=SENSITIVE_SUMMARY)

    def down(summary, cfg):
        raise SummaryMaskingUnavailableError("detector down")

    monkeypatch.setattr("app.services.transcripts.transcript_export_summary.mask_summary", down)

    assert _get(client, user_token_headers, media_file, format=fmt).status_code == 200


def test_json_v2_is_served_with_its_schema_and_the_summary_template(
    client, user_token_headers, normal_user, db_session
):
    media_file = make_redactable_file(db_session, normal_user, summary_data=SENSITIVE_SUMMARY)

    response = _get(client, user_token_headers, media_file, format="json")

    assert response.status_code == status.HTTP_200_OK
    document = json.loads(response.text)
    assert (document["schema"], document["schema_version"]) == ("opentranscribe.transcript", 2)
    assert document["summary"]["template"]["name"] == "Standup"
    assert document["file"]["uuid"] == str(media_file.uuid)
    assert [s["speaker"] for s in document["segments"]] == ["Alice", "Alice"]
    assert document["speakers"][0]["display_name"] == "Alice"
    assert "metadata" not in document["summary"]["data"]


def test_json_include_summary_false_has_no_summary_key(
    client, user_token_headers, normal_user, db_session
):
    media_file = make_redactable_file(db_session, normal_user, summary_data=SENSITIVE_SUMMARY)

    response = _get(client, user_token_headers, media_file, format="json", include_summary="false")

    assert "summary" not in json.loads(response.text)
