"""The offline uninstaller reads the images it removes from the compose files (plan 11, CTR-3).

``scripts/ops/uninstall-offline-package.sh`` typed the image references out twice (the prompt and
the removal list). A pin bump then left it removing images the install no longer has and keeping
the ones it has. It now asks Compose (``docker compose config --images``).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
SCRIPT = "scripts/ops/uninstall-offline-package.sh"


def base_repositories() -> set[str]:
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    refs = re.findall(r"^\s*image:\s*(\S+)", text, re.M)
    return {re.split(r"[:@$]", r, maxsplit=1)[0] for r in refs if not r.startswith("$")}


def hand_typed(text: str) -> list[str]:
    return sorted(repo for repo in base_repositories() if re.search(rf"\b{re.escape(repo)}:", text))


def test_the_uninstaller_names_no_image_by_hand():
    text = (ROOT / SCRIPT).read_text(encoding="utf-8")
    assert "config --images" in text
    assert not hand_typed(text), f"{SCRIPT} types these out: {hand_typed(text)}"


def test_the_check_can_fire():
    assert {"postgres", "redis"} <= base_repositories()
    assert hand_typed('echo "  - postgres:17.12-alpine"') == ["postgres"]
