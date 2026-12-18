"""A settings PUT writes every field in one statement, however many fields it carries.

Each settings router looped over the request's fields and ran a SELECT then an INSERT or UPDATE
per field (racy, and N round trips). They now share ``upsert_user_settings``, one
``INSERT ... ON CONFLICT DO UPDATE``. Red against the loop: one field cost fewer statements
than three.
"""

from __future__ import annotations

import pytest

from tests.fixtures.query_budget import count_at_two_sizes

pytestmark = pytest.mark.unit

_FIELDS = {
    "max_recording_duration": 30,
    "recording_quality": "high",
    "auto_stop_enabled": False,
}


def test_the_recording_put_costs_the_same_statements_for_one_field_and_for_three(
    client, user_token_headers, db_session
):
    sent: dict[int, dict] = {}

    def call(size: int) -> None:
        sent[size] = dict(list(_FIELDS.items())[:size])
        response = client.put(
            "/api/user-settings/recording", json=sent[size], headers=user_token_headers
        )
        assert response.status_code == 200, response.text
        sent[size]["_response"] = response.json()

    def control(size: int) -> None:
        body = sent[size].pop("_response")
        for key, value in sent[size].items():
            assert body[key] == value, f"control: {key} was not stored"

    count_at_two_sizes(call, db_session.connection(), small=1, large=3, budget=30, control=control)
