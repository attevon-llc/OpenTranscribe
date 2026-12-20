"""Tests for ``scripts/guards/check_doc_references.py`` (docs naming paths that no longer exist)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

_REPO = Path(__file__).resolve().parents[4]
_GUARD = _REPO / "scripts" / "guards" / "check_doc_references.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_doc_references_under_test", _GUARD)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


guard = _load()


def test_missing_path_is_reported() -> None:
    assert guard.find_stale("see `backend/app/no_such_module_zzz.py`") == [
        "backend/app/no_such_module_zzz.py"
    ]


def test_existing_path_and_symbol_form_are_clean() -> None:
    text = "`backend/app/main.py` and `app/utils/url_validation.is_safe_url`"
    assert guard.find_stale(text) == []


def test_missing_dotted_module_is_reported() -> None:
    assert guard.find_stale("import app.services.no_such_zzz.thing") == [
        "app.services.no_such_zzz.thing"
    ]


def test_placeholders_and_globs_are_not_reported() -> None:
    assert guard.find_stale("`backend/tests/unit/test_lan_*` and `scripts/<name>.sh`") == []


def test_engine_deploy_nginx_security_prefixes_are_checked() -> None:
    text = "`engine/no_such_zzz/x.rs` `nginx/no_such_zzz.conf` `security/no_such_zzz.yaml`"
    assert guard.find_stale(text) == [
        "engine/no_such_zzz/x.rs",
        "nginx/no_such_zzz.conf",
        "security/no_such_zzz.yaml",
    ]
    assert (
        guard.find_stale("`engine/Cargo.toml` and `security/dependency-audit-allowlist.yaml`") == []
    )


def test_root_file_names_must_exist() -> None:
    assert guard.find_stale("`docker-compose.no-such-zzz.yml` and `no-such-zzz.sh`") == [
        "docker-compose.no-such-zzz.yml",
        "no-such-zzz.sh",
    ]
    assert guard.find_stale("`deploy/compose/docker-compose.prod.yml` and `opentr.sh`") == []


def test_cli_subcommand_must_be_a_dispatcher_arm() -> None:
    assert guard.find_stale("```bash\n./opentr.sh no-such-sub-zzz\n```") == [
        "./opentr.sh no-such-sub-zzz"
    ]
    assert guard.find_stale("run `./opentranscribe.sh no-such-sub-zzz`") == [
        "./opentranscribe.sh no-such-sub-zzz"
    ]
    assert guard.find_stale("```bash\n./opentr.sh start dev\n./opentranscribe.sh update\n```") == []


def test_cli_words_in_prose_are_not_commands() -> None:
    assert guard.find_stale("use ./opentr.sh for the stack") == []


def test_dispatcher_arms_come_from_each_script_not_a_list() -> None:
    assert {"start", "rebuild-backend", "fresh-destroy"} <= guard.subcommands("opentr.sh")
    assert {"update-full", "setup-ssl"} <= guard.subcommands("opentranscribe.sh")
    assert "update-full" not in guard.subcommands("opentr.sh")


def test_offline_pages_are_checked_against_the_offline_wrapper() -> None:
    page = "```bash\n./opentr.sh restart\n./opentr.sh clean\n./opentr.sh fresh-destroy x\n```"
    assert guard.find_stale(page, offline=True) == ["./opentr.sh fresh-destroy"]
    assert guard.find_stale("```bash\n./opentr.sh no-such-sub-zzz\n```", offline=True) == [
        "./opentr.sh no-such-sub-zzz"
    ]
    assert {"restart", "clean", "restart-backend"} <= guard.subcommands(guard.OFFLINE_WRAPPER)
    assert "fresh-destroy" not in guard.subcommands(guard.OFFLINE_WRAPPER)


def test_offline_package_file_names_resolve_only_on_offline_pages() -> None:
    names = "`uninstall.sh` and `scripts/common.sh`"
    assert guard.find_stale(names, offline=True) == []
    assert "uninstall.sh" in guard.find_stale(names)


def test_repository_docs_have_no_unbaselined_stale_references(capsys) -> None:
    assert guard.main([]) == 0, capsys.readouterr().err


def test_empty_ignores_the_baseline_and_reports_it(capsys, monkeypatch, tmp_path) -> None:
    finding = {"docs-site/docs/x.md::backend/app/gone.py": 1}
    monkeypatch.setattr(guard, "scan", lambda: finding)
    baseline = tmp_path / "baseline.txt"
    baseline.write_text("docs-site/docs/x.md::backend/app/gone.py\t1\tbaselined for the test\n")
    assert guard.main(["--baseline", str(baseline)]) == 0
    assert guard.main(["--baseline", str(baseline), "--empty"]) == 1
    assert "(new violation, not in the baseline)" in capsys.readouterr().err


def test_selftest_passes() -> None:
    assert guard.main(["--selftest"]) == 0


def test_a_missing_member_of_a_brace_list_is_reported() -> None:
    assert guard.find_stale("see `backend/app/{main,no_such_zzz}.py`") == [
        "backend/app/no_such_zzz.py"
    ]


def test_a_brace_list_of_existing_paths_and_a_placeholder_are_clean() -> None:
    text = "`backend/app/{main,initial_data}.py` and `scripts/{name}.sh`"
    assert guard.find_stale(text) == []
