"""Admin routes refuse a plain user (403) and an anonymous caller (401).

One parametrized table instead of the same two tests pasted into each ``test_admin_*_routes.py``
(parametrize: https://docs.pytest.org/en/stable/how-to/parametrize.html). Each row is a route that
must stay behind the admin dependency: if it were relaxed to ``get_current_active_user``, any
registered account could change deployment-wide policy (retention, retries, summarization, the
backup mirror) or read other accounts' files. A new admin route adds its row here; the file for the
route keeps only its behaviour tests.
"""

from __future__ import annotations

import pytest
from fastapi import status

_SUMMARY = "/api/admin/system/ai-summary"
_RETENTION = "/api/admin/settings/retention-config"
_MIRROR = "/api/admin/backup/mirror"
_WIZARD = "/api/admin/first-run-wizard"
_SCIM_TOKENS = "/api/admin/scim-tokens"
_RETRY = "/api/admin/settings/retry-config"
_GARBAGE = "/api/admin/settings/garbage-cleanup"
_AUTH_CONFIG = "/api/admin/auth-config"
_ABSENT_TOKEN_UUID = "00000000-0000-4000-8000-000000000000"

_ROUTES = [
    pytest.param("GET", _SUMMARY, None, id="ai-summary:GET"),
    pytest.param("PUT", f"{_SUMMARY}?enabled=false", None, id="ai-summary:PUT"),
    pytest.param("GET", _RETENTION, None, id="retention:GET"),
    pytest.param("PUT", _RETENTION, {"retention_days": 30}, id="retention:PUT"),
    pytest.param("GET", f"{_RETENTION}/status", None, id="retention:GET-status"),
    pytest.param(
        "GET", f"{_RETENTION}/preview?retention_days=30", None, id="retention:GET-preview"
    ),
    pytest.param("POST", f"{_RETENTION}/run", None, id="retention:POST-run"),
    pytest.param("GET", _MIRROR, None, id="backup-mirror:GET"),
    pytest.param("PUT", _MIRROR, {"enabled": True}, id="backup-mirror:PUT"),
    pytest.param("POST", f"{_MIRROR}/test-s3", {}, id="backup-mirror:POST-test-s3"),
    pytest.param("POST", f"{_MIRROR}/run", None, id="backup-mirror:POST-run"),
    pytest.param("GET", f"{_WIZARD}/status", None, id="wizard:GET-status"),
    pytest.param("POST", f"{_WIZARD}/complete", None, id="wizard:POST-complete"),
    pytest.param("POST", "/api/admin/redaction-policy/reindex", None, id="redaction:POST-reindex"),
    pytest.param("DELETE", f"{_SCIM_TOKENS}/{_ABSENT_TOKEN_UUID}", None, id="scim-token:DELETE"),
    pytest.param("GET", _RETRY, None, id="retry-config:GET"),
    pytest.param("PUT", _RETRY, {"max_retries": 5}, id="retry-config:PUT"),
    pytest.param("GET", _GARBAGE, None, id="garbage-cleanup:GET"),
    pytest.param("PUT", _GARBAGE, {"max_word_length": 60}, id="garbage-cleanup:PUT"),
    pytest.param("GET", f"{_AUTH_CONFIG}/audit/mfa", None, id="auth-config-audit:GET"),
    pytest.param("POST", f"{_AUTH_CONFIG}/ldap/test", {}, id="auth-config-ldap-test:POST"),
    pytest.param("GET", f"{_AUTH_CONFIG}/email/designation", None, id="email-designation:GET"),
    pytest.param(
        "PUT",
        f"{_AUTH_CONFIG}/email/designation",
        {"config_uuid": None},
        id="email-designation:PUT",
    ),
    pytest.param("POST", f"{_AUTH_CONFIG}/migrate", None, id="auth-config-migrate:POST"),
]


@pytest.mark.parametrize(("method", "path", "body"), _ROUTES)
def test_a_plain_user_is_refused_on_every_route(client, user_token_headers, method, path, body):
    response = client.request(method, path, headers=user_token_headers, json=body)
    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.parametrize(("method", "path", "body"), _ROUTES)
def test_every_route_requires_authentication(client, method, path, body):
    response = client.request(method, path, json=body)
    assert response.status_code == status.HTTP_401_UNAUTHORIZED
