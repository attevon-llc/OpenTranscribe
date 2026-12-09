"""COPY text encoding, the OpenSearch router and the media stub (plan 7.4)."""

from __future__ import annotations

import io
import uuid
import wave
from datetime import datetime
from typing import Any

import pytest

from app.scripts.scale_dataset import media_objects
from app.scripts.scale_dataset import writers_os
from app.scripts.scale_dataset.tables import COPY_COLUMNS
from app.scripts.scale_dataset.writers_pg import copy_statement
from app.scripts.scale_dataset.writers_pg import encode_rows
from app.scripts.scale_dataset.writers_pg import encode_value


def test_copy_text_encoding_covers_every_type_the_builder_writes() -> None:
    u = uuid.UUID("12345678-1234-5678-1234-567812345678")
    assert encode_value(None) == "\\N"
    assert (encode_value(True), encode_value(False)) == ("t", "f")
    assert encode_value(datetime(2026, 1, 2, 3, 4, 5)) == "2026-01-02 03:04:05"
    assert encode_value(u) == str(u)
    assert encode_value(1.5) == "1.5"
    assert encode_value(7) == "7"
    assert encode_value({"a": [1, "x"]}) == '{"a":[1,"x"]}'


def test_copy_text_escapes_the_characters_that_would_split_a_row() -> None:
    nasty = "a\tb\nc\rd\\e"
    line = encode_rows([(1, nasty)])
    assert line == "1\ta\\tb\\nc\\rd\\\\e\n"
    assert line.count("\n") == 1 and line.count("\t") == 1  # one row, two fields
    assert "\t" not in encode_value({"k": "tab\there"})  # json escapes it before COPY sees it


def test_an_empty_string_is_not_null() -> None:
    assert encode_value("") == ""
    assert encode_value(None) == "\\N"
    assert encode_rows([("", None)]) == "\t\\N\n"


def test_copy_statement_names_the_columns_explicitly() -> None:
    sql = copy_statement("comment")
    assert sql.startswith('COPY "comment" (')
    for col in COPY_COLUMNS["comment"]:
        assert f'"{col}"' in sql
    assert sql.endswith("FROM STDIN WITH (FORMAT text)")


class FakeIndices:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    def put_mapping(self, **kw: Any) -> None:
        self.calls.append(("put_mapping", kw))

    def get_settings(self, index: str) -> dict[str, Any]:
        return {
            "concrete-1": {
                "settings": {"index": {"refresh_interval": "5s", "number_of_replicas": "2"}}
            }
        }

    def put_settings(self, **kw: Any) -> None:
        self.calls.append(("put_settings", kw["body"]["index"]))

    def refresh(self, **kw: Any) -> None:
        self.calls.append(("refresh", kw["index"]))


class FakeClient:
    def __init__(self) -> None:
        self.indices = FakeIndices()


def test_the_writer_suspends_then_restores_refresh_and_replicas_to_the_values_it_read() -> None:
    client = FakeClient()
    w = writers_os.OsWriter(client, "alias")
    w.prepare()
    w.restore()
    puts = [c for c in client.indices.calls if c[0] == "put_settings"]
    assert puts[0][1] == {"refresh_interval": "-1", "number_of_replicas": 0}
    assert puts[1][1] == {"refresh_interval": "5s", "number_of_replicas": "2"}
    assert client.indices.calls[-1] == ("refresh", "alias")
    mapping = client.indices.calls[0][1]["body"]["properties"]
    assert mapping == {"loadtest_dataset": {"type": "keyword"}}


def test_bulk_actions_carry_the_document_id_and_index(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []

    def fake_bulk(client: Any, actions: Any, **kw: Any) -> tuple[int, list[Any]]:
        seen.extend(actions)
        assert kw["max_chunk_bytes"] <= 10 * 1024 * 1024  # 5 to 10 MB requests
        return len(seen), []

    monkeypatch.setattr(writers_os.helpers, "bulk", fake_bulk)
    w = writers_os.OsWriter(FakeClient(), "alias")
    assert w.write([("f_0", {"a": 1}), ("f_1", {"a": 2})]) == 2
    assert seen[0] == {"_op_type": "index", "_index": "alias", "_id": "f_0", "_source": {"a": 1}}


def test_the_router_sends_each_tenant_to_its_alias_and_stamps_its_space(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    routes = {None: ("alias-personal", "space-a"), 7: ("alias-org", "space-b")}
    written: dict[str, list[Any]] = {}

    def fake_write(self: writers_os.OsWriter, docs: Any) -> int:
        written.setdefault(self.index, []).extend(docs)
        return len(docs)

    monkeypatch.setattr(writers_os.OsWriter, "write", fake_write)
    monkeypatch.setattr(writers_os.OsWriter, "prepare", lambda self: None)
    router = writers_os.OsRouter(FakeClient(), lambda org: routes[org])
    router.prepare()
    n = router.write([("a", {"x": 1}), ("b", {"organization_id": 7})])
    assert n == 2
    assert written["alias-personal"][0][1]["embedding_space"] == "space-a"
    assert written["alias-org"][0][1]["embedding_space"] == "space-b"


def test_the_stub_media_is_a_valid_one_second_silent_wav() -> None:
    with wave.open(io.BytesIO(media_objects.stub_wav())) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getnframes() / w.getframerate()) == (
            1,
            2,
            1.0,
        )


def test_rows_mode_stores_nothing_and_unknown_modes_are_refused() -> None:
    assert media_objects.materialize("rows", [{"storage_path": "x"}]) == 0
    with pytest.raises(ValueError, match="media mode"):
        media_objects.materialize("shared", [])
