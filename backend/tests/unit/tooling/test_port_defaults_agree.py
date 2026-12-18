"""Published host ports have one default per variable in every file that repeats it (XL-4, row 7).

Source of truth: the ``ports:`` of the compose files, ``${VAR:-default}:container``. The copies:
``opentr.sh`` ``FRESH_*_PORT_VARS`` and ``FRESH_EMBEDDINGS_PORT_VARS``, ``scripts/lib/stack_core.py``
``PORT_TABLE`` (service and container port) and ``STOCK_BASE``, and the uncommented ``VAR=N``
lines of ``.env.example``. Each check also runs on a copy of those files with one planted
difference, so a green run proves the check can fail (R2).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

import pytest

from tests.unit.tooling._drift import drift

ROOT = Path(__file__).resolve().parents[4]

#: finding id -> lane that fixes it. Empty today: F6 was fixed by XL-4 itself.
KNOWN_DRIFT: dict[str, str] = {}

FRESH_ARRAYS = (
    ("opentr.sh", "FRESH_PORT_VARS"),
    ("opentr.sh", "FRESH_KEYCLOAK_PORT_VARS"),
    ("opentr.sh", "FRESH_AUTHENTIK_PORT_VARS"),
    ("opentr.sh", "FRESH_LDAP_PORT_VARS"),
    ("opentr.sh", "FRESH_MOCK_LLM_PORT_VARS"),
    ("opentr.sh", "FRESH_MOCK_ASR_PORT_VARS"),
    ("opentr.sh", "FRESH_SMB_PORT_VARS"),
    ("opentr.sh", "FRESH_MONITORING_PORT_VARS"),
    ("opentr.sh", "FRESH_LLM_TEST_PORT_VARS"),
    ("opentr.sh", "FRESH_PKI_PORT_VARS"),
    ("scripts/lib/embeddings-overlay.sh", "FRESH_EMBEDDINGS_PORT_VARS"),
)
FILES = [
    "opentr.sh",
    "scripts/lib/embeddings-overlay.sh",
    "scripts/lib/stack_core.py",
    ".env.example",
]
ENV_PORT = re.compile(r"^([A-Z0-9_]+_PORT)=(\d+)\s*$", re.MULTILINE)


def _literal(text: str, name: str) -> Any:
    for node in ast.parse(text).body:
        if isinstance(node, ast.AnnAssign | ast.Assign):
            targets = [node.target] if isinstance(node, ast.AnnAssign) else node.targets
            if any(isinstance(t, ast.Name) and t.id == name for t in targets) and node.value:
                return ast.literal_eval(node.value)
    raise KeyError(name)


def findings(root: Path) -> dict[str, str]:
    """Every disagreement between a copy of a published port and the compose files."""
    out: dict[str, str] = {}
    defaults: dict[str, set[int]] = {}
    service: dict[str, str] = {}
    container: dict[str, set[int]] = {}
    for _file, svc, var, default, cport in drift.published_ports(root):
        defaults.setdefault(var, set()).add(default)
        service.setdefault(var, svc)
        container.setdefault(var, set()).add(cport)
    for var, values in defaults.items():
        if len(values) > 1:
            out[f"compose:{var}"] = f"{var} has defaults {sorted(values)} across the compose files"
    for rel, array in FRESH_ARRAYS:
        for entry in drift.shell_array(drift.read(root, rel), array):
            var, _, value = entry.partition("=")
            if var not in defaults:
                out[f"{array}:{var}"] = f"{var} is published by no compose file"
            elif {int(value)} != defaults[var]:
                out[f"{array}:{var}"] = f"{var}={value}, compose says {sorted(defaults[var])}"
    stack = drift.read(root, "scripts/lib/stack_core.py")
    for var, svc, cports in _literal(stack, "PORT_TABLE"):
        if var not in defaults:
            out[f"PORT_TABLE:{var}"] = f"{var} is published by no compose file"
            continue
        if service[var] != svc:
            out[f"PORT_TABLE:{var}"] = f"service {svc}, compose publishes it from {service[var]}"
        if not container[var] <= set(cports):
            out[f"PORT_TABLE:{var}"] = f"container ports {cports}, compose maps {container[var]}"
    for var, port in _literal(stack, "STOCK_BASE").items():
        if {port} != defaults.get(var):
            out[f"STOCK_BASE:{var}"] = f"{port}, compose says {sorted(defaults.get(var, ()))}"
    for var, value in ENV_PORT.findall(drift.read(root, ".env.example")):
        if var in defaults and {int(value)} != defaults[var]:
            out[f".env.example:{var}"] = f"{value}, compose says {sorted(defaults[var])}"
    return out


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    planted_copy: Path = drift.copy_files(
        ROOT, tmp_path, [*drift.compose_files(ROOT), "deploy/compose/overlays.tsv", *FILES]
    )
    return planted_copy


def test_every_copy_of_a_published_port_agrees_with_the_compose_files() -> None:
    assert len(drift.published_ports(ROOT)) > 30, "the compose files were not read"
    drift.assert_known_drift(findings(ROOT), KNOWN_DRIFT)


@pytest.mark.parametrize(
    ("rel", "old", "new", "key"),
    [
        (
            "deploy/compose/dev/docker-compose.pki-dev.yml",
            "PKI_HTTPS_PORT:-5182",
            "PKI_HTTPS_PORT:-8443",
            "compose:PKI_HTTPS_PORT",
        ),
        ("opentr.sh", '"REDIS_PORT=5177"', '"REDIS_PORT=6377"', "FRESH_PORT_VARS:REDIS_PORT"),
        (
            "scripts/lib/stack_core.py",
            "'BACKEND_PORT': 5174",
            "'BACKEND_PORT': 5999",
            "STOCK_BASE:BACKEND_PORT",
        ),
        (
            "scripts/lib/stack_core.py",
            "('FLOWER_PORT', 'flower', (5555,))",
            "('FLOWER_PORT', 'flower', (5556,))",
            "PORT_TABLE:FLOWER_PORT",
        ),
        (
            ".env.example",
            "\nPOSTGRES_PORT=5176",
            "\nPOSTGRES_PORT=5999",
            ".env.example:POSTGRES_PORT",
        ),
        (
            "scripts/lib/embeddings-overlay.sh",
            '"EMBEDDINGS_B_PORT=5192"',
            '"EMBEDDINGS_B_PORT=5999"',
            "FRESH_EMBEDDINGS_PORT_VARS:EMBEDDINGS_B_PORT",
        ),
    ],
)
def test_a_planted_port_difference_is_reported(
    tree: Path, rel: str, old: str, new: str, key: str
) -> None:
    assert findings(tree) == {}
    drift.plant(tree, rel, old, new)
    assert key in findings(tree)
