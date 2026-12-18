"""The worktree each system runs from, and the ``.env`` that makes a v0.7.0 system what it claims.

v0.7.0's containers read ``ENGINE_DIARIZER_BACKEND``, ``WHISPER_COMPUTE_TYPE`` and friends only through
``env_file`` (no ``environment:`` passthrough at ``b4df535d1``), so the three v0.7.0 systems cannot share
one worktree: each gets its own detached worktree under ``.claude/worktrees/`` and its own real ``.env``.

The ``.env`` is created by copying the owner's ``.env`` byte for byte (never read into a log, never
printed, mode 0600, refused unless git ignores it) and then setting the system's lines. Nothing from
it is ever staged: the worktree's ``.gitignore`` covers ``.env``.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path

from paper_bench.steps import Context, Step, StepError
from paper_bench.systems import V070_COMMIT, SystemSpec

_KEY = re.compile(r'^\s*#?\s*([A-Za-z_][A-Za-z0-9_]*)\s*=')


def upsert_env(text: str, wanted: Mapping[str, str | None]) -> str:
    """``text`` with each wanted key set once; ``None`` removes the key (assignment or comment).

    Every existing line for a key (active or commented out) is replaced by one assignment in the
    position of the first, or dropped when the value is ``None``; absent keys are appended.
    """
    out: list[str] = []
    placed: set[str] = set()
    for line in text.splitlines():
        match = _KEY.match(line)
        key = match.group(1) if match else None
        if key is None or key not in wanted:
            out.append(line)
            continue
        value = wanted[key]
        if value is not None and key not in placed:
            out.append(f'{key}={value}')
        placed.add(key)
    out += [f'{k}={v}' for k, v in wanted.items() if k not in placed and v is not None]
    return '\n'.join(out) + '\n'


def system_ref(spec: SystemSpec, freeze_tag: str | None) -> str:
    """The commit-ish a system's worktree is detached at."""
    if spec.is_v070:
        return str(V070_COMMIT)
    if not freeze_tag:
        raise StepError(f'system {spec.id} needs --freeze-tag (the annotated paper/v080-sut-* tag)')
    return freeze_tag


def _git(*args: str, cwd: Path) -> str:
    done = subprocess.run(
        ['git', *args], cwd=cwd, capture_output=True, text=True, timeout=60, check=False
    )
    if done.returncode != 0:
        raise StepError(f'git {" ".join(args)}: {done.stderr.strip()}')
    return done.stdout.strip()


def worktree_step(spec: SystemSpec, worktree: Path, main: Path, ref: str | None) -> Step:
    """Create the system's detached worktree when it is missing; refuse one at another commit."""
    shown = ref or '<paper freeze tag>'

    def ensure(_: Context) -> None:
        want = system_ref(spec, ref)
        if not worktree.is_dir():
            worktree.parent.mkdir(parents=True, exist_ok=True)
            _git('worktree', 'add', '--detach', str(worktree), want, cwd=main)
        have = _git('rev-parse', 'HEAD', cwd=worktree)
        pinned = _git('rev-parse', f'{want}^{{commit}}', cwd=main)
        if have != pinned:
            raise StepError(
                f'{worktree} is at {have[:12]}, system {spec.id} needs {want} ({pinned[:12]})'
            )

    return Step(
        f'worktree-{worktree.name} (git worktree add --detach {worktree} {shown} if missing)',
        call=ensure,
    )


def prepare_env(worktree: Path, source: Path, wanted: Mapping[str, str | None]) -> None:
    """Give ``worktree`` a real ``.env`` that is ``source`` with ``wanted`` applied.

    A symlink (opentr.sh links the main checkout's file into a worktree that has none) is replaced,
    never written through, so the owner's own ``.env`` is never touched.
    """
    target = worktree / '.env'
    ignored = subprocess.run(
        ['git', 'check-ignore', '-q', '.env'], cwd=worktree, timeout=30, check=False
    )
    if ignored.returncode != 0:
        raise StepError(
            f'{target} is not git-ignored: refusing to put a copy of the owner .env there'
        )
    if target.is_symlink() or not target.exists():
        if not source.is_file():
            raise StepError(f'{source} (the .env to copy) does not exist; create {target} yourself')
        target.unlink(missing_ok=True)
        shutil.copyfile(source, target)
    target.chmod(0o600)
    target.write_text(upsert_env(target.read_text(encoding='utf-8'), wanted), encoding='utf-8')


def env_file_step(spec: SystemSpec, worktree: Path, source: Path) -> Step | None:
    """The step that writes the system's ``.env`` lines, or ``None`` for a system with none."""
    if not spec.env_file:
        return None
    keys = ', '.join(f'{k}={"<removed>" if v is None else v}' for k, v in spec.env_file.items())
    return Step(
        f'env-file-{spec.id} ({worktree}/.env from {source}: {keys})',
        call=lambda _: prepare_env(worktree, source, spec.env_file),
    )
