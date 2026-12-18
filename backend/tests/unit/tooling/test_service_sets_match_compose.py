"""Hand lists of compose service names equal the compose set they name (XL-4, rows 9 to 11, 15).

The compose files are the source (``docker-compose.yml`` and every overlay of ``overlays.tsv``).
Checked against them:

* ``scripts/cli/opentr-fresh.sh`` ``FRESH_NAMED_SERVICES`` is the base file's services that pin a literal
  ``opentranscribe-*`` ``container_name``; ``FRESH_BAKED_SERVICES`` is the services the dev overlay
  bind-mounts ``./backend:/app`` into (row 9, 10).
* Every hand list of backend-image services in a script (a shell line holding six or more of
  their names) names real services, and omits only what its table row writes down (row 9, F12).
* ``restart_backend_services`` is the backend-image set without the one-shot ``migrate`` (row 9).
* Every ``docker exec|logs|... opentranscribe-<x>`` in a shipped script names a ``container_name``
  (row 10).
* ``ENGINE_SCALE_SLOTS`` and Vite's ``LIVE_ENGINE_HOSTS`` are the engines of the scale overlay
  (row 11); every Prometheus target is a compose service and every engine is scraped (row 15, F13).

Each check also runs on a fixture copy with one planted difference.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from tests.unit.tooling._drift import drift

ROOT = Path(__file__).resolve().parents[4]

#: finding id -> lane that fixes it (F12 and F13 of inventory/cross-language.md).
KNOWN_DRIFT: dict[str, str] = {
    "omits:scripts/lib/common.sh:internal-rpc": "SH-1",
    "omits:scripts/ops/opentr-offline.sh:internal-rpc": "SH-1",
    "omits:docs-site/docs/operations/backup-restore.md:internal-rpc": "DOC-1a",
    "prometheus:unscraped-engine:ot-engine": "FP-2",
    "prometheus:unscraped-engine:ot-engine-b": "FP-2",
    "prometheus:unscraped-engine:ot-engine-c": "FP-2",
    "prometheus:unscraped-engine:ot-engine-d": "FP-2",
}

#: Services a hand list may leave out of the backend-image set, each with its reason.
#: A hand list that leaves out one more service, because the script handles it on another line.
LINE_OMISSIONS = {
    "scripts/release-tests/test-upgrade.sh": {
        "backend": "its image tag is pinned on the line above the loop"
    }
}
ALWAYS_OMITTED = {
    "migrate": "a one-shot job, run by `compose run`, not a service to stop or restart",
    "celery-worker-gpu-scaled": "profile-gated (gpu-scale); present only under --gpu-scale",
    "flower": "a monitoring UI that holds no data and no GPU",
}
LIST_SOURCES = (
    "scripts/lib/common.sh",
    "scripts/ops/opentr-offline.sh",
    "scripts/release-tests/test-upgrade.sh",
    "docs-site/docs/operations/backup-restore.md",
)
MIN_NAMES = 6
SKIP_PREFIXES = (
    "docs/design/",
    ".claude/",
    "backend/tests/",
    "CHANGELOG.md",
    "docs-site/versioned",
)
EXEC = re.compile(
    r"docker\s+(?:exec|logs|stop|restart|inspect|cp|kill)\s+(?:-\S+\s+)*(opentranscribe-[a-z0-9-]+)"
)
EXEC_SUFFIXES = (".sh", ".py", ".md", ".mdx", ".yml")
#: CLI-1 moved the fresh-stack arrays out of ``opentr.sh`` into its fresh module.
FRESH_CLI = "scripts/cli/opentr-fresh.sh"
SERVES_METRICS = ("ot-engine", "ot-engine-b", "ot-engine-c", "ot-engine-d")
FILES = [
    "scripts/cli/opentr-fresh.sh",
    "frontend/vite.config.ts",
    "scripts/lib/engine-scale.sh",
    "scripts/lib/restart-services.sh",
    "deploy/monitoring/prometheus/prometheus.yml",
    *LIST_SOURCES,
]


def _names(root: Path, image_part: str) -> set[str]:
    return {
        name
        for services in drift.compose_services(root).values()
        for name, svc in services.items()
        if image_part in str(svc.get("image", ""))
    }


def _logical_lines(text: str) -> list[str]:
    return re.sub(r"\\\n\s*", " ", text).splitlines()


def hand_lists(root: Path, rel: str, known: set[str]) -> list[set[str]]:
    """Each logical line of ``rel`` that spells out six or more service names, as a set."""
    found = []
    for line in _logical_lines(drift.read(root, rel)):
        words = set(re.findall(r"[a-z][a-z0-9-]+", line)) & known
        if len(words) >= MIN_NAMES:
            found.append(words)
    return found


def findings(root: Path) -> dict[str, str]:
    """Every hand list or reference that disagrees with the compose files."""
    out: dict[str, str] = {}
    compose = drift.compose_services(root)
    every = {name for services in compose.values() for name in services}
    backend_set = _names(root, "opentranscribe-backend")
    base = compose["docker-compose.yml"]

    pinned = {
        n for n, s in base.items() if str(s.get("container_name", "")).startswith("opentranscribe-")
    }
    named = set(drift.shell_array(drift.read(root, FRESH_CLI), "FRESH_NAMED_SERVICES"))
    if named != pinned:
        out["FRESH_NAMED_SERVICES"] = (
            f"differs from pinned container_names by {sorted(named ^ pinned)}"
        )
    dev = compose["deploy/compose/dev/docker-compose.dev.yml"]
    mounted = {
        n
        for n, s in dev.items()
        if any(str(v).startswith("./backend:/app") for v in s.get("volumes") or [])
    }
    baked = set(drift.shell_array(drift.read(root, FRESH_CLI), "FRESH_BAKED_SERVICES"))
    if baked != mounted:
        out["FRESH_BAKED_SERVICES"] = (
            f"differs from the bind-mounted set by {sorted(baked ^ mounted)}"
        )

    body = drift.read(root, "scripts/lib/restart-services.sh").split("restart_only_services()")[0]
    restart = set(re.findall(r"[a-z][a-z0-9-]+", " ".join(re.findall(r'"([^"]+)"', body)))) & every
    expected = backend_set - {"migrate"}
    if restart != expected:
        out["restart_backend_services"] = (
            f"differs from the backend image set by {sorted(restart ^ expected)}"
        )

    for rel in LIST_SOURCES:
        for words in hand_lists(root, rel, every):
            for missing in sorted(
                backend_set - words - set(ALWAYS_OMITTED) - set(LINE_OMISSIONS.get(rel, ()))
            ):
                out[f"omits:{rel}:{missing}"] = (
                    f"a hand list of {len(words)} services leaves out {missing}"
                )

    containers = {
        found
        for services in compose.values()
        for svc in services.values()
        for found in re.findall(r"opentranscribe-[a-z0-9-]+", str(svc.get("container_name", "")))
    }
    for rel in drift.tracked_files(root, EXEC_SUFFIXES, SKIP_PREFIXES):
        for name in EXEC.findall(drift.read(root, rel)):
            if name not in containers:
                out[f"container:{rel}:{name}"] = f"{name} is no container_name"

    slots = drift.shell_array(drift.read(root, "scripts/lib/engine-scale.sh"), "ENGINE_SCALE_SLOTS")
    scale = {f"ot-engine-{slot}" for slot in slots}
    overlay = set(compose["deploy/compose/docker-compose.engine-scale.yml"]) & {
        n for n in every if n.startswith("ot-engine-")
    }
    if scale != overlay:
        out["ENGINE_SCALE_SLOTS"] = (
            f"slots name {sorted(scale)}, the overlay defines {sorted(overlay)}"
        )
    hosts = re.search(
        r"LIVE_ENGINE_HOSTS = \[([^\]]*)\]", drift.read(root, "frontend/vite.config.ts")
    )
    assert hosts, "frontend/vite.config.ts no longer defines LIVE_ENGINE_HOSTS"
    vite = set(re.findall(r"'(ot-engine-[a-z]+)'", hosts[1]))
    if vite != scale:
        out["LIVE_ENGINE_HOSTS"] = f"vite names {sorted(vite)}, the slots are {sorted(scale)}"

    targets = _prometheus_hosts(root)
    for name in sorted(targets - every):
        out[f"prometheus:unknown-target:{name}"] = f"{name} is no compose service"
    for name in SERVES_METRICS:
        if name not in targets:
            out[f"prometheus:unscraped-engine:{name}"] = (
                f"{name} serves /metrics and is not a target"
            )
    return out


def _prometheus_hosts(root: Path) -> set[str]:
    """Every host Prometheus scrapes: a static target's host and every DNS-discovered name."""
    cfg = yaml.safe_load(drift.read(root, "deploy/monitoring/prometheus/prometheus.yml"))
    hosts: set[str] = set()
    for job in cfg["scrape_configs"]:
        for static in job.get("static_configs", []):
            hosts.update(target.rsplit(":", 1)[0] for target in static["targets"])
        for dns in job.get("dns_sd_configs", []):
            hosts.update(dns["names"])
    return hosts


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    copied: Path = drift.copy_files(
        ROOT, tmp_path, [*drift.compose_files(ROOT), "deploy/compose/overlays.tsv", *FILES]
    )
    return copied


def test_every_hand_list_of_services_matches_compose() -> None:
    assert len(drift.compose_files(ROOT)) > 30
    drift.assert_known_drift(findings(ROOT), KNOWN_DRIFT)


def _fixed(root: Path) -> dict[str, str]:
    return {k: v for k, v in findings(root).items() if k not in KNOWN_DRIFT}


def test_a_docker_exec_on_an_unknown_container_is_reported(tree: Path) -> None:
    (tree / "scripts").mkdir(exist_ok=True)
    (tree / "scripts" / "planted.sh").write_text("docker exec -it opentranscribe-backnd ls\n")
    assert "container:scripts/planted.sh:opentranscribe-backnd" in findings(tree)


@pytest.mark.parametrize(
    ("rel", "old", "new", "key"),
    [
        (
            "scripts/cli/opentr-fresh.sh",
            "celery-cloud-asr-worker celery-nlp-worker celery-embedding-worker celery-beat\n    frontend",
            "celery-nlp-worker celery-embedding-worker celery-beat\n    frontend",
            "FRESH_NAMED_SERVICES",
        ),
        (
            "scripts/cli/opentr-fresh.sh",
            "    celery-worker-gpu-scaled internal-rpc\n)",
            "    celery-worker-gpu-scaled\n)",
            "FRESH_BAKED_SERVICES",
        ),
        (
            "scripts/lib/restart-services.sh",
            "flower internal-rpc",
            "flower",
            "restart_backend_services",
        ),
        (
            "scripts/lib/common.sh",
            "celery-embedding-worker celery-beat; then",
            "celery-embedding-worker; then",
            "omits:scripts/lib/common.sh:celery-beat",
        ),
        (
            "scripts/lib/engine-scale.sh",
            "ENGINE_SCALE_SLOTS=(b c d)",
            "ENGINE_SCALE_SLOTS=(b c d e)",
            "ENGINE_SCALE_SLOTS",
        ),
        (
            "frontend/vite.config.ts",
            "'ot-engine-d']",
            "'ot-engine-d', 'ot-engine-e']",
            "LIVE_ENGINE_HOSTS",
        ),
        (
            "deploy/monitoring/prometheus/prometheus.yml",
            "- celery-redaction\n        type: A",
            "- celery-redactor\n        type: A",
            "prometheus:unknown-target:celery-redactor",
        ),
    ],
)
def test_a_planted_difference_is_reported(
    tree: Path, rel: str, old: str, new: str, key: str
) -> None:
    assert _fixed(tree) == {}
    drift.plant(tree, rel, old, new)
    assert key in _fixed(tree)
