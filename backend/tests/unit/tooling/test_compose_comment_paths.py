"""A compose comment that names a backend module or script must name one that exists (CMP-1).

The comments in the compose files point a reader at the code that explains a setting. After a
module is split or renamed they go stale unnoticed (``erasure_ledger_service.py`` was split into
``ledger.py``, ``ledger_journal.py`` and ``ledger_queries.py``). Paths are read as text, so no
Docker CLI is needed.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
#: ``app/...py`` and ``scripts/...`` names, with or without the ``backend/`` prefix.
_NAMED_PATH = re.compile(r"(?<![\w/.-])((?:backend/)?(?:app|scripts)/[\w/.-]+\.(?:py|sh))\b")


def missing_paths(text: str, root: Path = REPO_ROOT) -> list[str]:
    """The backend or repo paths ``text`` names that do not exist under ``root``."""
    found = []
    for match in _NAMED_PATH.finditer(text):
        name = match.group(1)
        if not any((root / base / name).exists() for base in ("", "backend")):
            found.append(name)
    return found


def _compose_files() -> list[Path]:
    folders = [REPO_ROOT, REPO_ROOT / "deploy" / "compose"]
    return sorted(p for folder in folders for p in folder.rglob("docker-compose*.yml"))


def test_a_comment_naming_a_module_that_was_split_is_reported() -> None:
    stale = "# journal (app/services/privacy/erasure_ledger_service.py) is read here"
    assert missing_paths(stale) == ["app/services/privacy/erasure_ledger_service.py"]
    assert missing_paths("# journal (app/services/privacy/ledger_journal.py)") == []


def test_every_path_a_compose_file_names_exists() -> None:
    files = _compose_files()
    assert len(files) > 10
    stale = {
        f"{path.relative_to(REPO_ROOT)}: {name}"
        for path in files
        for name in missing_paths(path.read_text(encoding="utf-8"))
    }
    assert not stale, sorted(stale)
