"""An in-memory OpenSearch bulk endpoint for the audit delivery tests.

Serialises like the real client (``streaming_bulk`` asks ``client.transport.serializer``) and
answers like OpenSearch: ``create`` of an existing id is a 409 item, a down cluster raises.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

from opensearchpy.serializer import JSONSerializer


class FakeBulkOpenSearch:
    """Documents keyed by (index, id); ``item_status`` forces a per-id answer."""

    def __init__(self) -> None:
        self.docs: dict[tuple[str, str], dict[str, Any]] = {}
        self.bulk_calls = 0
        self.failure: Exception | None = None
        self.item_status: dict[str, int] = {}
        self.transport = SimpleNamespace(serializer=JSONSerializer())
        self.indices = SimpleNamespace(
            exists=lambda index: True, create=lambda **kw: None, put_mapping=lambda **kw: None
        )

    def bulk(self, *, body: str, **kw: Any) -> dict[str, Any]:
        self.bulk_calls += 1
        if self.failure is not None:
            raise self.failure
        lines = [json.loads(line) for line in body.strip().split("\n")]
        items: list[dict[str, Any]] = []
        for action, source in zip(lines[::2], lines[1::2], strict=True):
            ((op, meta),) = action.items()
            key = (meta["_index"], meta["_id"])
            status = self.item_status.get(meta["_id"])
            if status is None:
                status = 409 if op == "create" and key in self.docs else 201
            if status == 201:
                self.docs[key] = source
                items.append({op: {"_id": meta["_id"], "status": 201}})
            else:
                items.append({op: {"_id": meta["_id"], "status": status, "error": {"type": "x"}}})
        return {
            "errors": any(next(iter(i.values()))["status"] >= 300 for i in items),
            "items": items,
        }
