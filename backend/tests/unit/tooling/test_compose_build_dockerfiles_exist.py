"""Every compose ``build`` block names a Dockerfile that exists (K8S-F1b).

ROOT-3 renamed ``docs-site/Dockerfile`` to ``docs-site/Dockerfile.prod`` and three ``docs`` build
blocks still said ``Dockerfile``, so a docs image build failed. Compose resolves ``context``
against the project directory (the folder of the root ``docker-compose.yml``; ``opentr.sh`` runs
from there, so overlays under ``deploy/compose/`` are relative to the repo root, not to
themselves) and ``dockerfile`` against the context. Read as YAML, so no Docker CLI is needed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[4]


def _compose_files() -> list[Path]:
    folders = [REPO_ROOT, REPO_ROOT / "deploy" / "compose"]
    return sorted(p for folder in folders for p in folder.rglob("docker-compose*.yml"))


def missing_dockerfiles(doc: dict[str, Any], project_dir: Path = REPO_ROOT) -> list[str]:
    """``service: context/dockerfile`` for each build whose Dockerfile is not on disk."""
    missing = []
    for name, service in (doc.get("services") or {}).items():
        build = (service or {}).get("build")
        if build is None:
            continue
        spec = {"context": build} if isinstance(build, str) else build
        if "context" not in spec:  # a partial override: the base file's build supplies both
            continue
        context = project_dir / spec.get("context", ".")
        dockerfile = spec.get("dockerfile", "Dockerfile")
        if not (context / dockerfile).is_file():
            missing.append(f"{name}: {spec.get('context', '.')}/{dockerfile}")
    return missing


def test_a_build_naming_a_renamed_dockerfile_is_reported() -> None:
    stale = {
        "services": {"docs": {"build": {"context": "./docs-site", "dockerfile": "Dockerfile"}}}
    }
    assert missing_dockerfiles(stale) == ["docs: ./docs-site/Dockerfile"]
    fixed = {
        "services": {"docs": {"build": {"context": "./docs-site", "dockerfile": "Dockerfile.prod"}}}
    }
    assert missing_dockerfiles(fixed) == []


def test_every_compose_build_names_a_dockerfile_that_exists() -> None:
    files = _compose_files()
    assert len(files) > 10
    stale = {
        f"{path.relative_to(REPO_ROOT)} {entry}"
        for path in files
        for entry in missing_dockerfiles(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    }
    assert not stale, sorted(stale)
