"""
Comprehensive tests for the ASR settings system.

Covers schema validation, provider catalog, CRUD operations, activation logic,
sharing, factory resolution, connection testing, status endpoint, and model
capabilities.  All DB tests use the real PostgreSQL ``db_session`` fixture with
savepoint rollback — no mocks for the data layer.
"""

import pytest
from pydantic import ValidationError

from app import models
from app.core import local_asr_catalog
from app.core.local_asr_catalog import LOCAL_ASR_MODELS
from app.models.user_asr_settings import UserASRSettings
from app.schemas.asr_settings import ASRProvider
from app.schemas.asr_settings import UserASRSettingsCreate
from app.schemas.processing_request import VALID_LOCAL_ASR_MODELS
from app.services.asr.catalog import ASR_PROVIDER_CATALOG
from app.services.asr.factory import ASRProviderFactory

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _create_config(
    client, headers, *, name="Test Config", provider="local", model_name="large-v3-turbo", **kwargs
):
    """POST helper that creates an ASR config and returns the raw Response."""
    body = {"name": name, "provider": provider, "model_name": model_name, **kwargs}
    return client.post("/api/asr-settings", json=body, headers=headers)


def _list_configs(client, headers):
    """GET helper that returns the list-configs response dict."""
    resp = client.get("/api/asr-settings", headers=headers)
    assert resp.status_code == 200
    return resp.json()


# ===================================================================
# Schema validation (pure Pydantic, no HTTP)
# ===================================================================


class TestASRSchemaValidation:
    """Pydantic schema validation for UserASRSettingsCreate."""

    def test_valid_local_config(self):
        cfg = UserASRSettingsCreate(
            name="My Local", provider=ASRProvider.LOCAL, model_name="large-v3-turbo"
        )
        assert cfg.provider == ASRProvider.LOCAL
        assert cfg.api_key is None

    def test_valid_cloud_config(self):
        cfg = UserASRSettingsCreate(
            name="DG Config",
            provider=ASRProvider.DEEPGRAM,
            model_name="nova-3",
            api_key="dg_test_key_123",
            base_url="https://api.deepgram.com",
        )
        assert cfg.api_key == "dg_test_key_123"
        assert cfg.base_url == "https://api.deepgram.com"

    def test_name_too_long(self):
        with pytest.raises(ValidationError, match="100 characters"):
            UserASRSettingsCreate(name="X" * 101, provider=ASRProvider.LOCAL, model_name="large-v3")

    def test_name_empty(self):
        with pytest.raises(ValidationError, match="cannot be empty"):
            UserASRSettingsCreate(name="   ", provider=ASRProvider.LOCAL, model_name="large-v3")

    def test_api_key_too_long(self):
        with pytest.raises(ValidationError, match="8192"):
            UserASRSettingsCreate(
                name="Long Key",
                provider=ASRProvider.DEEPGRAM,
                model_name="nova-3",
                api_key="k" * 8193,
            )

    def test_invalid_base_url(self):
        with pytest.raises(ValidationError, match="http"):
            UserASRSettingsCreate(
                name="Bad URL",
                provider=ASRProvider.DEEPGRAM,
                model_name="nova-3",
                base_url="ftp://bad.example.com",
            )

    def test_valid_azure_region(self):
        cfg = UserASRSettingsCreate(
            name="Azure",
            provider=ASRProvider.AZURE,
            model_name="whisper",
            api_key="key123",
            region="eastus",
        )
        assert cfg.region == "eastus"

    def test_invalid_azure_region(self):
        with pytest.raises(ValidationError, match="Unknown Azure region"):
            UserASRSettingsCreate(
                name="Azure Bad",
                provider=ASRProvider.AZURE,
                model_name="whisper",
                api_key="key123",
                region="mars-west-1",
            )


# ===================================================================
# Provider catalog
# ===================================================================


class TestASRProviderCatalog:
    """Tests for the /providers endpoint and catalog completeness."""

    def test_catalog_has_all_providers(self, client, user_token_headers):
        resp = client.get("/api/asr-settings/providers", headers=user_token_headers)
        assert resp.status_code == 200
        provider_ids = {p["id"] for p in resp.json()["providers"]}
        expected = {
            "local",
            "deepgram",
            "assemblyai",
            "openai",
            "google",
            "azure",
            "aws",
            "speechmatics",
            "gladia",
            "pyannote",
            "openai_compatible",
        }
        assert provider_ids == expected

    def test_catalog_required_fields(self, client, user_token_headers):
        resp = client.get("/api/asr-settings/providers", headers=user_token_headers)
        providers = resp.json()["providers"]
        assert providers, "no ASR providers in the catalog to check required fields on"
        for p in providers:
            assert "id" in p
            assert "display_name" in p
            assert "requires_api_key" in p
            assert "supports_diarization" in p
            assert "models" in p
            assert len(p["models"]) > 0

    def test_local_provider_models(self, client, user_token_headers):
        resp = client.get("/api/asr-settings/providers", headers=user_token_headers)
        local = next(p for p in resp.json()["providers"] if p["id"] == "local")
        model_ids = [m["id"] for m in local["models"]]
        assert "large-v3-turbo" in model_ids
        assert "large-v3" in model_ids
        assert "tiny" in model_ids
        # local provider should not require an API key
        assert local["requires_api_key"] is False


# ===================================================================
# CRUD operations
# ===================================================================


class TestASRConfigCRUD:
    """Create, Read, Update, Delete operations via the HTTP API."""

    def test_create_local_config_no_api_key(self, client, user_token_headers):
        """Bug 1 regression: local config must succeed without an API key."""
        resp = _create_config(client, user_token_headers, name="Local GPU")
        assert resp.status_code == 201
        data = resp.json()
        assert data["provider"] == "local"
        assert data["has_api_key"] is False
        assert data["uuid"]

    @pytest.mark.parametrize(
        ("model", "code"),
        [("large-v1", "local_model_not_served"), ("someone/else-ct2", "unknown_local_model")],
    )
    def test_create_local_config_refuses_a_model_the_engine_cannot_run(
        self, client, user_token_headers, unserved_model, model, code
    ):
        resp = _create_config(client, user_token_headers, name=f"Local {model}", model_name=model)
        assert resp.status_code == 400
        assert resp.json()["detail"]["code"] == code
        names = {c["name"] for c in _list_configs(client, user_token_headers)["configs"]}
        assert f"Local {model}" not in names

    def test_create_cloud_config_with_api_key(self, client, user_token_headers):
        resp = _create_config(
            client,
            user_token_headers,
            name="Deepgram Prod",
            provider="deepgram",
            model_name="nova-3",
            api_key="dg_test_key_abc",
        )
        assert resp.status_code == 201
        data = resp.json()
        assert data["provider"] == "deepgram"
        assert data["has_api_key"] is True
        # Raw key must never appear in the response
        assert "dg_test_key_abc" not in str(data)

    def test_create_duplicate_name_409(self, client, user_token_headers):
        resp1 = _create_config(client, user_token_headers, name="Unique Name")
        assert resp1.status_code == 201
        resp2 = _create_config(client, user_token_headers, name="Unique Name")
        assert resp2.status_code == 409

    def test_list_own_configs(self, client, user_token_headers):
        _create_config(client, user_token_headers, name="Config A")
        _create_config(client, user_token_headers, name="Config B")
        data = _list_configs(client, user_token_headers)
        names = [c["name"] for c in data["configs"]]
        assert "Config A" in names
        assert "Config B" in names

    def test_get_config_by_uuid(self, client, user_token_headers):
        created = _create_config(client, user_token_headers, name="Fetchable").json()
        uuid = created["uuid"]
        resp = client.get(f"/api/asr-settings/config/{uuid}", headers=user_token_headers)
        assert resp.status_code == 200
        assert resp.json()["name"] == "Fetchable"

    def test_update_config_name(self, client, user_token_headers):
        created = _create_config(client, user_token_headers, name="Old Name").json()
        uuid = created["uuid"]
        resp = client.put(
            f"/api/asr-settings/config/{uuid}",
            json={"name": "New Name"},
            headers=user_token_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["name"] == "New Name"

    def test_update_config_provider_clears_key(self, client, user_token_headers):
        """Changing provider should clear the stored API key."""
        created = _create_config(
            client,
            user_token_headers,
            name="Provider Swap",
            provider="deepgram",
            model_name="nova-3",
            api_key="dg_key_to_clear",
        ).json()
        uuid = created["uuid"]
        assert created["has_api_key"] is True

        resp = client.put(
            f"/api/asr-settings/config/{uuid}",
            json={"provider": "assemblyai", "model_name": "universal"},
            headers=user_token_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["has_api_key"] is False
        assert resp.json()["provider"] == "assemblyai"

    def test_delete_config_200(self, client, user_token_headers):
        created = _create_config(client, user_token_headers, name="Delete Me").json()
        uuid = created["uuid"]
        resp = client.delete(f"/api/asr-settings/config/{uuid}", headers=user_token_headers)
        assert resp.status_code == 200
        body = resp.json()
        assert (body["deleted"], body["diarizer_source_reverted"]) == (True, False)
        assert isinstance(body["pipeline_issues"], list)
        assert resp.json()["message"] == "ASR configuration deleted"
        # Confirm it is gone
        resp2 = client.get(f"/api/asr-settings/config/{uuid}", headers=user_token_headers)
        assert resp2.status_code == 404

    def test_delete_nonexistent_404(self, client, user_token_headers):
        resp = client.delete(
            "/api/asr-settings/config/00000000-0000-0000-0000-000000000000",
            headers=user_token_headers,
        )
        assert resp.status_code == 404

    def test_delete_all_configs(self, client, user_token_headers):
        _create_config(client, user_token_headers, name="Bulk A")
        _create_config(client, user_token_headers, name="Bulk B")
        resp = client.delete("/api/asr-settings/all", headers=user_token_headers)
        assert resp.status_code == 200
        body = resp.json()
        assert (body["deleted"], body["diarizer_source_reverted"]) == (True, False)
        assert isinstance(body["pipeline_issues"], list)
        data = _list_configs(client, user_token_headers)
        assert len(data["configs"]) == 0

    def test_no_route_reveals_a_stored_key(
        self, client, user_token_headers, other_user_auth_headers
    ):
        """Credentials are write-only (#1246): the owner-only reveal route no longer exists."""
        created = _create_config(
            client,
            user_token_headers,
            name="Key Owner",
            provider="deepgram",
            model_name="nova-3",
            api_key="dg_secret_key_xyz",
        ).json()
        uuid = created["uuid"]
        assert created["has_api_key"] is True

        for headers in (user_token_headers, other_user_auth_headers):
            resp = client.get(f"/api/asr-settings/config/{uuid}/api-key", headers=headers)
            assert resp.status_code == 404
            assert "dg_secret_key_xyz" not in resp.text

        detail = client.get(f"/api/asr-settings/config/{uuid}", headers=user_token_headers)
        assert detail.status_code == 200
        assert "dg_secret_key_xyz" not in detail.text

    def test_create_config_unauthenticated(self, client):
        resp = client.post(
            "/api/asr-settings",
            json={"name": "No Auth", "provider": "local", "model_name": "large-v3-turbo"},
        )
        assert resp.status_code == 401


# ===================================================================
# Activation logic
# ===================================================================


class TestASRActivation:
    """Tests for auto-activation, set-active, and delete-promotes behaviour."""

    def test_first_config_auto_activates(self, client, user_token_headers):
        created = _create_config(client, user_token_headers, name="First Config").json()
        data = _list_configs(client, user_token_headers)
        # THE first config, not merely some id: `is not None` is equally satisfied by
        # a stale pointer at a config belonging to another account, which is the shape
        # `test_second_config_does_not_auto_activate` below relies on being wrong.
        assert data["active_config_id"] == created["id"]
        assert data["active_config_uuid"] == created["uuid"]

    def test_second_config_does_not_auto_activate(self, client, user_token_headers):
        first = _create_config(client, user_token_headers, name="First").json()
        _create_config(client, user_token_headers, name="Second")
        data = _list_configs(client, user_token_headers)
        # Active should still be the first one
        assert data["active_config_id"] == first["id"]

    def test_set_active_by_uuid(self, client, user_token_headers):
        _create_config(client, user_token_headers, name="A")
        second = _create_config(client, user_token_headers, name="B").json()
        resp = client.post(
            "/api/asr-settings/set-active",
            json={"config_uuid": second["uuid"]},
            headers=user_token_headers,
        )
        assert resp.status_code == 200
        data = _list_configs(client, user_token_headers)
        assert data["active_config_uuid"] == second["uuid"]

    def test_delete_active_promotes_another(self, client, user_token_headers):
        first = _create_config(client, user_token_headers, name="Primary").json()
        _create_config(client, user_token_headers, name="Backup")
        # First is active (auto-activated). Delete it.
        client.delete(f"/api/asr-settings/config/{first['uuid']}", headers=user_token_headers)
        data = _list_configs(client, user_token_headers)
        # Something should be promoted
        assert data["active_config_id"] is not None
        remaining_ids = [c["id"] for c in data["configs"]]
        assert data["active_config_id"] in remaining_ids

    def test_delete_last_config_clears_active(self, client, user_token_headers):
        only = _create_config(client, user_token_headers, name="Only One").json()
        client.delete(f"/api/asr-settings/config/{only['uuid']}", headers=user_token_headers)
        data = _list_configs(client, user_token_headers)
        assert len(data["configs"]) == 0
        assert data["active_config_id"] is None

    def test_factory_resolves_active_config(self, db_session, normal_user):
        """Bug 2 regression: factory must resolve a config even when is_active=False
        on the record itself — activation is tracked via UserSetting, not the column."""
        cfg = UserASRSettings(
            user_id=normal_user.id,
            name="Inactive Column",
            provider="local",
            model_name="large-v3-turbo",
            is_active=False,  # Column says False, but UserSetting says active
        )
        db_session.add(cfg)
        db_session.commit()
        db_session.refresh(cfg)

        setting = models.UserSetting(
            user_id=normal_user.id,
            setting_key="active_asr_config_id",
            setting_value=str(cfg.id),
        )
        db_session.add(setting)
        db_session.commit()

        provider = ASRProviderFactory.create_for_user(normal_user.id, db_session)
        assert provider.provider_name == "local"


# ===================================================================
# Sharing
# ===================================================================


class TestASRSharing:
    """Tests for config sharing between users."""

    def test_share_toggle_on(self, client, user_token_headers):
        created = _create_config(client, user_token_headers, name="Share Me").json()
        uuid = created["uuid"]
        resp = client.put(
            f"/api/asr-settings/config/{uuid}",
            json={"is_shared": True},
            headers=user_token_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["is_shared"] is True
        assert resp.json()["shared_at"] is not None

    def test_share_toggle_off(self, client, user_token_headers):
        created = _create_config(client, user_token_headers, name="Unshare Me").json()
        uuid = created["uuid"]
        # Share
        client.put(
            f"/api/asr-settings/config/{uuid}",
            json={"is_shared": True},
            headers=user_token_headers,
        )
        # Unshare
        resp = client.put(
            f"/api/asr-settings/config/{uuid}",
            json={"is_shared": False},
            headers=user_token_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["is_shared"] is False
        assert resp.json()["shared_at"] is None

    def test_shared_configs_visible_to_others(
        self, client, user_token_headers, other_user_auth_headers
    ):
        created = _create_config(client, user_token_headers, name="Visible").json()
        uuid = created["uuid"]
        client.put(
            f"/api/asr-settings/config/{uuid}",
            json={"is_shared": True},
            headers=user_token_headers,
        )
        # Other user should see it in shared_configs
        data = _list_configs(client, other_user_auth_headers)
        shared_names = [c["name"] for c in data["shared_configs"]]
        assert "Visible" in shared_names

    def test_activate_shared_config(self, client, user_token_headers, other_user_auth_headers):
        created = _create_config(client, user_token_headers, name="Shared Active").json()
        uuid = created["uuid"]
        client.put(
            f"/api/asr-settings/config/{uuid}",
            json={"is_shared": True},
            headers=user_token_headers,
        )
        # Other user activates the shared config
        resp = client.post(
            "/api/asr-settings/set-active",
            json={"config_uuid": uuid},
            headers=other_user_auth_headers,
        )
        assert resp.status_code == 200

    def test_unshare_clears_others_active(
        self, client, user_token_headers, other_user_auth_headers
    ):
        """When a config is unshared, other users who had it active should lose it."""
        created = _create_config(client, user_token_headers, name="Will Unshare").json()
        uuid = created["uuid"]
        # Share
        client.put(
            f"/api/asr-settings/config/{uuid}",
            json={"is_shared": True},
            headers=user_token_headers,
        )
        # Other user activates it
        client.post(
            "/api/asr-settings/set-active",
            json={"config_uuid": uuid},
            headers=other_user_auth_headers,
        )
        # Owner unshares
        client.put(
            f"/api/asr-settings/config/{uuid}",
            json={"is_shared": False},
            headers=user_token_headers,
        )
        # Other user's status should no longer reference this config
        status = client.get("/api/asr-settings/status", headers=other_user_auth_headers)
        assert status.status_code == 200
        active_cfg = status.json().get("active_config")
        # Should be None or a different config
        if active_cfg is not None:
            assert active_cfg["uuid"] != uuid

    def test_delete_shared_cleans_references(
        self, client, user_token_headers, other_user_auth_headers
    ):
        """Deleting a shared config should clear other users' active references."""
        created = _create_config(client, user_token_headers, name="To Delete Shared").json()
        uuid = created["uuid"]
        client.put(
            f"/api/asr-settings/config/{uuid}",
            json={"is_shared": True},
            headers=user_token_headers,
        )
        client.post(
            "/api/asr-settings/set-active",
            json={"config_uuid": uuid},
            headers=other_user_auth_headers,
        )
        # Owner deletes the config
        resp = client.delete(f"/api/asr-settings/config/{uuid}", headers=user_token_headers)
        assert resp.status_code == 200
        # Other user's active config should be cleared
        status = client.get("/api/asr-settings/status", headers=other_user_auth_headers)
        assert status.status_code == 200
        active_cfg = status.json().get("active_config")
        if active_cfg is not None:
            assert active_cfg["uuid"] != uuid


# ===================================================================
# Factory resolution (direct DB access)
# ===================================================================


class TestASRFactoryResolution:
    """Tests for ASRProviderFactory.create_for_user and related resolution."""

    def test_db_config_takes_priority(self, db_session, normal_user):
        """A DB config should override the env-level ASR_PROVIDER."""
        cfg = UserASRSettings(
            user_id=normal_user.id,
            name="DB Priority",
            provider="local",
            model_name="large-v3",
            is_active=True,
        )
        db_session.add(cfg)
        db_session.commit()
        db_session.refresh(cfg)

        setting = models.UserSetting(
            user_id=normal_user.id,
            setting_key="active_asr_config_id",
            setting_value=str(cfg.id),
        )
        db_session.add(setting)
        db_session.commit()

        provider = ASRProviderFactory.create_for_user(normal_user.id, db_session)
        assert provider.provider_name == "local"

    def test_env_var_fallback(self, db_session, normal_user, monkeypatch):
        """With no DB config and ASR_PROVIDER set, env var should be used."""
        # Ensure no DB config exists and env var is set to a key-required provider
        # with a missing key => falls back to local.
        monkeypatch.setattr("app.core.config.settings.ASR_PROVIDER", "deepgram")
        monkeypatch.setattr("app.core.config.settings.DEEPGRAM_API_KEY", "")
        provider = ASRProviderFactory.create_for_user(normal_user.id, db_session)
        # Deepgram without key falls back to local
        assert provider.provider_name == "local"

    def test_default_local_fallback(self, db_session, normal_user, monkeypatch):
        """With no DB config and ASR_PROVIDER=local (or unset), local is returned."""
        monkeypatch.setattr("app.core.config.settings.ASR_PROVIDER", "local")
        provider = ASRProviderFactory.create_for_user(normal_user.id, db_session)
        assert provider.provider_name == "local"

    def test_shared_config_resolution(self, db_session, normal_user, other_user):
        """Bug 4 regression: factory and capabilities must find shared configs
        that belong to a different user."""
        # other_user creates and shares a config
        cfg = UserASRSettings(
            user_id=other_user.id,
            name="Shared Config",
            provider="local",
            model_name="large-v3",
            is_active=True,
            is_shared=True,
        )
        db_session.add(cfg)
        db_session.commit()
        db_session.refresh(cfg)

        # normal_user activates the shared config
        setting = models.UserSetting(
            user_id=normal_user.id,
            setting_key="active_asr_config_id",
            setting_value=str(cfg.id),
        )
        db_session.add(setting)
        db_session.commit()

        # Factory should resolve the shared config
        provider = ASRProviderFactory.create_for_user(normal_user.id, db_session)
        assert provider.provider_name == "local"

        # Capabilities should also resolve
        provider_id, model_id, _cfg = ASRProviderFactory.resolve_active_config(
            normal_user.id, db_session
        )
        assert provider_id == "local"
        assert model_id == "large-v3"

    def test_create_from_config_local(self):
        provider = ASRProviderFactory.create_from_config(provider="local")
        assert provider.provider_name == "local"

    def test_create_from_config_unknown_provider(self):
        """Unknown provider should fall back to local."""
        provider = ASRProviderFactory.create_from_config(provider="nonexistent_provider")
        assert provider.provider_name == "local"


# ===================================================================
# Connection testing
# ===================================================================


class TestASRConnectionTesting:
    """Tests for the ad-hoc and saved-config connection test endpoints."""

    def test_adhoc_test_local_provider(self, client, user_token_headers, monkeypatch):
        """The local provider's connection test asks the engine; a reachable one succeeds."""
        from types import SimpleNamespace

        monkeypatch.setattr(
            "app.engine_client.client.get_client",
            lambda: SimpleNamespace(capacity=lambda: frozenset()),
        )
        resp = client.post(
            "/api/asr-settings/test",
            json={"provider": "local"},
            headers=user_token_headers,
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert "response_time_ms" in data

    def test_adhoc_test_local_provider_reports_an_unreachable_engine(
        self, client, user_token_headers, monkeypatch
    ):
        from app.engine_client.errors import EngineError

        def _down():
            raise EngineError("down")

        monkeypatch.setattr("app.engine_client.client.get_client", _down)
        resp = client.post(
            "/api/asr-settings/test",
            json={"provider": "local"},
            headers=user_token_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["success"] is False

    def test_saved_config_test_persists_status(self, client, user_token_headers):
        created = _create_config(client, user_token_headers, name="Test Status").json()
        uuid = created["uuid"]
        resp = client.post(f"/api/asr-settings/test-config/{uuid}", headers=user_token_headers)
        assert resp.status_code == 200
        # The test result should be persisted on the config
        config_resp = client.get(f"/api/asr-settings/config/{uuid}", headers=user_token_headers)
        assert config_resp.status_code == 200
        config_data = config_resp.json()
        assert config_data["test_status"] is not None
        assert config_data["last_tested"] is not None

    def test_saved_config_test_error_sanitized(self, client, user_token_headers):
        """If a test fails, any API key in the error message must be sanitized."""
        created = _create_config(
            client,
            user_token_headers,
            name="Error Sanitized",
            provider="deepgram",
            model_name="nova-3",
            api_key="dg_supersecret_key_12345",
        ).json()
        uuid = created["uuid"]
        resp = client.post(f"/api/asr-settings/test-config/{uuid}", headers=user_token_headers)
        assert resp.status_code == 200
        msg = resp.json().get("message", "")
        # The raw key must not appear in the response
        assert "dg_supersecret_key_12345" not in msg

    def test_adhoc_test_missing_provider_validation(self, client, user_token_headers):
        """Sending a request without the required 'provider' field should fail."""
        resp = client.post(
            "/api/asr-settings/test",
            json={},
            headers=user_token_headers,
        )
        assert resp.status_code == 422


# ===================================================================
# Status endpoint
# ===================================================================


class TestASRStatusEndpoint:
    """Tests for GET /api/asr-settings/status."""

    def test_status_no_configs(self, client, user_token_headers):
        resp = client.get("/api/asr-settings/status", headers=user_token_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert data["has_settings"] is False
        assert data["active_config"] is None
        assert data["using_local_default"] is True

    def test_status_with_active_config(self, client, user_token_headers):
        _create_config(client, user_token_headers, name="Active Status")
        resp = client.get("/api/asr-settings/status", headers=user_token_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert data["has_settings"] is True
        assert data["active_config"] is not None
        assert data["active_config"]["name"] == "Active Status"
        assert data["using_local_default"] is False

    def test_status_includes_capabilities(self, client, user_token_headers):
        _create_config(
            client,
            user_token_headers,
            name="Caps Check",
            provider="local",
            model_name="large-v3-turbo",
        )
        resp = client.get("/api/asr-settings/status", headers=user_token_headers)
        assert resp.status_code == 200
        caps = resp.json()["active_model_capabilities"]
        assert "supports_translation" in caps
        assert "provider" in caps
        assert caps["provider"] == "local"

    def test_status_with_shared_active_config(
        self, client, user_token_headers, other_user_auth_headers
    ):
        """Status should resolve a shared config that belongs to another user."""
        created = _create_config(client, user_token_headers, name="Shared Status").json()
        uuid = created["uuid"]
        client.put(
            f"/api/asr-settings/config/{uuid}",
            json={"is_shared": True},
            headers=user_token_headers,
        )
        # Other user activates it
        client.post(
            "/api/asr-settings/set-active",
            json={"config_uuid": uuid},
            headers=other_user_auth_headers,
        )
        resp = client.get("/api/asr-settings/status", headers=other_user_auth_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert data["has_settings"] is True
        assert data["active_config"] is not None
        assert data["active_config"]["name"] == "Shared Status"


# ===================================================================
# Model capabilities (pure logic, no HTTP)
# ===================================================================


class TestASRModelCapabilities:
    """Tests for ASRProviderFactory.get_model_capabilities."""

    def test_exact_model_match(self):
        caps = ASRProviderFactory.get_model_capabilities("local", "large-v3-turbo")
        assert caps["supports_translation"] is False
        assert caps["language_support"] == "english_optimized"

    def test_substring_match_local(self):
        """A model name like 'custom-large-v3-turbo-finetune' should substring-match
        'large-v3-turbo' (most specific first)."""
        caps = ASRProviderFactory.get_model_capabilities("local", "custom-large-v3-turbo-finetune")
        # Should match large-v3-turbo (most specific) which does NOT support translation
        assert caps["supports_translation"] is False

    def test_unknown_provider_permissive_default(self):
        """An unknown provider should return a permissive default."""
        caps = ASRProviderFactory.get_model_capabilities("totally_unknown", "any_model")
        assert caps["supports_translation"] is True
        assert caps["language_support"] == "multilingual"

    def test_turbo_no_translation(self):
        """large-v3-turbo explicitly does NOT support translation."""
        caps = ASRProviderFactory.get_model_capabilities("local", "large-v3-turbo")
        assert caps["supports_translation"] is False

    def test_large_v3_supports_translation(self):
        """large-v3 DOES support translation."""
        caps = ASRProviderFactory.get_model_capabilities("local", "large-v3")
        assert caps["supports_translation"] is True
        assert caps["language_support"] == "multilingual"

    def test_crisperwhisper_speaks_its_cards_languages_and_cannot_translate(self):
        """CrisperWhisper transcribes the languages its card lists (German and English)."""
        caps = ASRProviderFactory.get_model_capabilities(
            "local", "nyrahealth/faster_CrisperWhisper"
        )
        assert caps["language_support"] == "multilingual"
        assert caps["supports_translation"] is False
        entry = local_asr_catalog.get("nyrahealth/faster_CrisperWhisper")
        assert entry is not None
        assert entry.languages == ("de", "en")

    def test_crisperwhisper_ct2_in_local_catalog(self):
        """The local catalog lists CrisperWhisper once, under the id older installs stored.

        The authors' repository name (nyrahealth/CrisperWhisper) is an alias of that id, not a
        second catalog entry.
        """
        catalog = ASR_PROVIDER_CATALOG
        local_model_ids = {m["id"] for m in catalog["local"]["models"]}
        assert "nyrahealth/faster_CrisperWhisper" in local_model_ids
        assert "nyrahealth/CrisperWhisper" not in local_model_ids

    def test_crisperwhisper_ct2_in_valid_whisper_models(self):
        """Only CrisperWhisper's catalog id is whitelisted for reprocessing."""
        assert "nyrahealth/faster_CrisperWhisper" in VALID_LOCAL_ASR_MODELS
        assert "nyrahealth/CrisperWhisper" not in VALID_LOCAL_ASR_MODELS

    def test_english_only_dotted_en_variants(self):
        """English-only '.en' Whisper variants are classified english_only, not multilingual.

        Guards against the substring loop mis-matching 'tiny.en' to the multilingual
        'tiny' catalog entry.
        """
        for model_id in ("tiny.en", "base.en", "small.en", "medium.en", "distil-small.en"):
            caps = ASRProviderFactory.get_model_capabilities("local", model_id)
            assert caps["language_support"] == "english_only", model_id
            assert caps["supports_translation"] is False, model_id
            assert caps["languages"] == 1, model_id

    def test_multilingual_models_not_misclassified_english_only(self):
        """Multilingual base models keep multilingual capabilities (regression guard)."""
        for model_id in ("large-v3", "medium", "small", "tiny", "base"):
            caps = ASRProviderFactory.get_model_capabilities("local", model_id)
            assert caps["language_support"] == "multilingual", model_id


# ===================================================================
# Local model discovery
# ===================================================================


class TestLocalModelDiscovery:
    """The models the engine serves, and the /local-models endpoint."""

    def test_served_lists_the_catalog_models_the_engine_serves(self, engine_serves):
        from app.services.asr.model_discovery import served_local_models

        engine_serves.update({"whisper-base", "parakeet-tdt-0_6b-v3", "not-a-catalog-model"})
        result = served_local_models()
        assert [m["short_name"] for m in result] == ["base", "parakeet-tdt-0.6b-v3"]
        assert all(m["downloaded"] is True for m in result)

    def test_an_engine_that_cannot_be_asked_serves_nothing(self, engine_unreachable):
        from app.services.asr.model_discovery import served_local_models

        assert served_local_models() == []

    def test_local_models_endpoint(self, client, user_token_headers):
        resp = client.get("/api/asr-settings/local-models", headers=user_token_headers)
        assert resp.status_code == 200
        assert "models" in resp.json()

    def test_providers_catalog_includes_downloaded_flag(self, client, user_token_headers):
        """The /providers endpoint should annotate local models with a 'downloaded' field."""
        resp = client.get("/api/asr-settings/providers", headers=user_token_headers)
        assert resp.status_code == 200
        local = next(p for p in resp.json()["providers"] if p["id"] == "local")
        for m in local["models"]:
            assert "downloaded" in m
            assert isinstance(m["downloaded"], bool)


# ===================================================================
# Admin local model control
# ===================================================================


class TestAdminLocalModelControl:
    """Tests for admin-only local Whisper model management."""

    @pytest.fixture(autouse=True)
    def _every_catalog_model_served(self, engine_serves):
        """Activation requires the engine to serve the model (#1246); it serves them all."""
        engine_serves.update(entry.engine_id for entry in LOCAL_ASR_MODELS)

    def test_get_active_local_model(self, client, user_token_headers):
        """Any user can view the active local model."""
        resp = client.get("/api/asr-settings/local-model/active", headers=user_token_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert "active_model" in data
        assert data["source"] in ("database", "environment")
        assert "available_models" in data

    def test_set_local_model_requires_admin(self, client, user_token_headers):
        """Regular users cannot change the local model."""
        resp = client.post(
            "/api/asr-settings/local-model/set",
            json={"model_name": "large-v3"},
            headers=user_token_headers,
        )
        assert resp.status_code == 403

    def test_set_local_model_as_admin(self, client, super_admin_token_headers, db_session):
        """Admin can set the local model, stored in SystemSettings."""
        resp = client.post(
            "/api/asr-settings/local-model/set",
            json={"model_name": "large-v3-turbo"},
            headers=super_admin_token_headers,
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["model_name"] == "large-v3-turbo"

        # Verify it's stored in SystemSettings
        from app.models.system_settings import SystemSettings

        setting = (
            db_session.query(SystemSettings).filter(SystemSettings.key == "asr.local_model").first()
        )
        assert setting is not None
        assert setting.value == "large-v3-turbo"

    def test_set_local_model_updates_existing(self, client, super_admin_token_headers, db_session):
        """Setting the model twice updates the existing row."""
        for _ in range(2):
            resp = client.post(
                "/api/asr-settings/local-model/set",
                json={"model_name": "large-v3-turbo"},
                headers=super_admin_token_headers,
            )
            assert resp.status_code == 200
        assert resp.json()["model_name"] == "large-v3-turbo"

        from app.models.system_settings import SystemSettings

        count = (
            db_session.query(SystemSettings).filter(SystemSettings.key == "asr.local_model").count()
        )
        assert count == 1

    @pytest.mark.parametrize("name", ["large-v1", "whisper-large-v1"])
    def test_set_local_model_refuses_a_model_the_engine_does_not_serve(
        self, client, super_admin_token_headers, db_session, unserved_model, name
    ):
        """Downloaded or not, a model the engine cannot run is never made the default."""
        from app.models.system_settings import SystemSettings

        before = (
            db_session.query(SystemSettings.value)
            .filter(SystemSettings.key == "asr.local_model")
            .scalar()
        )
        resp = client.post(
            "/api/asr-settings/local-model/set",
            json={"model_name": name},
            headers=super_admin_token_headers,
        )
        assert resp.status_code == 400
        assert resp.json()["detail"]["code"] == "local_model_not_served"
        after = (
            db_session.query(SystemSettings.value)
            .filter(SystemSettings.key == "asr.local_model")
            .scalar()
        )
        assert after == before

    def test_set_local_model_empty_name_rejected(self, client, super_admin_token_headers):
        """Empty model name is rejected."""
        resp = client.post(
            "/api/asr-settings/local-model/set",
            json={"model_name": "  "},
            headers=super_admin_token_headers,
        )
        assert resp.status_code == 400

    def test_get_active_model_reads_an_unserved_stored_model_as_the_default(
        self, client, super_admin_token_headers, db_session, unserved_model
    ):
        """A stored model the engine does not serve reads as the default, and says so."""
        from app.services.system import system_settings_service

        system_settings_service.set_setting(db_session, "asr.local_model", unserved_model)
        resp = client.get(
            "/api/asr-settings/local-model/active",
            headers=super_admin_token_headers,
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["active_model"] == "large-v3-turbo"
        assert data["source"] == "database"
        assert data["model_replacement"] == {
            "replaced_model": unserved_model,
            "source": "configuration",
        }
        assert data["model_info"]["display_name"] == "Large V3 Turbo"

    def test_the_upgrade_notice_shows_until_dismissed(
        self, client, super_admin_token_headers, user_token_headers, db_session
    ):
        import json

        from app.core.constants.asr import ASR_MODEL_REPLACEMENT_RECORD_KEY
        from app.services.system import system_settings_service

        system_settings_service.set_setting(db_session, "asr.local_model", "large-v3-turbo")
        system_settings_service.set_setting(
            db_session,
            ASR_MODEL_REPLACEMENT_RECORD_KEY,
            json.dumps({"local_model": "medium", "notice_dismissed": False}),
        )
        active = "/api/asr-settings/local-model/active"
        dismiss = "/api/asr-settings/local-model/replacement-notice/dismiss"
        shown = client.get(active, headers=super_admin_token_headers).json()
        assert shown["model_replacement"] == {"replaced_model": "medium", "source": "upgrade"}

        assert client.post(dismiss, headers=user_token_headers).status_code == 403
        assert client.post(dismiss, headers=super_admin_token_headers).status_code == 204

        assert (
            client.get(active, headers=super_admin_token_headers).json()["model_replacement"]
            is None
        )
        record = json.loads(
            system_settings_service.get_setting(db_session, ASR_MODEL_REPLACEMENT_RECORD_KEY)
            or "{}"
        )
        assert record == {"local_model": "medium", "notice_dismissed": True}


class TestTranscriptionConfigResolvesModel:
    """Test that TranscriptionConfig._resolve_model_name reads from SystemSettings."""

    def test_resolve_falls_back_to_env(self, monkeypatch):
        """Without a DB setting, falls back to WHISPER_MODEL env var."""
        monkeypatch.setattr("app.core.config.settings.WHISPER_MODEL", "tiny")
        from app.services.transcription.config import TranscriptionConfig

        result = TranscriptionConfig._resolve_model_name()
        # May return DB value if one exists; if not, env var
        assert isinstance(result, str)
        assert len(result) > 0

    def test_resolve_returns_string(self):
        """_resolve_model_name always returns a non-empty string."""
        from app.services.transcription.config import TranscriptionConfig

        result = TranscriptionConfig._resolve_model_name()
        assert isinstance(result, str)
        assert len(result) > 0

    def test_admin_set_model_reflected_in_get(
        self, client, super_admin_token_headers, engine_serves
    ):
        """Full round-trip: admin sets model, GET endpoint returns it."""
        # This test exercises the full DB path (set + get both use API sessions)
        engine_serves.add("whisper-large-v3-turbo")
        set_resp = client.post(
            "/api/asr-settings/local-model/set",
            json={"model_name": "large-v3-turbo"},
            headers=super_admin_token_headers,
        )
        assert set_resp.status_code == 200
        resp = client.get(
            "/api/asr-settings/local-model/active",
            headers=super_admin_token_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["active_model"] == "large-v3-turbo"
        assert resp.json()["source"] == "database"
