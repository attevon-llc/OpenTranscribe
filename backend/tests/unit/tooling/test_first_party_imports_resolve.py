"""Every import of ``app.*`` in ``backend/`` and ``scripts/`` names a module that exists.

A module move rewrites imports across the tree; one it misses fails only when that line runs,
and a function-level import may run in no test at all. This reads every tracked Python file's
syntax tree instead (docs/design/repo-hardening/06-backend-code-structure.md, BE-6):

* ``import app.a.b`` and ``from app.a.b import x``: ``app.a.b`` is a module or a package;
* the parent form ``from app.a import b``: ``b`` is a submodule of ``app.a`` or a name its
  ``__init__.py`` binds (a text search for ``app.a.b`` does not see this form);
* relative imports inside ``backend/app`` are resolved from the importing file first.
"""

from __future__ import annotations

import ast
import subprocess
from pathlib import Path

from tests.fixtures.repo_scan import cached_scan

REPO = Path(__file__).resolve().parents[4]
BACKEND = REPO / "backend"
SCANNED = ("backend", "scripts")
# Generated protobuf modules import each other by a path the generator owns.
SKIPPED_PARTS = ("backend/app/engine_client/_gen/",)
#: (file, module) pairs that name a module of the v0.7.0 tree on purpose: the script runs in
#: the v0.7.0 backend image (its module docstring says so), where that module still exists.
RUNS_IN_V070_TREE = {
    ("scripts/bench/speaker_bank/producers/v070_native.py", "app.transcription"),
    ("scripts/bench/speaker_bank/producers/v070_pyannote.py", "app.transcription.diarizer"),
    ("scripts/bench/pii_oracle/dump_patterns.py", "app.services.redaction.detectors"),
    ("scripts/bench/pii_oracle/gliner_real.py", "app.services.redaction.detectors"),
}


def tracked_python_files() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "-z", "--", *(f"{top}/**.py" for top in SCANNED)],
        cwd=REPO,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [REPO / rel for rel in out.split("\0") if rel and not rel.startswith(SKIPPED_PARTS)]


def module_path(dotted: str) -> Path | None:
    """The file or folder of ``app.a.b``, or None when there is none.

    A package is its ``__init__.py`` when it has one, else its folder: several packages here
    are namespace packages.
    """
    base = BACKEND.joinpath(*dotted.split("."))
    if base.with_suffix(".py").is_file():
        return base.with_suffix(".py")
    if (base / "__init__.py").is_file():
        return base / "__init__.py"
    return base if base.is_dir() else None


def bound_names(init_file: Path) -> set[str] | None:
    """Names a package ``__init__`` binds at module level; None when it cannot be listed."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(init_file.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom | ast.Import):
            if any(alias.name == "*" for alias in node.names):
                return None
            names.update((alias.asname or alias.name).split(".")[0] for alias in node.names)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            if node.name == "__getattr__":
                return None
            names.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
    return names


def absolute_module(node: ast.ImportFrom, file: Path) -> str | None:
    """The dotted module an ``ImportFrom`` names, with a relative one resolved from ``file``."""
    if node.level == 0:
        return node.module
    if BACKEND / "app" not in file.parents:
        return None
    package = list(file.relative_to(BACKEND).parent.parts)
    if node.level - 1 > len(package):
        return None
    base = package[: len(package) - (node.level - 1)]
    return ".".join([*base, *(node.module.split(".") if node.module else [])])


def unresolved_imports(file: Path) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
        targets: list[tuple[str, str | None]]
        if isinstance(node, ast.Import):
            targets = [(alias.name, None) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            module = absolute_module(node, file)
            targets = [(module, alias.name) for alias in node.names] if module else []
        else:
            continue
        for module, name in targets:
            if module != "app" and not module.startswith("app."):
                continue
            if (file.relative_to(REPO).as_posix(), module) in RUNS_IN_V070_TREE:
                continue
            where = f"{file.relative_to(REPO)}:{node.lineno}"
            path = module_path(module)
            if name and name != "*" and module_path(f"{module}.{name}") is not None:
                continue
            if path is None:
                found.append(f"{where}: no module {module}")
            elif name and name != "*" and path.suffix != ".py":
                found.append(f"{where}: namespace package {module} has no submodule {name}")
            elif name and name != "*" and path.name == "__init__.py":
                names = bound_names(path)
                if names is not None and name not in names:
                    found.append(f"{where}: {module} has no submodule or name {name}")
    return found


def test_every_first_party_import_resolves() -> None:
    files = tracked_python_files()
    # A wrong glob would make this pass over nothing.
    assert len(files) > 3000, f"only {len(files)} Python files scanned"
    found = cached_scan(
        f"{__name__}.unresolved",
        lambda: [line for file in files for line in unresolved_imports(file)],
    )
    assert found == [], "imports of app.* that name nothing:\n" + "\n".join(found)
