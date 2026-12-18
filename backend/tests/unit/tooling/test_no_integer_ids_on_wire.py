"""No integer key reaches the wire: integer keys inside, public UUIDs outside (BE-10, R12).

Reads ``backend/openapi.json`` (text only, never ``app.main``) and fails on a path or query
parameter, or a schema property anywhere in the document, that is named ``id`` or ends in
``_id`` and is typed ``integer`` (directly or as one arm of ``anyOf``/``oneOf``). An integer
primary key on the wire is enumerable and couples clients to storage; every table the API
exposes has a ``uuid`` column for that job.

An entry in ``EXEMPT`` names a site that is an integer but not a key, with the reason.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[4]
SNAPSHOT = REPO_ROOT / "backend" / "openapi.json"
_ID_NAME = re.compile(r"^(id|.+_id)$")

EXEMPT: dict[str, str] = {
    "schema Citation.id": (
        "an ordinal citation number (the [n] in the answer text), not a row key; the chat SSE "
        "frames are a frozen contract (ruling K13)"
    ),
}


def _is_integer(schema: Any) -> bool:
    if not isinstance(schema, dict):
        return False
    if schema.get("type") == "integer":
        return True
    return any(_is_integer(arm) for key in ("anyOf", "oneOf") for arm in schema.get(key, []))


def _schema_sites(label: str, schema: Any) -> Iterator[str]:
    """Every integer ``id``/``*_id`` property under ``schema``, nested objects and arrays too."""
    if isinstance(schema, dict):
        for name, prop in (schema.get("properties") or {}).items():
            if _ID_NAME.match(name) and _is_integer(prop):
                yield f"{label}.{name}"
            yield from _schema_sites(f"{label}.{name}", prop)
        for key in ("items", "additionalProperties"):
            yield from _schema_sites(label, schema.get(key))
        for key in ("anyOf", "oneOf", "allOf"):
            for arm in schema.get(key, []):
                yield from _schema_sites(label, arm)


def integer_id_sites(doc: dict[str, Any]) -> list[str]:
    """Every integer id parameter and property of an OpenAPI document."""
    sites: list[str] = []
    for path, ops in doc.get("paths", {}).items():
        for method, op in ops.items():
            if not isinstance(op, dict):
                continue
            where = f"{method.upper()} {path}"
            for param in op.get("parameters", []):
                if _ID_NAME.match(param.get("name", "")) and _is_integer(param.get("schema")):
                    sites.append(f"param {where} {param['in']}:{param['name']}")
            for status, response in (op.get("responses") or {}).items():
                for media in (response.get("content") or {}).values():
                    sites.extend(_schema_sites(f"response {where} {status}", media.get("schema")))
            for media in ((op.get("requestBody") or {}).get("content") or {}).values():
                sites.extend(_schema_sites(f"body {where}", media.get("schema")))
    for name, schema in doc.get("components", {}).get("schemas", {}).items():
        sites.extend(_schema_sites(f"schema {name}", schema))
    return sites


def test_detector_flags_integer_ids_and_passes_uuids() -> None:
    doc = {
        "paths": {
            "/x/{term_id}": {
                "put": {
                    "parameters": [
                        {"name": "term_id", "in": "path", "schema": {"type": "integer"}},
                        {"name": "term_uuid", "in": "query", "schema": {"type": "string"}},
                        {
                            "name": "user_id",
                            "in": "query",
                            "schema": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
                        },
                        {"name": "limit", "in": "query", "schema": {"type": "integer"}},
                    ]
                }
            }
        },
        "components": {
            "schemas": {
                "A": {
                    "properties": {
                        "id": {"type": "integer"},
                        "uuid": {"type": "string"},
                        "rows": {
                            "type": "array",
                            "items": {"properties": {"file_id": {"type": "integer"}}},
                        },
                        "file_id": {"type": "string"},
                    }
                }
            }
        },
    }
    assert integer_id_sites(doc) == [
        "param PUT /x/{term_id} path:term_id",
        "param PUT /x/{term_id} query:user_id",
        "schema A.id",
        "schema A.rows.file_id",
    ]


def test_no_integer_ids_in_the_contract() -> None:
    doc = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    offenders = [site for site in integer_id_sites(doc) if site not in EXEMPT]
    assert offenders == [], (
        "integer keys on the wire (use the row's uuid, or add a reasoned EXEMPT entry for a "
        "number that is not a key):\n  " + "\n  ".join(offenders)
    )


def test_every_exemption_still_matches_a_site() -> None:
    doc = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    stale = sorted(set(EXEMPT) - set(integer_id_sites(doc)))
    assert stale == [], f"exemptions that match no site any more: {stale}"
