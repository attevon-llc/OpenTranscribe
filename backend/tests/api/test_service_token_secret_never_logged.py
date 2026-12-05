"""A service token never reaches a log record, an audit event or the database (issue #1393).

Wave run. Mutation proof 4 (log the raw token in ``authenticate_service_token``) turns this red.
"""

from __future__ import annotations

import logging
from uuid import uuid4

from app.auth import audit as audit_module
from app.models.service_token import ServiceToken


def test_the_token_and_its_secret_appear_nowhere(
    client, super_admin_token_headers, db_session, caplog, monkeypatch
):
    audits: list[dict] = []
    original = audit_module.audit_logger.log

    def record(**kwargs):
        audits.append(kwargs)
        return original(**kwargs)

    monkeypatch.setattr(audit_module.audit_logger, "log", record)
    caplog.set_level(logging.DEBUG)

    account = client.post(
        "/api/admin/service-accounts",
        headers=super_admin_token_headers,
        json={"name": f"e2e-svc-{uuid4().hex[:8]}"},
    ).json()
    created = client.post(
        f"/api/admin/service-accounts/{account['uuid']}/tokens",
        headers=super_admin_token_headers,
        json={"name": "never logged", "scopes": ["media:read"]},
    )
    assert created.status_code == 201
    raw = created.json()["token"]
    secret = raw[len("otst_") + 33 :]  # after the 32-hex public id and its separator
    bearer = {"Authorization": f"Bearer {raw}"}

    assert client.get(f"/api/files/{uuid4()}", headers=bearer).status_code == 404  # allowed
    assert client.get("/api/users/me", headers=bearer).status_code == 403  # refused route
    wrong = {"Authorization": f"Bearer {raw[:-1]}{'A' if raw[-1] != 'A' else 'B'}"}
    assert client.get(f"/api/files/{uuid4()}", headers=wrong).status_code == 401

    assert caplog.records, "nothing was captured; the check would prove nothing"
    for record_ in caplog.records:
        text = " ".join([str(record_.msg), repr(record_.args), str(record_.exc_text or "")])
        assert raw not in text
        assert secret not in text
    assert audits
    assert raw not in repr(audits)
    assert secret not in repr(audits)

    row = db_session.query(ServiceToken).filter_by(uuid=created.json()["uuid"]).one()
    columns = repr({c.name: getattr(row, c.name) for c in ServiceToken.__table__.columns})
    assert raw not in columns
    assert secret not in columns
