"""A throwaway git tree with its own move ledger, for the tests of ``scripts/dev/apply-move-map.py``.

Every test builds the smallest tree that shows one behaviour and runs the real tool on it,
through the same ``main`` the command line calls.
"""

from __future__ import annotations

import contextlib
import importlib
import io
import subprocess
import sys
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[4]
TOOL_DIR = REPO_ROOT / "scripts" / "dev"
INVENTORY = "docs/design/repo-hardening/inventory"
#: Written out here, not imported: the tests pin the one header every ledger file has.
HEADER = "old_path\tnew_path\taction\twork_item\tcontract_row\tself_paths\tstatus\treason"
#: The work item every test ledger uses unless the test is about work items.
ITEM = "LANE-1"


def tool(module: str) -> ModuleType:
    """A module of the tool's package (``scripts/dev/move_map``), as the entry script imports it."""
    if str(TOOL_DIR) not in sys.path:
        sys.path.insert(0, str(TOOL_DIR))
    return importlib.import_module(f"move_map.{module}")


class Tree:
    """A git repository under ``root`` whose files and ledger a test writes."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.git("init", "--quiet")

    def git(self, *arguments: str) -> str:
        done = subprocess.run(
            ["git", *arguments], cwd=self.root, capture_output=True, text=True, check=True
        )
        return done.stdout

    def write(self, files: dict[str, str]) -> None:
        """Create or replace files and add them to the index (the tool reads ``git ls-files``)."""
        for path, text in files.items():
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_text(text, encoding="utf-8")
        self.git("add", "--all")

    def ledger(self, moves: dict[str, str], name: str = "move-map.tsv", item: str = ITEM) -> None:
        """Write one ledger file: a move row per entry (``DELETE`` and ``keep`` as targets too)."""
        lines = [HEADER]
        for old, new in moves.items():
            action = new if new in ("keep", "DELETE") else "move"
            lines.append("\t".join([old, new, action, item, "-", "-", "proposed", "-"]))
        self.write({f"{INVENTORY}/{name}": "\n".join(lines) + "\n"})

    def run(self, *arguments: str) -> tuple[int, str]:
        """Run the tool in this tree: its exit code and what it printed."""
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            code = tool("cli").main(["--repo", str(self.root), *arguments], "")
        return code, printed.getvalue()

    def read(self, path: str) -> str:
        return (self.root / path).read_text(encoding="utf-8")

    def tracked(self) -> set[str]:
        return {
            path for path in self.git("ls-files").splitlines() if not path.startswith(INVENTORY)
        }

    def renames(self) -> list[str]:
        """``old -> new`` for every rename staged in the index since the last commit."""
        status = self.git("diff", "--cached", "--name-status", "--find-renames=100%", "HEAD")
        return [" -> ".join(line.split("\t")[1:]) for line in status.splitlines() if line[0] == "R"]


def after_move(root: Path, moves: dict[str, str], files: dict[str, str], holder: str) -> str:
    """The text of ``holder`` after the tool applied ``moves`` to a tree of ``files``.

    A moved file that a test does not write is created empty. ``holder`` is named by the path
    it has BEFORE the move; when it moves itself, its text is read from the new path.
    """
    tree = Tree(root)
    tree.write(dict.fromkeys(moves, "") | files)
    tree.ledger(moves)
    code, printed = tree.run("--rows", ITEM)
    assert code == 0, printed
    return tree.read(moves.get(holder, holder))
