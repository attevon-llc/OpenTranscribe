"""The public contract carries no speaker-count input (lane SPKN).

Diarization finds any number of speakers by itself, so no schema property, query, header,
form or path parameter may name a speaker count, a range, a hint or the prompt behaviour
that existed only to ask for one. The walk covers the whole generated OpenAPI document, so
a field re-added on any route or model fails here without anyone listing it.
"""

from __future__ import annotations

from functools import cache
from typing import Any

import pytest

pytestmark = [pytest.mark.unit]

REMOVED_NAMES = frozenset(
    {
        "min_speakers",
        "max_speakers",
        "num_speakers",
        "speaker_prompt_behavior",
        "valid_speaker_prompt_behaviors",
        "speaker_count_hints",
        "speaker_hints",
    }
)
# Below these the walk would be inspecting a stub, not the application.
MIN_SCHEMAS = 250
MIN_PARAMETERS = 100
# `num_speakers` is still an OUTPUT on these result models (the detected count); an input
# can never be a property of a request body, so only response-shaped schemas may carry it.
DETECTED_COUNT_OUTPUTS = frozenset({"num_speakers"})


@cache
def _document() -> dict[str, Any]:
    from app.main import app

    return app.openapi()


def _parameters(document: dict[str, Any]) -> list[tuple[str, str]]:
    found = []
    for path, item in document["paths"].items():
        for method, operation in item.items():
            if not isinstance(operation, dict):
                continue
            for parameter in operation.get("parameters", []):
                found.append((f"{method.upper()} {path}", parameter["name"]))
    return found


def _is_request_schema(name: str, document: dict[str, Any]) -> bool:
    """True when some operation takes this schema as a request body (directly)."""
    ref = f"#/components/schemas/{name}"
    for item in document["paths"].values():
        for operation in item.values():
            if not isinstance(operation, dict):
                continue
            content = operation.get("requestBody", {}).get("content", {})
            if any(ref in str(media.get("schema", {})) for media in content.values()):
                return True
    return False


def test_the_walk_is_not_vacuous() -> None:
    document = _document()
    assert len(document["components"]["schemas"]) >= MIN_SCHEMAS
    assert len(_parameters(document)) >= MIN_PARAMETERS


def test_no_parameter_is_named_after_a_removed_input() -> None:
    offenders = [
        (route, name)
        for route, name in _parameters(_document())
        if name.lower().replace("-", "_") in REMOVED_NAMES
        or name.lower() in {"x-min-speakers", "x-max-speakers", "x-num-speakers"}
    ]
    assert offenders == []


def test_no_schema_property_is_named_after_a_removed_input() -> None:
    document = _document()
    offenders = []
    for schema_name, schema in document["components"]["schemas"].items():
        for prop in schema.get("properties", {}):
            if prop not in REMOVED_NAMES:
                continue
            if prop in DETECTED_COUNT_OUTPUTS and not _is_request_schema(schema_name, document):
                continue
            offenders.append((schema_name, prop))
    assert offenders == []


def test_no_request_body_accepts_a_speaker_count() -> None:
    document = _document()
    request_schemas = [
        name for name in document["components"]["schemas"] if _is_request_schema(name, document)
    ]
    assert len(request_schemas) > 100
    carrying = [
        name
        for name in request_schemas
        if REMOVED_NAMES & set(document["components"]["schemas"][name].get("properties", {}))
    ]
    assert carrying == []
