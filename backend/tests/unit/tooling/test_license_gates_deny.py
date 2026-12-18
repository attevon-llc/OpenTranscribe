"""A package with a denied licence fails the licence gate of each ecosystem (DEP-3).

Three gates, one planted violation each, and a permissive control beside every one so a gate
that fails for an unrelated reason cannot pass the test:

* Python: ``scripts/security/check-licenses.py --pins-only``, the offline commit gate over the committed
  inventory of the pinned closure.
* npm: ``scripts/security/check-licenses.py --npm-only`` over a lockfile.
* Rust: ``cargo deny`` under ``engine/deny.toml``; its tie to the shared policy is proven in
  ``test_license_gate_cargo_policy.py``.
"""

from __future__ import annotations

import csv
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[4]
HEADER = ["ecosystem", "area", "package", "version", "license", "source", "class", "allowlisted"]
DENIED = "SSPL-1.0"


def _load_cli() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "check_licenses_dep3", ROOT / "scripts" / "security" / "check-licenses.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


cli = _load_cli()


def _tree(tmp_path: Path, rows: list[list[str]], pins: str) -> list[str]:
    """A stand-in repo: one requirements file, an inventory, an empty allowlist, a licence page."""
    requirements = tmp_path / "requirements.txt"
    requirements.write_text(pins, encoding="utf-8")
    inventory = tmp_path / "inventory.csv"
    with inventory.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(HEADER)
        writer.writerows(rows)
    allowlist = tmp_path / "allowlist.txt"
    allowlist.write_text("# none\n", encoding="utf-8")
    doc = tmp_path / "licenses.md"
    doc.write_text("# Licences\n", encoding="utf-8")
    return [
        "--pins-only",
        "--inventory",
        str(inventory),
        "--requirements",
        str(requirements),
        "--allowlist",
        str(allowlist),
        "--license-doc",
        str(doc),
    ]


def _row(name: str, version: str, licence: str, label: str) -> list[str]:
    return ["pip", "backend-python", name, version, licence, "license_expression", label, "no"]


PINS = "alpha==1.0\nBeta_Pkg[extra]==2.0+cpu  # comment\n"
CLEAN = [_row("alpha", "1.0", "MIT", "OK"), _row("beta-pkg", "2.0", "Apache-2.0", "OK")]


def test_python_gate_passes_a_permissive_inventory(tmp_path: Path) -> None:
    assert cli.main(_tree(tmp_path, CLEAN, PINS)) == 0


def test_python_gate_fails_a_denied_licence(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = [_row("alpha", "1.0", DENIED, "BLOCKER"), CLEAN[1]]
    assert cli.main(_tree(tmp_path, rows, PINS)) == 1
    assert "BLOCKER: pip:alpha 1.0" in capsys.readouterr().err


def test_python_gate_fails_a_pin_the_inventory_does_not_cover(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A changed pin cannot be committed until the gate has judged the new version."""
    assert cli.main(_tree(tmp_path, CLEAN, PINS + "gamma==3.1\n")) == 1
    err = capsys.readouterr().err
    assert "gamma 3.1" in err
    assert "--update-inventory" in err


def test_python_gate_fails_a_class_edited_by_hand(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Writing ``OK`` next to a denied licence does not make it pass: the class is re-derived."""
    rows = [_row("alpha", "1.0", DENIED, "OK"), CLEAN[1]]
    assert cli.main(_tree(tmp_path, rows, PINS)) == 1
    err = capsys.readouterr().err
    assert "BLOCKER: pip:alpha 1.0" in err
    assert "records class 'OK'" in err


def test_python_gate_refuses_an_inventory_without_python_rows(tmp_path: Path) -> None:
    npm_only = [["npm", "frontend", "left-pad", "1.0.0", "MIT", "lockfile", "OK", "no"]]
    assert cli.main(_tree(tmp_path, npm_only, PINS)) == 2


def test_python_gate_refuses_requirements_without_pins(tmp_path: Path) -> None:
    assert cli.main(_tree(tmp_path, CLEAN, "# nothing pinned\n")) == 2


def test_python_gate_passes_on_the_committed_inventory() -> None:
    """The real tree is green, so the hook can be switched on."""
    assert cli.main(["--pins-only"]) == 0


def _lock(path: Path, licence: str) -> Path:
    body = {
        "name": "app",
        "lockfileVersion": 3,
        "packages": {
            "": {"name": "app"},
            "node_modules/planted": {"version": "1.0.0", "license": licence},
        },
    }
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


@pytest.mark.parametrize(("licence", "expected"), [("MIT", 0), (DENIED, 1)])
def test_npm_gate_fails_a_denied_licence(tmp_path: Path, licence: str, expected: int) -> None:
    allowlist = tmp_path / "allowlist.txt"
    allowlist.write_text("# none\n", encoding="utf-8")
    doc = tmp_path / "licenses.md"
    doc.write_text("# Licences\n", encoding="utf-8")
    argv = [
        "--npm-only",
        "--lockfile",
        str(_lock(tmp_path / "package-lock.json", licence)),
        "--allowlist",
        str(allowlist),
        "--license-doc",
        str(doc),
        "--out-dir",
        str(tmp_path / "out"),
    ]
    assert cli.main(argv) == expected


def test_update_inventory_writes_what_the_gate_judged(tmp_path: Path) -> None:
    """The committed inventory is the gate's own CSV, written by the gate."""
    report = tmp_path / "requirements.txt.json"
    meta = {"name": "alpha", "version": "1.0", "license_expression": "MIT"}
    report.write_text(json.dumps({"version": "1", "install": [{"metadata": meta}]}), "utf-8")
    allowlist = tmp_path / "allowlist.txt"
    allowlist.write_text("# none\n", encoding="utf-8")
    doc = tmp_path / "licenses.md"
    doc.write_text("# Licences\n", encoding="utf-8")
    inventory = tmp_path / "inventory.csv"
    argv = [
        "--lockfile",
        str(_lock(tmp_path / "package-lock.json", "MIT")),
        "--pip-report",
        str(report),
        "--allowlist",
        str(allowlist),
        "--license-doc",
        str(doc),
        "--out-dir",
        str(tmp_path / "out"),
        "--update-inventory",
        "--inventory",
        str(inventory),
    ]
    assert cli.main(argv) == 0
    assert inventory.read_text("utf-8") == (tmp_path / "out" / "license-gate.csv").read_text(
        "utf-8"
    )
    requirements = tmp_path / "requirements.txt"
    requirements.write_text("alpha==1.0\n", encoding="utf-8")
    check = ["--pins-only", "--inventory", str(inventory), "--requirements", str(requirements)]
    assert cli.main([*check, "--allowlist", str(allowlist), "--license-doc", str(doc)]) == 0


def test_update_inventory_needs_both_ecosystems(tmp_path: Path) -> None:
    """An npm-only run must not overwrite the inventory with a file that has no Python rows."""
    inventory = tmp_path / "inventory.csv"
    argv = [
        "--npm-only",
        "--lockfile",
        str(_lock(tmp_path / "package-lock.json", "MIT")),
        "--out-dir",
        str(tmp_path / "out"),
        "--update-inventory",
        "--inventory",
        str(inventory),
    ]
    assert cli.main(argv) == 2
    assert not inventory.exists()
