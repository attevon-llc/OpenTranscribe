"""Call every engine role the way the app calls it, and say which one is broken.

``ot-engine healthcheck --ready`` says the models are verified and loaded. It said so in
an integration run (2026-12) while ``POST /v1/embeddings`` answered 503 to every call (a model that could not
load into device memory) and the toxicity models were not served at all; the integration phase
then spent 900 s per test waiting for search chunks. This probe is the check that would have
named the roles in about a minute: it runs inside the stack's backend container and calls
embeddings, rerank, toxicity, PII (with and without the span model) and a short
transcribe+diarize job through the app's own client code (``engine_role_calls``).

Each role is reported on its own (role, status, code, the engine's error text, latency):

* ``ok``: the call returned a usable answer;
* ``failed``: the call raised (the engine's own text is kept) or outlived its budget;
* ``not_served``: ``Admin.Capacity`` does not advertise the role. Fatal when the app is
  configured to use it (``required``), reported only otherwise;

The probe passes only when no role failed or is missing-but-required and at least one role
answered ok; a probe that called nothing never passes.

Usage (inside the backend container)::

    python -m app.scripts.engine_role_probe [--strict] [--audio WAV] [--json]

``--strict`` requires every role the engine serves for the app (the engine is in every
stack); without it the DB-backed settings decide which roles the app uses. Exit codes: 0 pass,
1 a role is broken or missing.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from app.engine_client.client import get_client
from app.engine_client.errors import EngineError
from app.scripts import engine_role_calls as calls
from app.scripts.cli_db import release_cli_statement_timeout

#: Wall clock one role may take, whatever its own deadlines add up to.
ROLE_BUDGET_S: Final = 60.0
#: Longest engine text kept in a report line.
_ERROR_CHARS: Final = 400

OK, FAILED, NOT_SERVED = "ok", "failed", "not_served"


@dataclass(frozen=True)
class RoleResult:
    """The outcome of one role."""

    role: str
    status: str
    required: bool
    code: str = ""
    error: str = ""
    latency_s: float = 0.0
    detail: str = ""


@dataclass(frozen=True)
class ProbeConfig:
    """Which optional roles the app uses (the transcribe+diarize job always runs)."""

    embeddings: bool
    rerank: bool
    redaction: bool
    gliner: bool

    @classmethod
    def from_flags(
        cls, *, strict: bool, embeddings: bool, rerank: bool, redaction: bool, gliner: bool
    ) -> ProbeConfig:
        """The roles to require: all but the span model when ``strict``, else the app's own."""
        return cls(
            embeddings=strict or embeddings,
            rerank=strict or rerank,
            redaction=strict or redaction,
            gliner=gliner,
        )


@dataclass(frozen=True)
class _Role:
    name: str
    features: tuple[str, ...]
    required: bool
    call: Callable[[], str]


def resolve_config(*, strict: bool) -> ProbeConfig:
    """Read what the app uses from its settings (the DB-backed ones through a short session)."""
    from app.core.config import settings
    from app.db.session_utils import session_scope
    from app.services.chat.reranker_probe import rerank_enabled
    from app.services.embeddings.types import PROVIDER_REMOTE
    from app.services.redaction.config import redaction_is_in_use
    from app.services.system.system_settings_service import get_setting_bool

    with session_scope() as db:
        redaction = redaction_is_in_use(db)
        gliner = get_setting_bool(db, "redaction.pii_use_gliner", settings.REDACTION_PII_USE_GLINER)
    return ProbeConfig.from_flags(
        strict=strict,
        embeddings=settings.SEARCH_EMBEDDING_PROVIDER == PROVIDER_REMOTE,
        rerank=rerank_enabled(),
        redaction=redaction,
        gliner=redaction and gliner,
    )


def _roles(config: ProbeConfig, audio: Path | None) -> list[_Role]:
    def transcribe() -> str:
        if audio is None or not audio.is_file():
            raise FileNotFoundError(f"no audio fixture to transcribe: {audio}")
        return calls.call_transcribe_diarize(audio)

    return [
        _Role("embeddings", ("text.embed",), config.embeddings, calls.call_embeddings),
        _Role("rerank", ("text.rerank",), config.rerank, calls.call_rerank),
        _Role("toxicity", ("text.classify",), config.redaction, calls.call_toxicity),
        _Role("pii", ("text.pii",), config.redaction, lambda: calls.call_pii(ner=False)),
        _Role("pii_ner", ("text.pii",), config.gliner, lambda: calls.call_pii(ner=True)),
        _Role(
            "transcribe_diarize", ("jobs.asr", "jobs.diarize", "jobs.assembly"), True, transcribe
        ),
    ]


def _bounded(call: Callable[[], str]) -> tuple[str, BaseException | None]:
    """Run ``call`` on a worker thread; one still running at the budget is abandoned.

    ``Future.exception`` waits at most the budget (concurrent.futures docs) and hands back the
    call's own exception, so no handler here has to be broad. A hung worker is left behind:
    ``__main__`` ends the process with ``os._exit``, which does not join it.
    """
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="engine-role-probe")
    future = pool.submit(call)
    try:
        exc = future.exception(timeout=ROLE_BUDGET_S)
    except TimeoutError:
        return "", TimeoutError(f"no answer within {ROLE_BUDGET_S:g} s")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return ("", exc) if exc is not None else (future.result(), None)


def _code(exc: BaseException) -> str:
    if isinstance(exc, TimeoutError):
        return "timeout"
    return getattr(exc, "reason", "") or getattr(exc, "status", "") or type(exc).__name__


def _run_role(role: _Role, features: frozenset[str]) -> RoleResult:
    missing = [f for f in role.features if f not in features]
    if missing:
        error = f"the engine does not advertise {', '.join(missing)}"
        return RoleResult(role.name, NOT_SERVED, role.required, "UNKNOWN_FEATURE", error)
    started = time.monotonic()
    detail, exc = _bounded(role.call)
    latency = round(time.monotonic() - started, 3)
    if exc is None:
        return RoleResult(role.name, OK, role.required, latency_s=latency, detail=detail)
    text = " ".join(str(exc).split())[:_ERROR_CHARS]
    return RoleResult(role.name, FAILED, role.required, _code(exc), text, latency)


def run_probe(config: ProbeConfig, *, audio: Path | None) -> list[RoleResult]:
    """Call every role the engine advertises and report each one.

    Args:
        config: Which optional roles the app uses (they fail when missing).
        audio: A short WAV for the transcribe+diarize job.

    Returns:
        One result per role, or a single failed ``capacity`` result when the engine's
        advertised features cannot be read.
    """
    try:
        features = get_client().capacity()
    except EngineError as exc:
        return [RoleResult("capacity", FAILED, True, _code(exc), str(exc)[:_ERROR_CHARS])]
    return [_run_role(role, features) for role in _roles(config, audio)]


def passed(results: list[RoleResult]) -> bool:
    """True when no role is broken or missing-but-required and at least one answered."""
    broken = any(r.status == FAILED or (r.status == NOT_SERVED and r.required) for r in results)
    return not broken and any(r.status == OK for r in results)


def _render(results: list[RoleResult]) -> str:
    lines = []
    for r in results:
        tail = r.error or r.detail
        lines.append(f"{r.status:<10} {r.role:<20} {r.code:<18} {r.latency_s:>7.2f}s  {tail}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """Run the probe; print the report; return the exit code."""
    parser = argparse.ArgumentParser(prog="engine_role_probe", description=__doc__)
    parser.add_argument("--strict", action="store_true", help="require every role")
    parser.add_argument("--audio", type=Path, help="short WAV for the transcribe+diarize job")
    parser.add_argument("--json", action="store_true", help="print one JSON document")
    args = parser.parse_args(argv)
    release_cli_statement_timeout()
    results = run_probe(resolve_config(strict=args.strict), audio=args.audio)
    ok = passed(results)
    if args.json:
        print(json.dumps({"passed": ok, "roles": [asdict(r) for r in results]}))
    else:
        print(_render(results))
    return 0 if ok else 1


if __name__ == "__main__":
    _code_out = main()
    sys.stdout.flush()
    # Not sys.exit: it would join a worker abandoned at its budget and hang on a wedged engine.
    os._exit(_code_out)
