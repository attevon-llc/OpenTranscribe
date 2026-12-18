"""The rule that writes ``inventory/move-map.tests.tsv`` (TST-8, L4 and L5 of the layout standard).

One row per tracked path under ``backend/tests``. A loose unit test goes to the folder of the
application code it imports most: the domain BE-6 gives that module (``move-map.backend.tsv``
and ``move-map.tasks.tsv``), or, for code outside the three domain layers, the layer's own name
(``core``, ``db``, ``auth`` ...), so the test folders mirror the final packages. A test that
imports nothing from ``app`` is a test of repo tooling. A helper follows its users. A loose file
at the top of ``backend/tests`` goes into its tier.

A row the move tool has applied (new path tracked, old path gone) is returned as it is, with
status ``applied``; ``--write`` after the moves only adds keep rows for files added since.

Run it to rewrite the ledger after a test file is added or its imports change::

    backend/venv/bin/python backend/tests/unit/tooling/_tests_move_rule.py --write
"""

from __future__ import annotations

import ast
import csv
import functools
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
INVENTORY = REPO_ROOT / "docs/design/repo-hardening/inventory"
LEDGER = INVENTORY / "move-map.tests.tsv"
APP_LEDGERS = ("move-map.backend.tsv", "move-map.tasks.tsv")
TESTS = "backend/tests"
UNIT = "backend/tests/unit"
HEADER = (
    "old_path",
    "new_path",
    "action",
    "work_item",
    "contract_row",
    "self_paths",
    "status",
    "reason",
)

#: What may stay loose (the same set as ``TESTS_LOOSE_ALLOWED`` of ``check_layout.py``).
STAYS = frozenset({"conftest.py", "__init__.py", "CLAUDE.md", "README.md"})
#: ``backend/app/<entry>`` outside the domain layers -> the unit folder that mirrors it.
LAYER_FOLDER = {
    "api": "api",
    "auth": "auth",
    "core": "core",
    "db": "db",
    "engine_client": "engine_client",
    "initial_data": "startup",
    "internal_rpc": "internal_rpc",
    "legal": "privacy",
    "main": "startup",
    "middleware": "middleware",
    "models": "models",
    "privacy_templates": "privacy",
    "schemas": "schemas",
    "scripts": "scripts",
    "startup": "startup",
    "transcription": "transcription",
    "utils": "utils",
}
#: Imported by most tests as setup, so they decide only when nothing else is imported.
SETUP_LAYERS = (frozenset({"core"}), frozenset({"models", "schemas"}))
#: Tiers a loose helper may join when one tier alone uses it (L4 rule 2).
TIER_FOLDERS = frozenset({"api", "integration", "e2e", "eval"})
#: Placed by hand: the rule has no import to read. path -> (target, reason).
BY_HAND = {
    "backend/tests/notes/AUTH_TEST_SETUP.md": (
        "backend/tests/notes/AUTH_TEST_SETUP.md",
        "by hand: a guide for the auth suites; notes/ holds the test guides",
    ),
    "backend/tests/parity/audit-allowlist.txt": (
        "backend/tests/parity/audit-allowlist.txt",
        "by hand: the allowlist of scripts/guards/audit-tests.py; parity/ holds the test-integrity "
        "records; the tool's default path moves with it",
    ),
    # The 84 ties ruled by TST-8 s2: a test lives with the code whose behaviour it asserts.
    "backend/tests/unit/files/test_cleanup_failure_visibility.py": (
        "backend/tests/unit/files/test_cleanup_failure_visibility.py",
        "by hand: subject tasks.files.cleanup; access.uuid_helpers is a helper",
    ),
    "backend/tests/unit/search/test_collection_access_reindex_task.py": (
        "backend/tests/unit/search/test_collection_access_reindex_task.py",
        "by hand: subject tasks.search.search_file_field_tasks.update_file_access_index_for_collection",
    ),
    "backend/tests/unit/media_collections/test_collection_permission_ranks_plan.py": (
        "backend/tests/unit/media_collections/test_collection_permission_ranks_plan.py",
        "by hand: collection_permission_ranks is in services.media_collections.collection_visibility",
    ),
    "backend/tests/unit/media_collections/test_collection_query_plans.py": (
        "backend/tests/unit/media_collections/test_collection_query_plans.py",
        "by hand: the collection routes' statements",
    ),
    "backend/tests/unit/core/test_constants_single_home.py": (
        "backend/tests/unit/core/test_constants_single_home.py",
        "by hand: subject app.core.constants, pipeline_constants; the three only re-export",
    ),
    "backend/tests/unit/scripts/test_demo_seed_import_count.py": (
        "backend/tests/unit/scripts/test_demo_seed_import_count.py",
        "by hand: subject app.scripts.demo_seed",
    ),
    "backend/tests/unit/transcript_document/test_document_export_side_effect_failures.py": (
        "backend/tests/unit/transcript_document/test_document_export_side_effect_failures.py",
        "by hand: subject tasks.transcript_document.transcript_document",
    ),
    "backend/tests/unit/search/test_engine_settings_and_index_health_outages.py": (
        "backend/tests/unit/search/test_engine_settings_and_index_health_outages.py",
        "by hand: subject api.endpoints.search.search_index_health",
    ),
    "backend/tests/unit/transcription/test_error_category_wire_separation.py": (
        "backend/tests/unit/transcription/test_error_category_wire_separation.py",
        "by hand: subject services.transcription.error_categorization_service",
    ),
    "backend/tests/unit/privacy/test_file_erasure_plane_verification.py": (
        "backend/tests/unit/privacy/test_file_erasure_plane_verification.py",
        "by hand: subject services.privacy.opensearch_erasure",
    ),
    "backend/tests/unit/transcription/test_finalize_stage_timer.py": (
        "backend/tests/unit/transcription/test_finalize_stage_timer.py",
        "by hand: subject tasks.transcription.finalize",
    ),
    "backend/tests/unit/transcription/test_garbage_cleanup_user_setting.py": (
        "backend/tests/unit/transcription/test_garbage_cleanup_user_setting.py",
        "by hand: subject tasks.transcription.finalize.apply_garbage_cleanup",
    ),
    "backend/tests/unit/core/test_inert_checker.py": (
        "backend/tests/unit/core/test_inert_checker.py",
        "by hand: the checker's parts are core.inert, core.inert_reach, core.celery_beat (the rule skips core as a setup layer)",
    ),
    "backend/tests/unit/api/test_l2_gf_error_handlers.py": (
        "backend/tests/unit/api/test_l2_gf_error_handlers.py",
        "by hand: subject app.api.error_handlers.ErrorHandler",
    ),
    "backend/tests/unit/utils/test_language_normalization.py": (
        "backend/tests/unit/utils/test_language_normalization.py",
        "by hand: subject app.utils.language.normalize_language",
    ),
    "backend/tests/unit/engine_client/test_lexical_engine_callers.py": (
        "backend/tests/unit/engine_client/test_lexical_engine_callers.py",
        "by hand: subject app.engine_client.text and its three callers",
    ),
    "backend/tests/unit/db/test_list_indexes_specs.py": (
        "backend/tests/unit/db/test_list_indexes_specs.py",
        "by hand: subject app.db.list_indexes, lookup_indexes",
    ),
    "backend/tests/unit/internal_rpc/test_live_session_ended_handler.py": (
        "backend/tests/unit/internal_rpc/test_live_session_ended_handler.py",
        "by hand: subject internal_rpc.live_control.handle_session_ended (a new folder)",
    ),
    "backend/tests/unit/files/test_media_delivery_handler_wiring.py": (
        "backend/tests/unit/files/test_media_delivery_handler_wiring.py",
        "by hand: same module as 29",
    ),
    "backend/tests/unit/takedown/test_media_revocation_copies_and_ordering.py": (
        "backend/tests/unit/takedown/test_media_revocation_copies_and_ordering.py",
        "by hand: subject services.takedown.media_revocation",
    ),
    "backend/tests/unit/transcription/test_pipeline_docs_tables.py": (
        "backend/tests/unit/transcription/test_pipeline_docs_tables.py",
        "by hand: the tables are generated from services.transcription.pipeline_plan",
    ),
    "backend/tests/unit/transcription/test_preprocess_engine_reads_the_object.py": (
        "backend/tests/unit/transcription/test_preprocess_engine_reads_the_object.py",
        "by hand: subject tasks.transcription.preprocess",
    ),
    "backend/tests/unit/privacy/test_processing_gate_coverage.py": (
        "backend/tests/unit/privacy/test_processing_gate_coverage.py",
        "by hand: the gate is app/legal/processing_gate.py (layer legal is folder privacy), beside test_processing_gate.py",
    ),
    "backend/tests/unit/privacy/test_processing_gate_task_backstops.py": (
        "backend/tests/unit/privacy/test_processing_gate_task_backstops.py",
        "by hand: same gate",
    ),
    "backend/tests/unit/speakers/test_profile_embedding_clear_uses_uuid.py": (
        "backend/tests/unit/speakers/test_profile_embedding_clear_uses_uuid.py",
        "by hand: subject services.speakers.profile_embedding_service",
    ),
    "backend/tests/unit/clustering/test_recluster_clear_defers_erasure.py": (
        "backend/tests/unit/clustering/test_recluster_clear_defers_erasure.py",
        "by hand: subject services.clustering.recluster, with the four other recluster tests",
    ),
    "backend/tests/unit/storage/test_recovery_handlers_visible_failures.py": (
        "backend/tests/unit/storage/test_recovery_handlers_visible_failures.py",
        "by hand: the handlers are tasks.storage.recovery_tasks; OpenSearch is the dependency made to fail",
    ),
    "backend/tests/unit/speakers/test_remove_embedding_callers_honour_result.py": (
        "backend/tests/unit/speakers/test_remove_embedding_callers_honour_result.py",
        "by hand: the callers are the subject",
    ),
    "backend/tests/unit/search/test_rename_handlers_visible_failures.py": (
        "backend/tests/unit/search/test_rename_handlers_visible_failures.py",
        "by hand: subject tasks.search.rename_propagation_task",
    ),
    "backend/tests/unit/db/test_request_paths_use_one_session.py": (
        "backend/tests/unit/db/test_request_paths_use_one_session.py",
        "by hand: subject: one database session per request",
    ),
    "backend/tests/unit/system/test_scheduled_job_settings_characterization.py": (
        "backend/tests/unit/system/test_scheduled_job_settings_characterization.py",
        "by hand: the shared plumbing is services.system.system_settings_service",
    ),
    "backend/tests/unit/search/test_semantic_fallback.py": (
        "backend/tests/unit/search/test_semantic_fallback.py",
        "by hand: search degrades to BM25",
    ),
    "backend/tests/unit/opensearch_service/test_speaker_index_v5_mapping.py": (
        "backend/tests/unit/opensearch_service/test_speaker_index_v5_mapping.py",
        "by hand: subject services.opensearch_service.indices",
    ),
    "backend/tests/unit/utils/test_ssrf_connection_pinning.py": (
        "backend/tests/unit/utils/test_ssrf_connection_pinning.py",
        "by hand: subject app.utils.url_validation",
    ),
    "backend/tests/unit/startup/test_startup_preserves_live_locks.py": (
        "backend/tests/unit/startup/test_startup_preserves_live_locks.py",
        "by hand: subject app.startup.maintenance._clear_stale_task_state",
    ),
    "backend/tests/unit/media/test_temp_audio_exists_outage.py": (
        "backend/tests/unit/media/test_temp_audio_exists_outage.py",
        "by hand: subject services.media.temp_audio_probe.temp_audio_exists",
    ),
    "backend/tests/unit/summaries/test_topic_extraction_factory_settings_outage.py": (
        "backend/tests/unit/summaries/test_topic_extraction_factory_settings_outage.py",
        "by hand: TopicExtractionService is in services.summaries",
    ),
    "backend/tests/unit/summaries/test_topic_extraction_parse_and_store.py": (
        "backend/tests/unit/summaries/test_topic_extraction_parse_and_store.py",
        "by hand: same",
    ),
    "backend/tests/unit/core/test_transcription_config_single_source.py": (
        "backend/tests/unit/core/test_transcription_config_single_source.py",
        "by hand: subject app.core.config.Settings (issue 1206)",
    ),
    "backend/tests/unit/core/test_transcription_env_knobs.py": (
        "backend/tests/unit/core/test_transcription_env_knobs.py",
        "by hand: subject app.core.env",
    ),
    "backend/tests/unit/db/test_trigram_indexes.py": (
        "backend/tests/unit/db/test_trigram_indexes.py",
        "by hand: subject app.db.trigram_indexes",
    ),
    "backend/tests/unit/utils/test_utils_outages_are_visible.py": (
        "backend/tests/unit/utils/test_utils_outages_are_visible.py",
        "by hand: subject app.utils",
    ),
    "backend/tests/unit/utils/test_uuid_parse_callers.py": (
        "backend/tests/unit/utils/test_uuid_parse_callers.py",
        "by hand: the shared core is app.utils.uuid_parse",
    ),
    "backend/tests/unit/db/test_v457_migration_consistency.py": (
        "backend/tests/unit/db/test_v457_migration_consistency.py",
        "by hand: migration consistency: 69 of its family are in db",
    ),
    "backend/tests/unit/privacy/test_voiceprint_erasure_event.py": (
        "backend/tests/unit/privacy/test_voiceprint_erasure_event.py",
        "by hand: subject services.privacy.gdpr_voiceprint_erasure",
    ),
    "backend/tests/unit/voiceprint_upgrade/test_vpu_reembed_gate.py": (
        "backend/tests/unit/voiceprint_upgrade/test_vpu_reembed_gate.py",
        "by hand: subject services.voiceprint_upgrade.reembed",
    ),
    "backend/tests/unit/tooling/test_import_contracts.py": (
        "backend/tests/unit/tooling/test_import_contracts.py",
        "by hand: tests the import-linter contracts of backend/pyproject.toml",
    ),
}

#: Loose and staying: L4 rule 2 exempts "the plugin modules pytest loads by name".
KEPT_PLUGINS = {
    "backend/tests/shard_manifest.py": "pytest loads it by name (-p tests.shard_manifest)",
    "backend/tests/app_plan.py": "imported by bare name (from app_plan import); it refuses a second module object (ruling T1)",
    "backend/tests/library_plan.py": "imported by bare name (from library_plan import); it refuses a second module object (ruling T1)",
    "backend/tests/plan_worlds.py": "imported by bare name (from plan_worlds import); it refuses a second module object (ruling T1)",
}

_DOMAIN_PATH = re.compile(r"backend/app/(?:services|api/endpoints|tasks)/([^/]+)/")
_DOMAIN_DOTTED = re.compile(r"app\.(?:services|api\.endpoints|tasks)\.(\w+)(?:\.|$)")
_DOTTED = re.compile(r"app(?:\.[A-Za-z_]\w*)+")
_IMPORT_LINE = re.compile(r"^\s*(?:import|from)\s+\w", re.M)
_APP_IMPORT_LINE = re.compile(r"^\s*(?:import|from)\s+app\b", re.M)
_QUOTED = re.compile(r"""["']([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+)["']""")
_SELF = re.compile(r"(?<![\w.])__file__")


def moved_in() -> frozenset[str]:
    """Paths another ledger file moves INTO the tree: that file's row covers them (L5 rule 1).

    ROOT-3 moved the root env example to ``backend/tests/.env.test.example``; a second row would
    name, as its old path, the new path of the root ledger's row, which the move tool refuses.
    """
    paths: set[str] = set()
    for ledger in sorted(INVENTORY.glob("move-map*.tsv")):
        if ledger != LEDGER:
            paths.update(row[1] for row in read_rows(ledger) if row[1] not in ("keep", "DELETE"))
    return frozenset(paths)


def tracked(tree: str = TESTS) -> list[str]:
    """Tracked paths under ``tree`` that no other ledger file's row already covers."""
    out = subprocess.run(
        ["git", "ls-files", "-z", "--", tree],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    covered = moved_in()
    return sorted(p for p in out.split("\0") if p and p not in covered)


def read_rows(path: Path) -> list[list[str]]:
    """Data rows of one ledger file, header dropped."""
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.reader(handle, delimiter="\t", quoting=csv.QUOTE_NONE))[1:]


def load_domains() -> frozenset[str]:
    """The one domain vocabulary (L1 rule 2)."""
    return frozenset(row[0] for row in read_rows(INVENTORY / "domains.tsv"))


def _home_of_path(path: str, domains: frozenset[str]) -> str | None:
    match = _DOMAIN_PATH.match(path)
    if match and match.group(1) in domains:
        return match.group(1)
    parts = path.split("/")
    entry = parts[2].removesuffix(".py") if len(parts) > 2 else ""
    return LAYER_FOLDER.get(entry)


def load_module_homes(domains: frozenset[str]) -> dict[str, str]:
    """Dotted module name (old and new) -> the unit folder of the package BE-6 leaves it in."""
    homes: dict[str, str] = {}
    for name in APP_LEDGERS:
        for row in read_rows(INVENTORY / name):
            old, new = row[0], row[1]
            if not old.endswith(".py"):
                continue
            final = new if new.startswith("backend/") else old
            home = _home_of_path(final, domains)
            if home is None:
                continue
            for path in {old, final}:
                dotted = path.removeprefix("backend/").removesuffix(".py").replace("/", ".")
                homes[dotted.removesuffix(".__init__")] = home
    return homes


class Homes:
    """Resolves an imported ``app`` name to the unit folder that mirrors its package."""

    def __init__(self, domains: frozenset[str], modules: dict[str, str]) -> None:
        self.domains = domains
        self.modules = modules

    def of(self, dotted: str) -> str | None:
        """Folder for ``dotted``, or None when it is not application code."""
        if dotted != "app" and not dotted.startswith("app."):
            return None
        name = dotted
        while name:
            if name in self.modules:
                return self.modules[name]
            name = name.rpartition(".")[0]
        match = _DOMAIN_DOTTED.match(dotted)
        if match and match.group(1) in self.domains:
            return match.group(1)
        parts = dotted.split(".")
        return LAYER_FOLDER.get(parts[1]) if len(parts) > 1 else None


@functools.lru_cache(maxsize=2)
def _tree(source: str) -> ast.Module:
    return ast.parse(source)


def imports_of(source: str) -> list[tuple[str, ...]]:
    """Every absolute import of a file, any depth, as the dotted names it could mean.

    ``from a.b import c`` gives ``("a.b.c", "a.b")``: ``c`` may be a module or a name in ``a.b``.
    Only statements are visited (an import is one), and a file with no import line is not
    parsed at all: that is what keeps 3,000 files fast.
    """
    found: list[tuple[str, ...]] = []
    stack: list[ast.AST] = list(_tree(source).body) if _IMPORT_LINE.search(source) else []
    while stack:
        node = stack.pop()
        if isinstance(node, ast.Import):
            found.extend((alias.name,) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.extend((f"{node.module}.{alias.name}", node.module) for alias in node.names)
        for field in ("body", "orelse", "finalbody"):
            stack.extend(getattr(node, field, ()))
        for block in (*getattr(node, "handlers", ()), *getattr(node, "cases", ())):
            stack.extend(block.body)
    return found


def app_imports(source: str, homes: Homes) -> Counter[str]:
    """Folders of the ``app`` names a file imports."""
    if not _APP_IMPORT_LINE.search(source):
        return Counter()
    return Counter(home for names in imports_of(source) if (home := homes.of(names[0])))


def app_strings(source: str, homes: Homes) -> Counter[str]:
    """Folders of the ``app`` names a file holds as whole strings (patch targets, dynamic imports)."""
    if '"app.' not in source and "'app." not in source:
        return Counter()
    strings = (
        node.value
        for node in ast.walk(_tree(source))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    )
    homes_named = (homes.of(text) for text in strings if _DOTTED.fullmatch(text))
    return Counter(home for home in homes_named if home)


def _pick(counts: Counter[str], source: str, stem: str, homes: Homes) -> tuple[str, str]:
    best = max(counts.values())
    tied = sorted(home for home, count in counts.items() if count == best)
    if len(tied) == 1:
        return tied[0], f"{tied[0]} x{best}"
    tie = f"tie {'='.join(tied)} x{best}"
    strings = app_strings(source, homes)
    top = max(strings[home] for home in tied)
    by_strings = [home for home in tied if strings[home] == top]
    if top and len(by_strings) == 1:
        return by_strings[0], f"{tie}, most patch targets"
    named = [home for home in by_strings if home.removesuffix("s") in stem]
    if named:
        return max(named, key=len), f"{tie}, named in the file name"
    return by_strings[0], f"{tie}, first by name"


def place(source: str, stem: str, homes: Homes) -> tuple[str, str]:
    """``(folder, reason)`` for one loose unit test: the code it imports most decides.

    A domain beats a mechanism layer, and the layers every test imports as setup (``core``,
    then ``models`` and ``schemas``) decide last. A file with no ``app`` import is placed by
    the ``app`` names it holds as strings, and with none of those it tests repo tooling.
    """
    for label, read in (("imports", app_imports), ("names only in strings", app_strings)):
        counts = read(source, homes)
        if not counts:
            continue
        tiers = [
            {h: c for h, c in counts.items() if h in homes.domains},
            {h: c for h, c in counts.items() if not any(h in s for s in SETUP_LAYERS)},
            *({h: c for h, c in counts.items() if h in layer} for layer in SETUP_LAYERS),
        ]
        chosen = next(Counter(tier) for tier in tiers if tier)
        folder, why = _pick(chosen, source, stem, homes)
        return folder, f"rule: {label} {why}"
    return "tooling", "rule: imports nothing from app"


def self_paths(source: str) -> tuple[str, str]:
    """``(mark, detail)`` for the lines by which a file finds others from its own location.

    ``parents`` and ``parent-chain`` are the two forms ``apply-move-map.py --self-paths``
    rewrites; ``dirname`` and ``indirect`` (``__file__`` kept in a name, the walk on a later
    line) are fixed by hand in the move commit.
    """
    if not _SELF.search(source):
        return "no", ""
    parent: dict[int, ast.AST] = {}
    hits: list[ast.AST] = []
    stack: list[ast.AST] = [_tree(source)]
    while stack:
        node = stack.pop()
        for child in ast.iter_child_nodes(node):
            parent[id(child)] = node
            stack.append(child)
        if isinstance(node, ast.Name) and node.id == "__file__":
            hits.append(node)
    kinds: Counter[str] = Counter()
    plain = False
    for top in hits:
        while isinstance(parent.get(id(top)), (ast.Attribute, ast.Subscript, ast.Call)):
            top = parent[id(top)]
        kind = _walk_kind(ast.get_source_segment(source, top) or "")
        if kind:
            kinds[kind] += 1
        else:
            plain = True
    if not kinds and plain and re.search(r"\.parents?\b|dirname\(", source):
        kinds["indirect"] = 1
    if not kinds:
        return "no", ""
    detail = ", ".join(f"{kind} x{count}" for kind, count in sorted(kinds.items()))
    return "yes:" + "+".join(sorted(kinds)), detail


def _walk_kind(segment: str) -> str:
    start = _SELF.search(segment)
    if not start:
        return ""
    if re.search(r"\.parents\s*\[", segment[start.end() :]):
        return "parents"
    if re.search(r"\.parent\b", segment[start.end() :]):
        return "parent-chain"
    return "dirname" if "dirname(" in segment[: start.start()] else ""


def imported_names(source: str) -> set[str]:
    """Every dotted name a file imports, plus quoted dotted names (plugins, ``import_module``)."""
    return {name for names in imports_of(source) for name in names} | set(_QUOTED.findall(source))


def _users(path: str, sources: dict[str, str], names: dict[str, set[str]]) -> list[str]:
    """The files that import the helper at ``path`` (or name it, for a data file)."""
    file_name = path.rsplit("/", 1)[-1]
    if not file_name.endswith(".py"):
        return [p for p, text in sources.items() if file_name in text]
    stem = file_name.removesuffix(".py")
    if path.startswith(UNIT + "/"):
        wanted = {f"tests.unit.{stem}", f"unit.{stem}"}
    else:
        wanted = {stem, f"tests.{stem}"}
    return [p for p, found in names.items() if p != path and found & wanted]


def _folder_of(path: str, placed: dict[str, str]) -> str | None:
    """The folder under ``backend/tests`` a path ends in (``unit/<x>`` for unit files)."""
    final = placed.get(path, path)
    parts = final.removeprefix(TESTS + "/").split("/")
    if len(parts) == 1:
        return None
    return "/".join(parts[:2]) if parts[0] == "unit" and len(parts) > 2 else parts[0]


def _helper_target(path: str, users: list[str], placed: dict[str, str]) -> tuple[str | None, str]:
    folders = sorted({f for f in (_folder_of(u, placed) for u in users) if f})
    if any(u.endswith("/conftest.py") and u.count("/") <= 3 for u in users):
        folders.append("a shared conftest")
    if not folders:
        return None, ""
    count = f"{len(users)} user{'s' * (len(users) != 1)}"
    if len(folders) == 1 and (folders[0].startswith("unit/") or folders[0] in TIER_FOLDERS):
        return folders[0], f"rule: helper of {folders[0]} only ({count})"
    where = folders[0] if len(folders) == 1 else f"{len(folders)} folders"
    if path.startswith(UNIT + "/") or all(f.startswith("unit/") for f in folders):
        return "unit/support", f"rule: helper of {where} ({count})"
    return "fixtures", f"rule: helper of {where} across tiers ({count})"


def applied_rows(paths: list[str]) -> dict[str, list[str]]:
    """The ledger's move rows already applied, by new path, with status ``applied``.

    A row is applied once its new path is tracked and its old path is not. The rule returns such a
    row as it is: the file now sits in a folder, where the placement below would call it a keep,
    and the move tool would no longer see the move it has to check.
    """
    if not LEDGER.is_file():
        return {}
    known = set(paths)
    return {
        row[1]: [*row[:6], "applied", *row[7:]]
        for row in read_rows(LEDGER)
        if row[2] == "move" and row[1] in known and row[0] not in known
    }


def build_rows(paths: list[str] | None = None) -> list[list[str]]:
    """Every ledger row, sorted by old path."""
    paths = tracked() if paths is None else paths
    applied = applied_rows(paths)
    domains = load_domains()
    homes = Homes(domains, load_module_homes(domains))
    sources = {
        p: (REPO_ROOT / p).read_text(encoding="utf-8")
        for p in paths
        if p.endswith(".py") and (REPO_ROOT / p).is_file()
    }
    placed: dict[str, str] = {}
    reasons: dict[str, str] = {}
    marks: dict[str, tuple[str, str]] = {}
    names: dict[str, set[str]] = {}
    helpers: list[str] = []
    # One file at a time, every reader of its syntax tree in a row: the tree is parsed once and
    # dropped, since 3,000 live trees make the collector the slowest part of the run.
    for path in paths:
        parts = path.split("/")
        name = parts[-1]
        source = sources.get(path)
        if source is not None:
            names[path] = imported_names(source)
        loose_unit = path.startswith(UNIT + "/") and len(parts) == 4
        loose_top = len(parts) == 3
        if not (loose_unit or loose_top) or name in STAYS or path in KEPT_PLUGINS:
            continue
        if source is not None:
            marks[path] = self_paths(source)
        if path in BY_HAND:
            placed[path], reasons[path] = BY_HAND[path]
        elif source is None or not name.startswith("test_"):
            helpers.append(path)
        elif loose_top:
            placed[path] = f"{TESTS}/api/{name}"
            reasons[path] = "rule: a loose test runs in the api tier (L4 rule 2)"
        else:
            folder, reasons[path] = place(source, name, homes)
            placed[path] = f"{UNIT}/{folder}/{name}"
    taken = set(paths)
    pending = helpers
    for last in (False, True):
        waiting: list[str] = []
        for path in pending:
            name = path.rsplit("/", 1)[-1]
            users = [u for u in _users(path, sources, names) if u in placed or u not in helpers]
            home, why = _helper_target(path, users, placed)
            if home is None and not last:
                waiting.append(path)
                continue
            if home is None and path.startswith(UNIT + "/") and name.endswith(".py"):
                unit_folder, why = place(sources[path], name, homes)
                home, why = f"unit/{unit_folder}", f"{why}; no test imports it"
            elif home is None:
                home, why = "fixtures", "rule: a loose helper no test imports by name"
            if f"{TESTS}/{home}/{name}" in taken and path.startswith(UNIT + "/"):
                why = f"rule: {home} already holds a file of this name, so support/ ({why[6:]})"
                home = "unit/support"
            placed[path], reasons[path] = f"{TESTS}/{home}/{name}", why
            taken.add(placed[path])
        pending = waiting
    rows = []
    for path in paths:
        if path in applied:
            rows.append(applied[path])
            continue
        if path not in placed:
            why = KEPT_PLUGINS.get(path, "-")
            rows.append([path, "keep", "keep", "-", "-", "-", "keep", why])
            continue
        mark, detail = marks.get(path, ("no", ""))
        reason = reasons[path] + (f"; self-paths: {detail}" if detail else "")
        rows.append([path, placed[path], "move", "TST-8", "-", mark, "proposed", reason])
    return sorted(rows, key=lambda row: row[0])


def render(rows: list[list[str]]) -> str:
    """The ledger file's text."""
    return "".join("\t".join(row) + "\n" for row in [list(HEADER), *rows])


if __name__ == "__main__":
    if sys.argv[1:] != ["--write"]:
        sys.exit(__doc__)
    LEDGER.write_text(render(build_rows()), encoding="utf-8")
    print(f"wrote {LEDGER.relative_to(REPO_ROOT)}")
