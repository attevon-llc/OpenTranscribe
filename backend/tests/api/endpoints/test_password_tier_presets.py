"""``GET /api/admin/auth-config/password-policy/tiers``: the rules of every password tier.

The admin password-policy panel previews a tier from this answer before it is saved, so the
tier rules live once, in ``app.auth.password_policy``. The stored settings are the coded
defaults here (hardened values: 12 characters, full composition, 24 remembered, 60 days).
"""

from __future__ import annotations

from fastapi import status

TIERS = "/api/admin/auth-config/password-policy/tiers"


def test_every_tier_is_described(client, super_admin_token_headers):
    response = client.get(TIERS, headers=super_admin_token_headers)
    assert response.status_code == status.HTTP_200_OK
    presets = response.json()["tier_presets"]
    assert set(presets) == {"basic", "standard", "hardened", "custom"}


def test_the_presets_fix_their_rules(client, super_admin_token_headers):
    """``basic`` is 8 for everyone; ``standard`` is 15, or 8 with MFA; neither rotates,
    remembers or asks for composition, and both screen against the blocklist by default."""
    presets = client.get(TIERS, headers=super_admin_token_headers).json()["tier_presets"]
    basic, standard = presets["basic"], presets["standard"]
    assert (basic["min_length"], basic["min_length_with_mfa"]) == (8, 8)
    assert (standard["min_length"], standard["min_length_with_mfa"]) == (15, 8)
    for rules in (basic, standard):
        assert rules["is_preset"] is True
        assert rules["max_length"] == 128
        assert not any(
            rules[f"require_{c}"] for c in ("uppercase", "lowercase", "digit", "special")
        )
        assert (rules["history_count"], rules["max_age_days"], rules["min_age_hours"]) == (0, 0, 0)
        assert rules["blocklist_default"] is True


def test_hardened_and_custom_use_the_stored_values(client, super_admin_token_headers):
    presets = client.get(TIERS, headers=super_admin_token_headers).json()["tier_presets"]
    for tier in ("hardened", "custom"):
        rules = presets[tier]
        assert rules["is_preset"] is False
        assert rules["min_length"] == rules["min_length_with_mfa"] == 12
        assert rules["require_special"] is True
        assert rules["blocklist_default"] is False


def test_a_plain_admin_is_refused(client, admin_token_headers):
    """The answer carries the stored policy values; like the rest of auth-config it is
    super_admin only."""
    assert client.get(TIERS, headers=admin_token_headers).status_code == status.HTTP_403_FORBIDDEN
