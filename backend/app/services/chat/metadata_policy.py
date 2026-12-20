"""What ``chat_message.msg_metadata`` keeps once its answer is withdrawn or hidden (issue #1213).

``msg_metadata`` is diagnostics, but some of it is text derived from the recording or the
question: the speaker names a turn resolved, the speaker filter, the rewritten query, the plan's
sub-questions, and values nested inside count blocks (an aggregation's
``coverage.speaker_not_found`` is a real speaker name). A withdrawn answer, or one hidden by a
takedown, keeps only what :data:`SPEC` allows, at EVERY depth:

* an object is described by a mapping of its keys (a key ending in ``*`` matches a prefix, a bare
  ``"*"`` is the default for keys not named, and a key with no match is removed);
* ``N`` is a number, a boolean or null; anything else (a string, a list, an object) is removed;
* ``C`` is a vocabulary code the application writes, never text from the recording or the
  question: a scalar, or a list of scalars, may be a string.

So a key or a nested value nobody listed is removed, and text can only survive where a person
wrote down that the path holds a code. The same ``SPEC`` generates the SQL that rewrites the stored
row (:func:`safe_metadata_sql`) and the Python view (:func:`without_derived_text`); a test runs a
case table through both. No FastAPI or database import.
"""

from __future__ import annotations

from typing import Any

N = "number"
C = "code"

SPEC: dict[str, Any] = {
    "aggregation": {"shape": C, "mechanism": C, "coverage": {"*": N}, "*": N},
    "overview": {"reducer": C, "*": N},
    "recurrence": {"shape": C, "declined_languages": C, "*": N},
    "route": {
        "intent": C,
        "tiers": C,
        "signals": C,
        "source": C,
        "temporal": {"relative": C, "*": N},
        "*": N,
    },
    "timings_ms": {"*": N},
    "leg_timings_ms": {"*": N},
    "output_redaction": {"*": N},
    "error_code": C,
    "files_searched": C,
    "legs_failed": C,
    "evidence_blocks_dropped": C,
    "map_source": C,
    "map_leg": C,
    "map_*": N,
    "chunks_*": N,
    "budget_chars": N,
    "cache_hit": N,
    "chunk_leg_reduced_to": N,
    "context_dropped": N,
    "context_window": N,
    "digest_retrieval_failed": N,
    "digests_retrieved": N,
    "leg_count": N,
    "llm_calls": N,
    "reranked": N,
    "retrieval_failed": N,
    "retrieved": N,
    "scope_files_dropped": N,
    "subquestion_legs_with_evidence": N,
}

_DROP = object()
_SCALARS = (bool, int, float, type(None))


def _spec_for(spec: dict[str, Any], key: str) -> Any:
    """The rule for ``key``: exact name, else the longest ``prefix*``, else ``*``, else ``_DROP``."""
    if key in spec:
        return spec[key]
    prefixes = sorted((k for k in spec if k.endswith("*") and k != "*"), key=len, reverse=True)
    for pattern in prefixes:
        if key.startswith(pattern[:-1]):
            return spec[pattern]
    return spec.get("*", _DROP)


def _keep(value: Any, rule: Any) -> Any:
    if rule is _DROP:
        return _DROP
    if rule == N:
        return value if isinstance(value, _SCALARS) else _DROP
    if rule == C:
        if isinstance(value, (*_SCALARS, str)):
            return value
        ok = isinstance(value, list) and all(isinstance(v, (*_SCALARS, str)) for v in value)
        return value if ok else _DROP
    if not isinstance(value, dict):
        return _DROP
    kept = {k: _keep(v, _spec_for(rule, k)) for k, v in value.items()}
    return {k: v for k, v in kept.items() if v is not _DROP}


def without_derived_text(msg_metadata: Any) -> Any:
    """A copy of ``msg_metadata`` cut down to what :data:`SPEC` allows, at every depth.

    Anything that is not an object (``None``, or the JSON ``null`` an ORM ``None`` is stored as)
    is returned as it is. The stored dict is never changed.
    """
    if not isinstance(msg_metadata, dict):
        return msg_metadata
    return _keep(msg_metadata, SPEC)


# --- the same rules as SQL ----------------------------------------------------------------------
#
# The statement text is assembled from these templates by substituting ``@NAME@`` markers; every
# substituted piece is a constant of this module or a key of ``SPEC``, never input.

_NUMBER_SQL = "CASE WHEN jsonb_typeof(@V@) IN ('number', 'boolean', 'null') THEN @V@ END"
_CODE_SQL = (
    "CASE WHEN jsonb_typeof(@V@) IN ('number', 'boolean', 'null', 'string') THEN @V@ "
    "WHEN jsonb_typeof(@V@) = 'array' AND NOT jsonb_path_exists(@V@, "
    '\'$[*] ? (@.type() == "object" || @.type() == "array")\') THEN @V@ END'
)
_OBJECT_VALUE_SQL = "CASE WHEN jsonb_typeof(@V@) = 'object' THEN @OBJECT@ END"
_OBJECT_SQL = (
    "(SELECT COALESCE(jsonb_object_agg(@T@.k, @T@.v), '{}'::jsonb) FROM ("
    "SELECT @E@.key AS k, @CASE@ AS v FROM jsonb_each(@V@) AS @E@) AS @T@ WHERE @T@.v IS NOT NULL)"
)


def _fill(template: str, **parts: str) -> str:
    for name, text in parts.items():
        template = template.replace(f"@{name.upper()}@", text)
    return template


def _quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _like(prefix: str) -> str:
    return _quote(prefix.replace("\\", "\\\\").replace("_", "\\_").replace("%", "\\%") + "%")


def _sql_value(value: str, rule: Any, depth: int) -> str:
    if rule == N:
        return _fill(_NUMBER_SQL, v=value)
    if rule == C:
        return _fill(_CODE_SQL, v=value)
    return _fill(_OBJECT_VALUE_SQL, v=value, object=_sql_object(value, rule, depth + 1))


def _sql_object(value: str, spec: dict[str, Any], depth: int) -> str:
    e = f"e{depth}"
    element = f"{e}.value"
    branches = [
        "WHEN " + e + ".key = " + _quote(k) + " THEN " + _sql_value(element, r, depth)
        for k, r in spec.items()
        if not k.endswith("*")
    ]
    prefixes = sorted((k for k in spec if k.endswith("*") and k != "*"), key=len, reverse=True)
    branches += [
        "WHEN " + e + ".key LIKE " + _like(k[:-1]) + " THEN " + _sql_value(element, spec[k], depth)
        for k in prefixes
    ]
    otherwise = _sql_value(element, spec["*"], depth) if "*" in spec else "NULL"
    case = ("CASE " + " ".join(branches) + " ELSE " + otherwise + " END") if branches else otherwise
    return _fill(_OBJECT_SQL, t=f"t{depth}", e=e, case=case, v=value)


def safe_metadata_sql(column: str) -> str:
    """A SQL expression cutting jsonb ``column`` to :data:`SPEC`; a non-object is left as it is.

    ``column`` is a code identifier, never input.
    """
    cut = _sql_object(column, SPEC, 0)
    return (
        "CASE WHEN jsonb_typeof(" + column + ") = 'object' THEN " + cut + " ELSE " + column + " END"
    )
