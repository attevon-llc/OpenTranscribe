"""Argument handling shared by ``score_asr_parity.py`` and ``score_diar_parity.py``.

Scoring only: both CLIs exit 0 on success whatever the numbers are (the pass/fail gate is
``scripts/bench/parity_gate.py``), 2 on bad input (a missing recording, mixed systems, a malformed
document).
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from parity.report import dumps
from parity.schema import Hypothesis, Reference, SchemaError, load_hypotheses, load_references

EXIT_INPUT = 2


class InputError(Exception):
    """Bad CLI input; reported on stderr with exit code 2."""


def build_parser(
    description: str, extra_args: Callable[[argparse.ArgumentParser], None] | None = None
) -> argparse.ArgumentParser:
    """Build the parser shared by the scoring CLIs, adding ``extra_args`` when given."""
    ap = argparse.ArgumentParser(description=description)
    ap.add_argument('--hyp', type=Path, required=True, help='ot-parity-hyp/v1 file or directory')
    ap.add_argument('--ref', type=Path, required=True, help='ot-parity-ref/v1 file or directory')
    ap.add_argument('--out', type=Path, required=True, help='ot-parity-score/v1 file to write')
    ap.add_argument(
        '--recordings',
        help='comma-separated recording ids to score (default: every hypothesis in --hyp)',
    )
    if extra_args:
        extra_args(ap)
    return ap


def load_pairs(
    hyp_source: Path, ref_source: Path, recordings: str | None
) -> tuple[str, dict[str, tuple[Reference, Hypothesis]]]:
    """Load and pair hypotheses with references; return ``(system label, id -> (ref, hyp))``."""
    wanted = {r for r in recordings.split(',') if r} if recordings else None
    hyps = load_hypotheses(hyp_source, wanted)
    ids = sorted(wanted if wanted is not None else hyps)
    refs = load_references(ref_source, set(ids))
    missing_hyp = [i for i in ids if i not in hyps]
    missing_ref = [i for i in ids if i not in refs]
    if missing_hyp or missing_ref:
        raise InputError(f'missing hypotheses {missing_hyp}, missing references {missing_ref}')
    if not ids:
        raise InputError('no recordings to score')
    systems = {hyps[i].system for i in ids}
    if len(systems) != 1:
        raise InputError(f'hypotheses come from several systems: {sorted(systems)}')
    return systems.pop(), {i: (refs[i], hyps[i]) for i in ids}


def run(
    description: str,
    argv: Sequence[str] | None,
    score: Callable[[str, dict, argparse.Namespace], dict],
    extra_args: Callable[[argparse.ArgumentParser], None] | None = None,
) -> int:
    """Parse arguments, load pairs, call ``score(system, pairs, args)``, write the document."""
    args = build_parser(description, extra_args).parse_args(argv)
    try:
        system, pairs = load_pairs(args.hyp, args.ref, args.recordings)
        doc = score(system, pairs, args)
    except (InputError, SchemaError, OSError, ValueError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return EXIT_INPUT
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(dumps(doc), encoding='utf-8')
    return 0
