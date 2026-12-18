"""Instance-wide search synonyms (#1076 SQ-L): the stored state, the rule file, the reload.

State is ONE DB-backed ``SystemSettings`` JSON value (``SEARCH_SYNONYMS_SETTING_KEY``), absent
meaning OFF with no rules. Applying a change is: validate, write the rule file the
``synonym_graph`` filter reads, ask OpenSearch to reload it with the Refresh Search Analyzer API
(``POST /_plugins/_refresh_search_analyzers/<index>``,
https://docs.opensearch.org/latest/im-plugin/refresh-analyzer/), and only then store the state.
There is no reindex and no index close; the analyzer is declared in ``synonym_analysis.py``.

One instance-wide list is all an index analyzer allows: per-tenant synonyms would need one
analyzer per tenant, so they are not offered.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from opensearchpy.exceptions import OpenSearchException
from sqlalchemy.orm import Session

from app.core.constants.search import SEARCH_SYNONYMS_DIR
from app.core.constants.search import SEARCH_SYNONYMS_FILE_NAME
from app.core.constants.search import SEARCH_SYNONYMS_SETTING_KEY
from app.services.search import chunk_index_topology as topology
from app.services.search.synonym_analysis import SYNONYM_SEARCH_ANALYZER
from app.services.search.synonym_analysis import synonyms_supported
from app.services.search.synonym_rules import render_rule_file
from app.services.search.synonym_rules import validate_rules
from app.services.system.system_settings_service import get_setting
from app.services.system.system_settings_service import set_setting

logger = logging.getLogger(__name__)

KEY_UNSUPPORTED = "search.synonyms.unsupported"
KEY_FILE_UNAVAILABLE = "search.synonyms.file_unavailable"
KEY_NEEDS_REBUILD = "search.synonyms.needs_rebuild"
KEY_REFRESH_FAILED = "search.synonyms.refresh_failed"


class SynonymsUnavailableError(RuntimeError):
    """The change could not be applied; ``code`` is a translation key the UI renders."""

    def __init__(self, code: str, detail: str = "") -> None:
        """Carry the stable ``code`` and an optional ``detail``."""
        super().__init__(f"{code} {detail}".strip())
        self.code = code


@dataclass(frozen=True)
class SynonymState:
    """What the admin saved: the switch and the rules (already validated)."""

    enabled: bool = False
    rules: tuple[str, ...] = ()

    @property
    def active(self) -> bool:
        """Whether queries should use ``content.syn`` at all."""
        return self.enabled and bool(self.rules)


def _parse_state(raw: str | None) -> SynonymState:
    if not raw:
        return SynonymState()
    try:
        value = json.loads(raw)
        rules = value["rules"]
        if not isinstance(rules, list) or not all(isinstance(r, str) for r in rules):
            raise TypeError("rules must be a list of strings")
        return SynonymState(enabled=value["enabled"] is True, rules=tuple(rules))
    except (ValueError, KeyError, TypeError):
        # An unreadable value reads as OFF: synonyms are an optional recall boost, and
        # querying with rules nobody can see would be the worse failure.
        logger.warning("Ignoring an unreadable %s setting", SEARCH_SYNONYMS_SETTING_KEY)
        return SynonymState()


def load_state(db: Session) -> SynonymState:
    """The saved state (OFF, no rules, when nothing is saved)."""
    return _parse_state(get_setting(db, SEARCH_SYNONYMS_SETTING_KEY))


def _rule_file(directory: Path | None) -> Path:
    return (directory or Path(SEARCH_SYNONYMS_DIR)) / SEARCH_SYNONYMS_FILE_NAME


def _write_atomically(target: Path, text: str) -> None:
    """Replace ``target`` in one rename, so OpenSearch never reads a half-written file."""
    if not target.parent.is_dir():
        raise SynonymsUnavailableError(KEY_FILE_UNAVAILABLE, str(target.parent))
    try:
        fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".ot_syn_", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
            Path(tmp_name).chmod(0o644)
            Path(tmp_name).replace(target)
        except BaseException:
            with contextlib.suppress(OSError):
                Path(tmp_name).unlink()
            raise
    except OSError as exc:
        raise SynonymsUnavailableError(KEY_FILE_UNAVAILABLE, str(exc)) from exc


def ensure_synonym_file(directory: Path | None = None) -> None:
    """Create the rule file with only the placeholder rule when it is missing.

    The chunk index cannot be created while ``synonyms_path`` names a file OpenSearch cannot
    read, so index creation calls this first. A process without the shared directory (a worker
    that never mounts it) skips quietly: the file already exists from the process that does.
    """
    if not synonyms_supported():
        return
    target = _rule_file(directory)
    if target.exists() or not target.parent.is_dir():
        return
    try:
        _write_atomically(target, render_rule_file(enabled=False, rules=()))
    except SynonymsUnavailableError:
        logger.warning("Could not create %s; creating the chunk index may fail", target)


def refresh_search_analyzers(client: Any, index: str | None = None) -> None:
    """Reload the rule file into ``index``'s synonym analyzer (default: every space's live index).

    The rule file is instance-wide, so every vector space's live chunk index reloads it.

    Raises:
        SynonymsUnavailableError: no live index, the reload failed, or a live index has no
            synonym analyzer yet (it predates the mapping bundle and needs the copy rebuild).
    """
    if client is None:
        raise SynonymsUnavailableError(KEY_REFRESH_FAILED, "OpenSearch client unavailable")
    try:
        targets = (index,) if index else topology.live_indices(client)
    except OpenSearchException as exc:
        raise SynonymsUnavailableError(KEY_REFRESH_FAILED, str(exc)) from exc
    if not targets:
        raise SynonymsUnavailableError(KEY_REFRESH_FAILED, "no single live chunk index")
    for target in targets:
        _refresh_one(client, target)


def _refresh_one(client: Any, target: str) -> None:
    try:
        response = client.transport.perform_request(
            "POST", f"/_plugins/_refresh_search_analyzers/{target}"
        )
    except OpenSearchException as exc:
        raise SynonymsUnavailableError(KEY_REFRESH_FAILED, str(exc)) from exc
    if (response.get("_shards") or {}).get("failed"):
        raise SynonymsUnavailableError(KEY_REFRESH_FAILED, json.dumps(response.get("_shards")))
    refreshed = {
        name
        for detail in response.get("successful_refresh_details") or []
        for name in detail.get("refreshed_analyzers") or []
    }
    if SYNONYM_SEARCH_ANALYZER not in refreshed:
        raise SynonymsUnavailableError(KEY_NEEDS_REBUILD, target)
    # The shard request cache keys on the index reader, which an analyzer reload does not
    # change, so a cached `size: 0` request (a count, the facets) kept answering with the old
    # rules until the next write refreshed the index. Measured on OpenSearch: a count for a
    # new synonym read 0 after the reload and 1 once this cache was cleared.
    try:
        client.indices.clear_cache(index=target, request=True)
    except OpenSearchException as exc:
        raise SynonymsUnavailableError(KEY_REFRESH_FAILED, str(exc)) from exc


def apply_state(
    client: Any,
    *,
    enabled: bool,
    rules: Sequence[str],
    db: Session,
    directory: Path | None = None,
) -> SynonymState:
    """Validate, write the file, reload the analyzer, then save; undo the file on failure.

    Touches ``db`` (the request's session) only for the save at the end, so no transaction is
    open while the file is written and OpenSearch is called.

    Raises:
        SynonymRuleError: a rule the filter would misread, or too many rules.
        SynonymsUnavailableError: the deployment cannot do it, or the reload failed (the
            previous file is restored and nothing is saved).
    """
    if not synonyms_supported():
        raise SynonymsUnavailableError(KEY_UNSUPPORTED)
    state = SynonymState(enabled=enabled, rules=tuple(validate_rules(rules)))
    target = _rule_file(directory)
    previous = target.read_text(encoding="utf-8") if target.is_file() else None
    _write_atomically(target, render_rule_file(enabled=state.enabled, rules=state.rules))
    try:
        refresh_search_analyzers(client)
    except SynonymsUnavailableError:
        _write_atomically(target, previous or render_rule_file(enabled=False, rules=()))
        raise
    set_setting(
        db,
        SEARCH_SYNONYMS_SETTING_KEY,
        json.dumps({"enabled": state.enabled, "rules": list(state.rules)}),
        "Instance-wide search synonyms (enabled flag and Solr-format rules)",
    )
    return state
