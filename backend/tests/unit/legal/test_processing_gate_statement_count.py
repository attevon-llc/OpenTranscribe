"""The processing gate reads acceptances once per scope, not once per required document.

``_evaluate`` used to probe ``legal_acceptance`` for every required document, and for the
organization once more per document the owner had not accepted. The count is taken with
``app_plan.capture`` at one and at three required documents: the same two statements (the owner's
acceptances, then the organization's) either way. Needs Postgres.
"""

from __future__ import annotations

import pytest
from app_plan import capture

from app.legal import registry
from app.legal.processing_gate import REASON_ACCEPTANCE_REQUIRED
from app.legal.processing_gate import GateConfig
from app.legal.processing_gate import _evaluate
from tests.fixtures.tag_world import make_org
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit

KEYS = (
    "opentranscribe-terms-of-use",
    "opentranscribe-privacy-notice",
    "opentranscribe-data-flows-annex",
)


def _acceptance_reads(db, n: int, owner_id: int, org_id: int):
    config = GateConfig(required_keys=KEYS[:n], scope="either")
    refusal = None

    def call() -> None:
        nonlocal refusal
        refusal = _evaluate(db, config, owner_id, org_id)

    statements = [s for s in capture(db, call) if "legal_acceptance" in s.statement]
    return statements, refusal


def test_the_gate_costs_two_reads_at_any_number_of_documents(db_session):
    db = db_session
    for key in KEYS:
        assert registry.get_document(key) is not None, key
    owner, org = make_user(db, "gate-count"), make_org(db, "gate-count")

    one, refusal_one = _acceptance_reads(db, 1, owner.id, org.id)
    three, refusal_three = _acceptance_reads(db, 3, owner.id, org.id)

    assert refusal_one is not None and refusal_one.code == REASON_ACCEPTANCE_REQUIRED
    assert refusal_three is not None and refusal_three.document_keys == KEYS
    assert len(one) == 2
    assert len(three) == 2, [s.statement[:80] for s in three]


def test_the_document_list_reads_acceptances_once_not_per_document(
    client, db_session, user_token_headers
):
    """``GET /legal/documents`` read the caller's acceptance once per served document."""
    docs = registry.list_documents()
    assert len(docs) >= 3
    response = None

    def call() -> None:
        nonlocal response
        response = client.get("/api/legal/documents", headers=user_token_headers)

    reads = [s for s in capture(db_session, call) if "FROM legal_acceptance" in s.statement]

    assert response is not None and response.status_code == 200
    assert [d["key"] for d in response.json()] == [d.key for d in docs]
    assert len(reads) == 1, [s.statement[:80] for s in reads]
