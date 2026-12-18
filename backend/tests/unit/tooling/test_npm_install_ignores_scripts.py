"""Every npm install that feeds a shipped artifact must run with ``--ignore-scripts``.

Lifecycle scripts (``preinstall``/``install``/``postinstall``/``prepare``) of every dependency
run with the build's privileges during ``npm ci``: in an image build, with the registry cache
and build secrets in reach, and in CI, with the job's token. The 2025-2026 npm worms
(Shai-Hulud and its successors) spread through exactly that hook. npm's own documentation for
the ``ignore-scripts`` config says the flag stops ``npm install`` and ``npm ci`` from running
the scripts of the package and of its dependencies; the scripts the project itself names
(``npm run build`` and its ``prebuild``/``postbuild``) still run, because they are invoked
explicitly.

Neither lockfile needs an install script today: ``frontend/package-lock.json`` has one
``hasInstallScript`` package, the optional macOS-only ``fsevents``, and
``docs-site/package-lock.json`` adds ``core-js`` (a donation banner) and ``@swc/core`` (its
native binding arrives as an optional dependency and is loaded without the script). A package
that genuinely needs a script later must be rebuilt explicitly (``npm rebuild <pkg>``) after the
install, not by dropping this flag.

Scope: Dockerfiles, workflows, composite actions, the release scripts and the pre-commit
hooks that install for the same builds. ``npm install --package-lock-only`` only rewrites the
lockfile and runs nothing, so it is allowed.

Static by construction: reads files, no npm, no network. Each detector has a must-fire and a
must-stay-clean case so a pattern that matches nothing cannot pass as a clean tree.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]

#: Roots scanned, as (directory, glob) pairs relative to the repo root.
SCAN_GLOBS: tuple[tuple[str, str], ...] = (
    (".", "**/Dockerfile*"),
    (".github/workflows", "*.yml"),
    (".github/actions", "**/action.yml"),
    ("scripts/release", "**/*.sh"),
    ("scripts/release-tests", "**/*.sh"),
    (".", ".pre-commit-config.yaml"),
)

#: A directory that is never a source of project files.
SKIP_PARTS = {"node_modules", ".git", ".claude", "venv", ".venv", "build", "dist"}

#: Files that must be scanned, so a glob that stops matching cannot make this test vacuous.
REQUIRED_FILES = (
    "frontend/Dockerfile.prod",
    "frontend/Dockerfile.dev",
    "docs-site/Dockerfile.prod",
    ".github/actions/setup-frontend-node/action.yml",
    ".github/workflows/release-validate.yml",
    ".pre-commit-config.yaml",
)

#: One install command up to the end of its shell segment.
_INSTALL = re.compile(r"\bnpm\s+(?:ci|install|i|add)\b(?P<args>[^&|;\n]*)")


def _logical_lines(text: str) -> list[tuple[int, str]]:
    """Join backslash-continued lines; drop whole-line comments and trailing ``# ...``."""
    out: list[tuple[int, str]] = []
    pending = ""
    start = 0
    for number, raw in enumerate(text.splitlines(), start=1):
        if not pending:
            start = number
        line = raw.rstrip()
        if line.endswith("\\"):
            pending += line[:-1] + " "
            continue
        full = pending + line
        pending = ""
        stripped = full.lstrip()
        if stripped.startswith("#"):
            continue
        out.append((start, re.sub(r"\s#\s.*$", "", full)))
    if pending:
        out.append((start, pending))
    return out


def _inside_backticks(line: str, index: int) -> bool:
    """True when ``index`` sits in a backtick-quoted prose span (docs, descriptions)."""
    return line[:index].count("`") % 2 == 1


def offending_installs(text: str) -> list[tuple[int, str]]:
    """Return (line, command) for every install in ``text`` without ``--ignore-scripts``."""
    found: list[tuple[int, str]] = []
    for number, line in _logical_lines(text):
        for match in _INSTALL.finditer(line):
            if _inside_backticks(line, match.start()):
                continue
            args = match.group("args")
            if "--ignore-scripts" in args or "--package-lock-only" in args:
                continue
            found.append((number, match.group(0).strip()))
    return found


def _tracked_files(root: Path) -> set[str]:
    """Repo-relative paths git tracks. The scan is about what ships, so an ignored checkout of
    another project (``reference_repos/``) or a build leftover must not be read."""
    out = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True, timeout=60
    ).stdout.decode()
    return {name for name in out.split("\0") if name}


def _scanned_files(root: Path = REPO_ROOT) -> list[Path]:
    tracked = _tracked_files(root)
    files: set[Path] = set()
    for directory, pattern in SCAN_GLOBS:
        for path in (root / directory).glob(pattern):
            relative = path.relative_to(root)
            if (
                path.is_file()
                and relative.as_posix() in tracked
                and not SKIP_PARTS.intersection(relative.parts)
            ):
                files.add(path)
    return sorted(files)


def test_only_tracked_files_are_scanned(tmp_path: Path) -> None:
    """Must-fire: an untracked Dockerfile (a gitignored checkout of another project) is not read,
    and a tracked one is."""
    git = ["git", "-C", str(tmp_path)]
    subprocess.run([*git, "init", "-q"], check=True)
    (tmp_path / "Dockerfile").write_text("RUN npm ci\n", encoding="utf-8")
    (tmp_path / "vendored").mkdir()
    (tmp_path / "vendored" / "Dockerfile").write_text("RUN npm ci\n", encoding="utf-8")
    subprocess.run([*git, "add", "Dockerfile"], check=True)

    assert [p.relative_to(tmp_path).as_posix() for p in _scanned_files(tmp_path)] == ["Dockerfile"]


def test_detector_fires_on_a_bare_install() -> None:
    bad = "RUN --mount=type=cache,target=/root/.npm npm ci\n"
    assert offending_installs(bad) == [(1, "npm ci")]
    assert offending_installs("run: npm ci && npm run build\n") == [(1, "npm ci")]
    assert offending_installs("RUN HOME=/h su-exec node npm ci \\\n    && mkdir x\n") == [
        (1, "npm ci")
    ]
    assert offending_installs("npm install --silent\n") == [(1, "npm install --silent")]


def test_detector_stays_quiet_on_safe_forms() -> None:
    ok = (
        "RUN npm ci --ignore-scripts\n"
        "RUN npm ci --ignore-scripts --no-audit && npm run build\n"
        "RUN HOME=/h su-exec node npm ci \\\n    --ignore-scripts \\\n    && mkdir x\n"
        "(cd frontend && npm install --package-lock-only --silent)\n"
        "# npm ci mentioned in a comment\n"
        "description: Run `npm ci` in the directory after setup\n"
        "RUN npm run build  # not an install\n"
    )
    assert offending_installs(ok) == []


def test_required_files_are_in_scope() -> None:
    scanned = {path.relative_to(REPO_ROOT).as_posix() for path in _scanned_files()}
    missing = [name for name in REQUIRED_FILES if name not in scanned]
    assert not missing, f"not scanned: {missing}"


def test_every_shipped_build_installs_with_ignore_scripts() -> None:
    problems: list[str] = []
    installs = 0
    for path in _scanned_files():
        text = path.read_text(encoding="utf-8")
        installs += len(_INSTALL.findall(text))
        for line, command in offending_installs(text):
            problems.append(f"{path.relative_to(REPO_ROOT)}:{line}: `{command}`")
    assert installs, "no npm install found anywhere; the scan is looking in the wrong places"
    assert not problems, (
        "npm install/ci without --ignore-scripts (a dependency's lifecycle script would run "
        "with the build's privileges):\n  " + "\n  ".join(problems)
    )
