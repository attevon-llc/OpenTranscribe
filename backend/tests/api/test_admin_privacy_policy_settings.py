"""``/api/admin/privacy-policy``: every privacy setting, the presets, super_admin only (#1132).

The three original switches are covered by ``test_privacy_endpoints.py``; this file covers what
#1132 added: the ``settings``/``linked``/``preset``/``bounds`` blocks, partial ``settings`` updates
and their errors, the platform bounds seam over HTTP, and preview-then-apply of a preset with its
audit trail.
"""

from __future__ import annotations

import pytest
from fastapi import status

import app.core.constants.privacy as privacy_constants
from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.core import privacy_defaults as d
from app.services.privacy.policy import clear_write_backstop_cache
from app.services.privacy.settings_bounds import PrivacySettingsBounds
from app.services.privacy.settings_bounds import SettingBound
from app.services.privacy.settings_bounds import reset_privacy_settings_bounds_resolver
from app.services.privacy.settings_bounds import set_privacy_settings_bounds_resolver

pytestmark = pytest.mark.xdist_group("privacy_system_settings")

POLICY = "/api/admin/privacy-policy"
PRESETS = f"{POLICY}/presets"


@pytest.fixture(autouse=True)
def _clean():
    reset_privacy_settings_bounds_resolver()
    clear_write_backstop_cache()
    yield
    reset_privacy_settings_bounds_resolver()
    clear_write_backstop_cache()


@pytest.fixture
def events(monkeypatch) -> list[dict]:
    written: list[dict] = []
    monkeypatch.setattr(audit_logger, "log", lambda **kw: written.append(kw))
    return written


def test_the_policy_carries_every_setting_the_linked_block_and_no_bounds(
    client, super_admin_token_headers
):
    response = client.get(POLICY, headers=super_admin_token_headers)
    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert len(body["settings"]) == 16
    assert body["settings"]["export_self_service_enabled"] in (True, False)
    assert body["linked"]["access_log_enabled"]["section_id"] == "audit-logs"
    assert body["linked"]["audit_log_retention_days"]["section_id"] is None
    assert body["linked"]["legal_acceptance_retention_days"]["value"] >= 365
    assert body["bounds"] == []


def test_a_partial_settings_update_writes_only_that_key_and_audits_it(
    client, super_admin_token_headers, events
):
    before = client.get(POLICY, headers=super_admin_token_headers).json()["settings"]
    wanted = 45 if before["dsr_response_days"] != 45 else 46
    response = client.put(
        POLICY, headers=super_admin_token_headers, json={"settings": {"dsr_response_days": wanted}}
    )
    assert response.status_code == status.HTTP_200_OK
    after = response.json()["settings"]
    assert after["dsr_response_days"] == wanted
    assert {k: v for k, v in after.items() if k != "dsr_response_days"} == {
        k: v for k, v in before.items() if k != "dsr_response_days"
    }
    changes = [e for e in events if e["event_type"] == AuditEventType.ADMIN_SETTINGS_CHANGE]
    assert [e["details"] for e in changes] == [
        {
            "setting": d.PRIVACY_DSR_RESPONSE_DAYS_KEY,
            "from": before["dsr_response_days"],
            "to": wanted,
        }
    ]


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"settings": {"dsr_response_days": 3}}, "out_of_range"),
        ({"settings": {"consent_record_retention_days": 100}}, "out_of_range"),
        (
            {"gender_inference_enabled": True, "settings": {"gender_inference_enabled": False}},
            "conflicting_values",
        ),
    ],
)
def test_an_invalid_setting_is_a_422_with_its_code(
    client, super_admin_token_headers, payload, code
):
    response = client.put(POLICY, headers=super_admin_token_headers, json=payload)
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert response.json()["detail"]["code"] == code


@pytest.mark.parametrize(
    "payload",
    [
        {"settings": {}},
        {"settings": {"profile_consent_required": "yes"}},
        {"settings": {"voiceprint_lawful_basis": "vibes"}},
        {"settings": {"no_such_setting": 1}},
    ],
)
def test_a_malformed_body_is_a_422(client, super_admin_token_headers, payload):
    response = client.put(POLICY, headers=super_admin_token_headers, json=payload)
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_a_value_the_platform_bounds_is_a_409_and_the_bound_is_reported(
    client, super_admin_token_headers
):
    set_privacy_settings_bounds_resolver(
        lambda db, org: PrivacySettingsBounds(
            by_key={d.PRIVACY_EXPORT_RETENTION_HOURS_KEY: SettingBound(maximum=72, reason="tier")}
        )
    )
    response = client.put(
        POLICY,
        headers=super_admin_token_headers,
        json={"settings": {"export_retention_hours": 500}},
    )
    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["detail"] == {
        "code": "bound_by_platform",
        "key": d.PRIVACY_EXPORT_RETENTION_HOURS_KEY,
        "reason": "tier",
    }
    body = client.get(POLICY, headers=super_admin_token_headers).json()
    assert body["bounds"] == [
        {
            "key": d.PRIVACY_EXPORT_RETENTION_HOURS_KEY,
            "minimum": None,
            "maximum": 72,
            "forced": None,
            "reason": "tier",
        }
    ]
    assert body["settings"]["export_retention_hours"] <= 72


def test_eu_strict_is_previewed_then_applied_exactly_and_audited(
    client, super_admin_token_headers, events
):
    listed = client.get(PRESETS, headers=super_admin_token_headers)
    assert listed.status_code == status.HTTP_200_OK
    by_name = {p["name"]: p for p in listed.json()}
    assert set(by_name) == {"self_hosted_default", "us_biometric", "eu_strict"}
    eu = by_name["eu_strict"]
    response = client.post(
        f"{PRESETS}/eu_strict/apply",
        headers=super_admin_token_headers,
        json={"confirm": True, "expected_diff_sha256": eu["diff_sha256"]},
    )
    assert response.status_code == status.HTTP_200_OK
    result = response.json()
    assert {c["key"] for c in result["changes"]} == {row["key"] for row in eu["diff"]}
    policy = result["policy"]
    assert policy["gender_inference_enabled"] is False
    assert policy["settings"]["profile_consent_required"] is True
    assert policy["settings"]["upload_notice_key"] == "eu-art9-explicit-consent"
    assert policy["linked"]["access_log_enabled"]["value"] is True
    assert policy["preset"]["name"] == "eu_strict"
    assert policy["preset"]["changed_since_applied"] is False

    applied = [e for e in events if e["event_type"] == AuditEventType.PRIVACY_PRESET_APPLY]
    assert len(applied) == 1
    assert applied[0]["details"]["preset"] == "eu_strict"
    assert set(applied[0]["details"]["keys"]) == {row["key"] for row in eu["diff"]}
    per_key = [e for e in events if e["event_type"] == AuditEventType.ADMIN_SETTINGS_CHANGE]
    assert len(per_key) == len(eu["diff"])

    client.put(
        POLICY,
        headers=super_admin_token_headers,
        json={"settings": {"dsr_response_days": 31}},
    )
    moved = client.get(POLICY, headers=super_admin_token_headers).json()["preset"]
    assert moved["changed_since_applied"] is True


def test_a_stale_or_unknown_preset_is_refused(client, super_admin_token_headers):
    stale = client.post(
        f"{PRESETS}/us_biometric/apply",
        headers=super_admin_token_headers,
        json={"confirm": True, "expected_diff_sha256": "0" * 64},
    )
    assert stale.status_code == status.HTTP_409_CONFLICT
    assert stale.json()["detail"] == {"code": "preset_diff_changed"}
    unknown = client.post(
        f"{PRESETS}/lenient/apply",
        headers=super_admin_token_headers,
        json={"confirm": True, "expected_diff_sha256": "0" * 64},
    )
    assert unknown.status_code == status.HTTP_404_NOT_FOUND
    unconfirmed = client.post(
        f"{PRESETS}/us_biometric/apply",
        headers=super_admin_token_headers,
        json={"confirm": False, "expected_diff_sha256": "0" * 64},
    )
    assert unconfirmed.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_only_a_super_admin_reaches_the_settings_and_presets(
    client, user_token_headers, admin_token_headers
):
    body = {"confirm": True, "expected_diff_sha256": "0" * 64}
    for headers in (user_token_headers, admin_token_headers):
        assert client.get(POLICY, headers=headers).status_code == status.HTTP_403_FORBIDDEN
        assert client.get(PRESETS, headers=headers).status_code == status.HTTP_403_FORBIDDEN
        assert (
            client.post(f"{PRESETS}/eu_strict/apply", headers=headers, json=body).status_code
            == status.HTTP_403_FORBIDDEN
        )
    assert client.get(PRESETS).status_code == status.HTTP_403_FORBIDDEN  # anonymous


def test_the_original_three_switches_keep_their_keys(client, super_admin_token_headers):
    body = client.get(POLICY, headers=super_admin_token_headers).json()
    assert body["voiceprint_matching_enabled"] == body["settings"]["voiceprint_matching_enabled"]
    assert (
        privacy_constants.PRIVACY_GENDER_INFERENCE_KEY.removeprefix("privacy.") in body["settings"]
    )
