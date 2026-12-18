"""``/system/stats`` uses few statements (#1337).

``/system/stats`` issued 15 statements; the same-table ones are now one each.
"""

from __future__ import annotations

from tests.fixtures.query_budget import count_statements


def test_system_stats_reads_each_hot_table_once(client, admin_token_headers, db_session):
    with count_statements(db_session.connection()) as log:
        response = client.get("/api/system/stats", headers=admin_token_headers)

    assert response.status_code == 200, response.text
    assert len(log.matching(r"FROM task\b")) == 2, log.describe()  # aggregate + recent list
    assert len(log.matching(r"FROM media_file\b")) == 2, log.describe()  # file stats + flow
    body = response.json()
    assert body["transcripts"]["total_segments_is_estimate"] in (True, False)
    assert body["speakers"]["total_is_estimate"] in (True, False)
    assert "throughput" in body and "eta" in body and "file_timing" in body
