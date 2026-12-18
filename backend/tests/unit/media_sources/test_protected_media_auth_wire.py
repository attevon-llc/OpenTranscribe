"""The protected-media login form keeps its JSON shape now that the route declares a model."""

from __future__ import annotations

import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.schemas.protected_media import AuthField
from app.schemas.protected_media import ProtectedMediaAuthConfig
from app.services.media_sources.protected_media_plugins.mediacms import MediacmsProvider

_WIRE = [
    {
        "hosts": ["m.example.com"],
        "hosts_with_stored_credentials": [],
        "auth_type": "user_password",
        "fields": [
            {"name": "media_username", "label": "Media username", "type": "text"},
            {"name": "media_password", "label": "Media password", "type": "password"},
        ],
    }
]


def _form() -> ProtectedMediaAuthConfig:
    return ProtectedMediaAuthConfig(
        hosts=["m.example.com"],
        hosts_with_stored_credentials=[],
        auth_type="user_password",
        fields=[
            AuthField(name="media_username", label="Media username", type="text"),
            AuthField(name="media_password", label="Media password", type="password"),
        ],
    )


def test_a_route_with_the_response_model_serializes_the_original_payload():
    app = FastAPI()

    @app.get("/form", response_model=list[ProtectedMediaAuthConfig])
    def form() -> list[ProtectedMediaAuthConfig]:
        return [_form()]

    body = TestClient(app).get("/form").content

    assert json.loads(body) == _WIRE
    assert list(json.loads(body)[0]) == [
        "hosts",
        "hosts_with_stored_credentials",
        "auth_type",
        "fields",
    ]


def test_the_mediacms_form_serializes_to_the_original_payload(monkeypatch):
    provider = MediacmsProvider()
    monkeypatch.setattr(provider, "_get_allowed_hosts", lambda user_id=None: {"m.example.com"})
    monkeypatch.setattr(provider, "_get_all_sources", lambda user_id=None: [])

    form = provider.get_public_auth_config(user_id=1)

    assert form is not None
    assert form.model_dump() == _WIRE[0]
