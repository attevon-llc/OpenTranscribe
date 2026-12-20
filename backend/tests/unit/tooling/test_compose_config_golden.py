"""Moving a compose file must not change what Compose resolves (ROOT-2, decision D2).

For each chain in ``CHAINS`` the test runs ``docker compose <chain> config`` and compares the
result with ``compose_config_golden.json``, which was captured before any compose file moved.
A chain names its files by short name (``prod`` for the ``prod`` overlay, ``base`` for the
root file); ``compose_files`` finds each one wherever it now lives, so the same matrix proves
the tree before and after the move, and no path here goes stale when a file moves again.

How the output is made comparable:

- variables are interpolated from a fixed environment: no ``.env`` (``--env-file /dev/null``),
  no shell variable, and ``golden-<NAME>`` for each variable a file marks required (``${X:?}``).
  ``--no-interpolate`` cannot be used: Compose then validates ``${PULL_POLICY:-always}`` as a
  literal pull policy and refuses the file. ``--no-env-resolution`` keeps ``env_file`` entries
  as written, so nothing from an env file can leak into the golden file;
- paths ARE resolved, because a relative path in a moved overlay is the thing under test; the
  checkout's own root is then replaced by ``<repo>``;
- ``--profile '*'`` keeps every profiled service in the result; ``-p golden`` fixes the name.

Docs read (Compose v5.8.1 on this host): ``docker compose config`` options
(https://docs.docker.com/reference/cli/docker/compose/config/) and the merge rules
(https://docs.docker.com/compose/how-tos/multiple-compose-files/merge/).

It needs the Docker CLI and no running stack. Write the golden file again, only for a change
that is meant to alter the resolved configuration:

    backend/venv/bin/python backend/tests/unit/tooling/test_compose_config_golden.py --write
"""

from __future__ import annotations

import functools
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
GOLDEN = Path(__file__).with_name("compose_config_golden.json")
#: Folders that may hold compose files, before the move (the root) and after it (D2).
COMPOSE_DIRS = ("", "deploy/compose/", "deploy/compose/services/", "deploy/compose/dev/")
ABSENT = "<absent>"
BASE = "base"
DEV = (BASE, "dev")
PROD = (BASE, "prod")

#: The fixed matrix of D2: dev, prod, lite, offline, nginx, pki, gpu-scale, each test overlay.
#: Every chain starts with the base file, as both CLIs build it.
CHAINS: dict[str, tuple[str, ...]] = {
    "dev": DEV,
    "dev-gpu": (*DEV, "engine-gpu"),
    "dev-gpu-scale": (
        *DEV,
        "gpu-scale",
        "engine-scale",
    ),
    "dev-nas": (*DEV, "nas"),
    "dev-db-roles": (*DEV, "db-roles"),
    "dev-scratch-tmpfs": (*DEV, "scratch-tmpfs"),
    "dev-watch": (*DEV, "watch"),
    "dev-backup": (*DEV, "backup"),
    "dev-monitoring": (*DEV, "monitoring"),
    "dev-embeddings": (
        *DEV,
        "embeddings",
        "embeddings-gpu-a",
        "embeddings-gpu-b",
        "embeddings-gpu-c",
    ),
    "dev-engine-sweep": (*DEV, "engine-operator"),
    "dev-engine-fast-diarization": (*DEV, "engine-fast-diarization"),
    "dev-keycloak": (*DEV, "keycloak"),
    "dev-authentik": (*DEV, "authentik"),
    "dev-ldap-test": (
        *DEV,
        "ldap-test",
        "ldap-test-trust",
    ),
    "dev-smb-test": (*DEV, "smb-test"),
    "dev-mock-llm": (*DEV, "mock-llm"),
    "dev-mock-asr": (*DEV, "mock-asr"),
    "dev-llm-test": (*DEV, "llm-test"),
    "dev-pki-dev": (*DEV, "pki-dev", "pki-certs"),
    "bench": (
        BASE,
        "bench",
        "engine-gpu",
        "bench-gpu",
    ),
    "prod": PROD,
    "prod-local": (*PROD, "local"),
    "prod-lite": (*PROD, "lite"),
    "prod-offline": (*PROD, "offline"),
    "prod-offline-internal": (*PROD, "offline", "offline-internal"),
    "prod-nginx": (*PROD, "nginx"),
    "prod-pki": (
        *PROD,
        "local",
        "nginx",
        "pki",
        "pki-certs",
    ),
    "prod-demo": (
        *PROD,
        "lite",
        "nginx",
        "demo",
        "demo-cloudflare",
    ),
    # The home layout of the tiny and small footprints (FP-2): the overlay is last in a chain.
    "dev-home": (*DEV, "home"),
    "prod-home": (*PROD, "home"),
    "prod-lite-home": (*PROD, "lite", "home"),
    "prod-gpu-home": (*PROD, "engine-gpu", "home"),
    "prod-backup-home": (*PROD, "backup", "home"),
}

_REQUIRED_VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*):?\?")

# The Docker CLI is not in the gate's test image; the host venv and CI run this.
pytestmark = pytest.mark.host_venv_only


def compose_files(root: Path) -> dict[str, str]:
    """Short name -> path under ``root`` of every compose file in a compose folder."""
    found: dict[str, str] = {}
    for folder in COMPOSE_DIRS:
        for path in sorted((root / folder).glob("docker-compose*.yml")):
            short = path.name.removeprefix("docker-compose.").removesuffix("yml").rstrip(".")
            short = short or BASE
            assert short not in found, f"{path.name} is in two compose folders"
            found[short] = folder + path.name
    return found


def _flatten(node: Any, prefix: str = "") -> dict[str, Any]:
    """``{"a": {"b": [1]}}`` -> ``{"a.b[0]": 1}``, so a difference names the exact key."""
    if isinstance(node, dict) and node:
        items = [(f"{prefix}.{key}" if prefix else key, value) for key, value in node.items()]
    elif isinstance(node, list) and node:
        items = [(f"{prefix}[{index}]", value) for index, value in enumerate(node)]
    else:
        return {prefix: node}
    flat: dict[str, Any] = {}
    for key, value in items:
        flat.update(_flatten(value, key))
    return flat


def compose_config_json(root: Path, chain: tuple[str, ...], *, all_profiles: bool) -> str:
    """``docker compose config`` (JSON text) of one chain of the tree at ``root``.

    Every ``${VAR:?}`` the files require gets a stand-in value, and no ``.env`` is read, so the
    output is the files' own configuration. ``all_profiles`` adds ``--profile *``.
    """
    files = compose_files(root)
    command = ["docker", "compose", "-p", "golden", "--env-file", os.devnull]
    if all_profiles:
        command += ["--profile", "*"]
    for name in chain:
        command += ["-f", files[name]]
    command += ["config", "--no-env-resolution", "--format", "json"]
    environment = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/")}
    for relative in files.values():
        for variable in _REQUIRED_VARIABLE.findall((root / relative).read_text(encoding="utf-8")):
            environment[variable] = f"golden-{variable}"
    done = subprocess.run(
        command, cwd=root, env=environment, capture_output=True, text=True, timeout=120, check=False
    )
    assert done.returncode == 0, f"{' '.join(command)}\n{done.stderr}"
    return done.stdout


def resolved(root: Path, chain: tuple[str, ...]) -> dict[str, Any]:
    """The flattened, normalised ``docker compose config`` of one chain of the tree at ``root``."""
    text = compose_config_json(root, chain, all_profiles=True)
    return _flatten(json.loads(text.replace(str(root), "<repo>")))


def differences(golden: dict[str, Any], now: dict[str, Any]) -> list[str]:
    """One line per key whose value was added, removed or changed."""
    return [
        f"{key}: {golden.get(key, ABSENT)!r} -> {now.get(key, ABSENT)!r}"
        for key in sorted(golden.keys() | now.keys())
        if golden.get(key, ABSENT) != now.get(key, ABSENT)
    ]


def _reference(name: str) -> str | None:
    """The chain a golden entry is stored against: ``dev`` or ``prod`` are stored whole."""
    if name in ("dev", "prod"):
        return None
    return "prod" if CHAINS[name][:2] == PROD else "dev"


def pack(captured: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Keep the golden file small: a chain stores only the keys that differ from its reference."""
    packed: dict[str, dict[str, Any]] = {}
    for name, flat in captured.items():
        reference = captured.get(_reference(name) or "", {})
        packed[name] = {
            key: value for key, value in flat.items() if reference.get(key, ABSENT) != value
        }
        packed[name].update(dict.fromkeys(reference.keys() - flat.keys(), ABSENT))
    return packed


def unpack(packed: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The reverse of ``pack``: every chain's whole flattened configuration."""
    whole: dict[str, dict[str, Any]] = {}
    for name in sorted(packed, key=lambda chain: _reference(chain) is not None):
        merged = {**whole.get(_reference(name) or "", {}), **packed[name]}
        whole[name] = {key: value for key, value in merged.items() if value != ABSENT}
    return whole


@functools.cache
def _golden() -> dict[str, dict[str, Any]]:
    return unpack(json.loads(GOLDEN.read_text(encoding="utf-8")))


def _copy_compose_tree(target: Path) -> None:
    for relative in compose_files(REPO_ROOT).values():
        (target / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO_ROOT / relative, target / relative)


@pytest.mark.parametrize("name", sorted(CHAINS))
def test_the_resolved_configuration_of_each_chain_is_the_golden_one(name: str) -> None:
    assert differences(_golden()[name], resolved(REPO_ROOT, CHAINS[name])) == []


def test_packing_the_golden_file_loses_nothing() -> None:
    whole = {
        "dev": {"a": 1, "b": 2},
        "prod": {"a": 5},
        "dev-nas": {"a": 1, "c": 3},
        "prod-lite": {"a": 5, "b": 6},
    }
    packed = pack(whole)
    assert packed["dev-nas"] == {"b": ABSENT, "c": 3}
    assert packed["prod-lite"] == {"b": 6}
    assert unpack(packed) == whole


def test_the_golden_file_holds_exactly_the_matrix() -> None:
    assert sorted(_golden()) == sorted(CHAINS)


def test_every_compose_file_is_in_a_chain_and_every_chain_file_exists() -> None:
    in_chains = {name for chain in CHAINS.values() for name in chain}
    assert in_chains == set(compose_files(REPO_ROOT))


def test_a_copy_of_the_tree_resolves_to_the_golden_configuration(tmp_path: Path) -> None:
    """The control for the next test: copying alone changes nothing."""
    _copy_compose_tree(tmp_path)
    assert differences(_golden()["prod-nginx"], resolved(tmp_path, CHAINS["prod-nginx"])) == []


def test_one_changed_image_tag_in_an_overlay_is_reported(tmp_path: Path) -> None:
    _copy_compose_tree(tmp_path)
    overlay = tmp_path / compose_files(tmp_path)["nginx"]
    text = overlay.read_text(encoding="utf-8")
    image = next(line for line in text.splitlines() if line.strip().startswith("image:"))
    overlay.write_text(text.replace(image, image.split("image:")[0] + "image: changed:0"))

    found = differences(_golden()["prod-nginx"], resolved(tmp_path, CHAINS["prod-nginx"]))

    assert len(found) == 1
    assert found[0].startswith("services.nginx.image: ")
    assert found[0].endswith("-> 'changed:0'")


def test_a_moved_overlay_with_a_path_that_no_longer_resolves_is_reported(tmp_path: Path) -> None:
    """Why paths are resolved: an ``include``d or mis-rooted file shows up as a changed path."""
    _copy_compose_tree(tmp_path)
    overlay = tmp_path / compose_files(tmp_path)["nginx"]
    text = overlay.read_text(encoding="utf-8")
    assert "./nginx/" in text
    overlay.write_text(text.replace("./nginx/", "../nginx/"))

    found = differences(_golden()["prod-nginx"], resolved(tmp_path, CHAINS["prod-nginx"]))

    assert found
    assert all("nginx" in line for line in found)


if __name__ == "__main__":
    if sys.argv[1:] != ["--write"]:
        sys.exit(__doc__)
    captured = {name: resolved(REPO_ROOT, CHAINS[name]) for name in sorted(CHAINS)}
    GOLDEN.write_text(json.dumps(pack(captured), indent=1, sort_keys=True) + "\n", encoding="utf-8")
