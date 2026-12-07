"""Steps a leg is made of, and the runner that prints or executes them.

A leg is a list of ``Step`` values built by pure functions (``plan.py``), so ``--dry-run`` prints
exactly what a real run executes and a unit test can assert on the commands. Every step is
bounded by a timeout (an unbounded wait is a bug), runs in its own environment overlay, and may
capture its stdout into the run context for later steps (``{db_container}`` and friends).
"""

from __future__ import annotations

import os
import shlex
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

Context = dict[str, str]


class StepError(RuntimeError):
    """A step exited non-zero or timed out; the message names the step and its command."""


@dataclass(frozen=True, slots=True)
class Step:
    """One command (``argv``) or one in-process action (``call``) of a leg."""

    name: str
    argv: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    timeout_s: int = 600
    cwd: Path | None = None
    capture: str | None = None
    call: Callable[[Context], None] | None = None
    sampled: bool = False
    #: Exit codes treated as success (the engine fallback exit 3 is a failure, not listed).
    ok_codes: tuple[int, ...] = (0,)

    def render(self) -> str:
        """The command as a shell line, ``VAR=value`` overlay first, for the dry-run listing."""
        if self.call is not None:
            return f'[python] {self.name}'
        overlay = ' '.join(f'{k}={shlex.quote(v)}' for k, v in sorted(self.env.items()))
        where = f'(cd {self.cwd}) ' if self.cwd else ''
        return f'{where}{overlay} {shlex.join(self.argv)}'.strip()


class _Defaulting(dict[str, str]):
    def __missing__(self, key: str) -> str:
        return '{' + key + '}'


def substitute(text: str, ctx: Context) -> str:
    """Fill ``{key}`` placeholders from the context; an unknown key is left as written."""
    return text.format_map(_Defaulting(ctx))


class Runner:
    """Executes steps in order; with ``dry_run`` prints them and runs nothing."""

    def __init__(
        self,
        dry_run: bool,
        out: Callable[[str], None] = print,
        sampler_factory: Callable[[], Any] | None = None,
    ):
        """Choose dry-run or real execution, where output goes and how a sampler is built."""
        self.dry_run = dry_run
        self.out = out
        self.ctx: Context = {}
        self.sampler_factory = sampler_factory
        self.samplers: list[Any] = []
        #: Exit code of every command step that ran, by step name (a later step of the same name wins).
        self.exit_codes: dict[str, int] = {}

    def run(self, steps: list[Step]) -> None:
        """Run ``steps`` in order; the first failure raises ``StepError``."""
        for step in steps:
            self._one(step)

    def _one(self, step: Step) -> None:
        argv = tuple(substitute(a, self.ctx) for a in step.argv)
        shown = Step(step.name, argv, step.env, step.timeout_s, step.cwd, call=step.call)
        self.out(f'+ {shown.render()}')
        if self.dry_run:
            return
        if step.call is not None:
            step.call(self.ctx)
            return
        sampler = self.sampler_factory() if step.sampled and self.sampler_factory else None
        if sampler:
            sampler.start()
        try:
            result = subprocess.run(
                argv,
                cwd=step.cwd,
                env={**os.environ, **step.env},
                capture_output=step.capture is not None,
                text=True,
                timeout=step.timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise StepError(
                f'{step.name}: timed out after {step.timeout_s}s: {shown.render()}'
            ) from exc
        finally:
            if sampler:
                sampler.stop()
                self.samplers.append(sampler)
        self.exit_codes[step.name] = result.returncode
        if result.returncode not in step.ok_codes:
            raise StepError(f'{step.name}: exit {result.returncode}: {shown.render()}')
        if step.capture:
            self.ctx[step.capture] = (result.stdout or '').strip()
