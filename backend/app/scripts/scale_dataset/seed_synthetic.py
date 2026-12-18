"""``seed-synthetic``: the public, reproducible seed (plan 7.2).

Generate meetings with ``backend/tests/eval/synthetic``, inject them on the throwaway stack through
``corpus_injection`` (whose indexing task is the production one, so the vectors are real), then
export the result as a bundle. Public and reproducible; the default for CI.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from sqlalchemy.engine import Engine

from app.scripts.scale_dataset.cli_queries import user_id_by_email
from app.scripts.scale_dataset.export_seed import export_from_stack

logger = logging.getLogger(__name__)
SYNTHETIC_SPEAKER_NOTE = (
    "speaker embedding centroids are not part of the bundle: the voiceprint plane is not cloned"
)


class InjectionFailedError(RuntimeError):
    """The corpus injection step returned a non-zero status."""


def inject_synthetic(owner_email: str, seed: str, meetings: int, data_dir: str | None) -> None:
    """Run the corpus injector for the ``synthetic`` corpus, indexing in this process."""
    from app.scripts.corpus_injection.__main__ import main as inject

    argv = [
        "--corpus",
        "synthetic",
        "--user",
        owner_email,
        "--seed",
        seed,
        "--synthetic-meetings",
        str(meetings),
        "--dispatch",
        "eager",
    ]
    if data_dir:
        argv += ["--data-dir", data_dir]
    if inject(argv) != 0:
        raise InjectionFailedError("corpus injection failed; see its log above")


def seed_synthetic(
    engine: Engine,
    client: Any,
    index: str,
    out: Path,
    name: str,
    *,
    owner_email: str,
    seed: str,
    meetings: int,
    data_dir: str | None,
) -> Path:
    """Inject then export; returns the bundle directory."""
    inject_synthetic(owner_email, seed, meetings, data_dir)
    with engine.connect() as conn:
        owner_id = user_id_by_email(conn, owner_email)
    logger.info(SYNTHETIC_SPEAKER_NOTE)
    return export_from_stack(
        engine, client, index, out, name, owner_id=owner_id, source=f"synthetic:{seed}"
    )
