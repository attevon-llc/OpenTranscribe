"""The generated environment reference: current, complete, and the short ``.env.example``.

``scripts/build/generate-env-reference.py`` writes the reference page's table block and the
manager's admin list from the settings classes, the settings registry and the compose files
(plan 04 ENV-3). These tests fail when a generated file is stale or a name a compose file or a
settings class reads is missing from the page.
"""

from __future__ import annotations

import importlib.util
import re
from functools import lru_cache
from pathlib import Path

_REPO = Path(__file__).resolve().parents[4]
_SPEC = importlib.util.spec_from_file_location(
    "generate_env_reference", _REPO / "scripts" / "build" / "generate-env-reference.py"
)
assert _SPEC and _SPEC.loader
gen = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(gen)

_ROW = re.compile(r"^\| `([A-Z][A-Z0-9_]*)` \|", re.M)


@lru_cache(maxsize=1)
def _page_names() -> set[str]:
    text = gen.PAGE.read_text(encoding="utf-8")
    block = text.split(gen.BEGIN, 1)[1].split(gen.END, 1)[0]
    return set(_ROW.findall(block))


def test_generated_files_are_current() -> None:
    assert gen.main(["--check"]) == 0, "run scripts/build/generate-env-reference.py"


def test_marker_sits_in_the_first_four_lines() -> None:
    head = gen.PAGE.read_text(encoding="utf-8").splitlines()[:4]
    assert gen.MARKER in head


def test_every_compose_name_is_in_the_reference() -> None:
    missing = sorted(set(gen.compose_names()) - _page_names())
    assert not missing, f"compose interpolates names the reference lacks: {missing}"


def test_every_registry_name_is_in_the_admin_list() -> None:
    from app.services.system.settings_registry import REGISTRY

    listed = {
        line.split("\t", 1)[0]
        for line in gen.ADMIN_LIST.read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")
    }
    assert listed == set(REGISTRY)
    assert set(REGISTRY) <= _page_names()


#: The short template (README R5): the basic set only. Lower these when names leave it.
MAX_ENV_NAMES = 30
MAX_ENV_LINES = 80


def _env_count(text: str) -> tuple[int, int]:
    names = {m.group(1) for m in map(gen._ENV_LINE.match, text.splitlines()) if m}
    return len(names), len(text.splitlines())


def test_env_example_is_the_short_basic_set() -> None:
    names, lines = _env_count(gen.ENV_EXAMPLE.read_text(encoding="utf-8"))
    assert names <= MAX_ENV_NAMES, f".env.example names {names} > {MAX_ENV_NAMES}"
    assert lines <= MAX_ENV_LINES, f".env.example lines {lines} > {MAX_ENV_LINES}"


def test_deleted_names_stay_deleted() -> None:
    """Names nothing reads (plan 04 ENV-3 step 6) appear in neither file."""
    dead = {"ENABLE_VRAM_PROFILING", "USE_GPU", "USE_NVIDIA_RUNTIME"}
    template = gen.ENV_EXAMPLE.read_text(encoding="utf-8")
    assert not {n for n in dead if re.search(rf"\b{n}=", template)}
    assert not dead & _page_names()


def test_update_full_lists_admin_editable_env_lines_and_never_edits(tmp_path: Path) -> None:
    from tests.unit.support._shell_extract import MANAGER
    from tests.unit.support._shell_extract import extract_function
    from tests.unit.support._shell_extract import run_shell

    (tmp_path / "scripts/lib").mkdir(parents=True)
    (tmp_path / "scripts/lib/admin-editable-env.txt").write_bytes(gen.ADMIN_LIST.read_bytes())
    env = "LDAP_BIND_DN=cn=x\nPOSTGRES_PASSWORD=y\n"
    (tmp_path / ".env").write_text(env)
    func = extract_function(MANAGER, "update_report_admin_editable_env")
    # The manager runs under `set -e`, and .env lacks the last listed key: a report that ends on
    # that key's failed test must not end the whole update.
    out = run_shell(
        f"set -e\nBLUE= NC=\n{func}\nupdate_report_admin_editable_env\necho update-continues",
        cwd=tmp_path,
    )
    assert "update-continues" in out
    assert "LDAP_BIND_DN (Settings: authentication/ldap)" in out
    assert "POSTGRES_PASSWORD" not in out
    assert (tmp_path / ".env").read_text() == env
