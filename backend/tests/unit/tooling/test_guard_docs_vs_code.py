"""Tests for ``scripts/guards/check_docs_vs_code.py`` (docs naming links, settings, routes)."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT = _REPO / "scripts" / "guards" / "check_docs_vs_code.py"
REASON = "doc names something the code lacks; DOC-1a and DOC-1b fix the page"
TOML = """[docs_vs_code]
env_prefixes = ["APP_"]
route_prefixes = ["/api/"]
route_extra = ["/api/ws"]
openapi = "openapi.json"
env_template_globs = [".env.example"]
"""


def _load():
    spec = importlib.util.spec_from_file_location("_guard_docs_vs_code_under_test", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


guard = _load()


def _repo(tmp_path: Path, doc: str, extra: dict[str, str] | None = None) -> Path:
    files = {
        "scripts/guards/guards.toml": TOML,
        "openapi.json": json.dumps({"paths": {"/api/files/{uuid}": {}, "/api/files": {}}}),
        "src/app.py": 'import os\nos.getenv("APP_REAL")\n',
        ".env.example": "APP_ONLY_ADVERTISED=1\n",
        "docs/page.md": doc,
        "docs/other.md": "# other\n",
        **(extra or {}),
    }
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    return tmp_path


def _run(root: Path, baseline: str = "", *extra: str) -> int:
    base = root / "baseline.txt"
    base.write_text(baseline, encoding="utf-8")
    return int(guard.main(["--root", str(root), "--baseline", str(base), *extra]))


def _found(root: Path) -> dict[str, int]:
    found: dict[str, int] = guard.scan(root, root / "scripts" / "guards" / "guards.toml")
    return found


def test_clean_docs_pass(tmp_path: Path) -> None:
    doc = "[o](other.md) [o](./other) `APP_REAL` `GET /api/files/{id}` `/api/ws` `/api/files`\n"
    assert _run(_repo(tmp_path, doc)) == 0


def test_a_dead_link_fails(tmp_path: Path) -> None:
    root = _repo(tmp_path, "see [x](missing.md) and ![i](img/none.png)\n")
    assert set(_found(root)) == {
        "docs/page.md::link::missing.md",
        "docs/page.md::link::img/none.png",
    }
    assert _run(root) == 1


def test_a_setting_nothing_reads_fails_even_when_a_template_advertises_it(tmp_path: Path) -> None:
    root = _repo(tmp_path, "`APP_FAKE` and `APP_ONLY_ADVERTISED` and `APP_REAL` and `OTHER_X`\n")
    assert set(_found(root)) == {
        "docs/page.md::setting::APP_FAKE",
        "docs/page.md::setting::APP_ONLY_ADVERTISED",
    }


def test_a_route_outside_the_contract_fails(tmp_path: Path) -> None:
    root = _repo(tmp_path, "`GET /api/nope/{id}` and `/api/files/{x}` and `/etc/hosts`\n")
    assert set(_found(root)) == {"docs/page.md::route::/api/nope/{id}"}


def test_a_host_qualified_url_is_a_third_party_api_not_ours(tmp_path: Path) -> None:
    root = _repo(tmp_path, "Flower serves `http://flower:5555/api/workers`; ours is `/api/nope`\n")
    assert set(_found(root)) == {"docs/page.md::route::/api/nope"}


def test_a_route_group_prefix_is_accepted(tmp_path: Path) -> None:
    assert _found(_repo(tmp_path, "the `/api/files` routes\n")) == {}


def test_fenced_blocks_are_skipped_and_plans_may_name_future_things(tmp_path: Path) -> None:
    doc = "```\n[x](missing.md) `APP_FAKE`\n```\n"
    plan = "`APP_FUTURE` `/api/future` [x](missing.md)\n"
    root = _repo(tmp_path, doc, {"docs/design/plan.md": plan})
    assert set(_found(root)) == {"docs/design/plan.md::link::missing.md"}


def test_baselined_finding_passes_and_a_new_one_fails(tmp_path: Path) -> None:
    root = _repo(tmp_path, "`APP_FAKE` [x](missing.md)\n")
    base = f"docs/page.md::setting::APP_FAKE\t1\t{REASON}\n"
    assert _run(root, base) == 1
    assert _run(root, base + f"docs/page.md::link::missing.md\t1\t{REASON}\n") == 0
    assert _run(root, base + f"docs/page.md::link::missing.md\t1\t{REASON}\n", "--empty") == 1


def test_an_unusable_contract_or_config_fails_closed(tmp_path: Path) -> None:
    root = _repo(tmp_path, "x\n", {"openapi.json": "{}"})
    assert _run(root) == 2
    root2 = tmp_path / "two"
    root2.mkdir()
    _repo(root2, "x\n", {"scripts/guards/guards.toml": "[other]\n"})
    assert _run(root2) == 2


@pytest.mark.parametrize("route", ["/api/files/{uuid}", "/api/files/{a}", "/api/files/"])
def test_route_exists_ignores_parameter_names(route: str) -> None:
    assert guard.route_exists(route, {"/api/files/{}", "/api/files"})


COMPOSE = """services:
  postgres:
    ports:
      - 127.0.0.1:${POSTGRES_PORT:-5176}:5432
  backend:
    ports:
      - ${BACKEND_BIND_HOST:-127.0.0.1}:${BACKEND_PORT:-5174}:8080
  docs:
    ports:
      - "5183:8080"
volumes:
  data:
"""
OVERLAYS = "flag\tfile\tkind\tmodes\tshipped\n--x\tdeploy/compose/o.yml\tmode\tdev\tno\n"
OVERLAY = 'services:\n  grafana:\n    ports:\n      - "${GRAFANA_PORT:-5185}:3000"\n'
PORT_FILES = {
    "docker-compose.yml": COMPOSE,
    "deploy/compose/overlays.tsv": OVERLAYS,
    "deploy/compose/o.yml": OVERLAY,
}


def test_a_port_beside_a_service_must_be_one_it_publishes(tmp_path: Path) -> None:
    doc = (
        "The `backend` answers on localhost:5174 and grafana on http://localhost:5185.\n"
        "Postgres: `postgres` at 127.0.0.1:5176 and `backend` at localhost:5173.\n"
    )
    root = _repo(tmp_path, doc, PORT_FILES)
    assert set(_found(root)) == {"docs/page.md::port::5173@backend"}


@pytest.mark.parametrize(
    "line",
    [
        "from the backend: localhost:9999",  # a sentence colon, not a service:port pair
        "see backend:8080 and localhost:9999",  # container-side pair
        "API docs at localhost:9999/api/docs",  # `docs` is prose outside backticks
        "no service named near localhost:9999 at all",
    ],
)
def test_prose_is_not_a_service_name(tmp_path: Path, line: str) -> None:
    assert _found(_repo(tmp_path, line + "\n", PORT_FILES)) == {}


def test_a_table_cell_naming_a_reader_is_not_a_service_beside_the_address(tmp_path: Path) -> None:
    row = "| `X_URL` | `http://localhost:5173` | backend, scripts |\n"
    assert _found(_repo(tmp_path, row, PORT_FILES)) == {}
    same_cell = "| `backend` listens on localhost:5173 | other |\n"
    (tmp_path / "again").mkdir()
    root = _repo(tmp_path / "again", same_cell, PORT_FILES)
    assert set(_found(root)) == {"docs/page.md::port::5173@backend"}


def test_a_docs_service_in_backticks_is_checked(tmp_path: Path) -> None:
    root = _repo(tmp_path, "the `docs` site: localhost:5174\n", PORT_FILES)
    assert set(_found(root)) == {"docs/page.md::port::5174@docs"}


def test_a_vendored_document_is_skipped_but_the_same_text_elsewhere_fires(tmp_path: Path) -> None:
    text = "`APP_FAKE`\n"
    manifest = json.dumps({"tag": "t", "files": {"annex.md": {"sha256": "x"}}})
    root = _repo(
        tmp_path,
        text,
        {"vendored/annex.md": text, "vendored/MANIFEST.json": manifest, "vendored/loose.md": text},
    )
    assert set(_found(root)) == {
        "docs/page.md::setting::APP_FAKE",
        "vendored/loose.md::setting::APP_FAKE",
    }
