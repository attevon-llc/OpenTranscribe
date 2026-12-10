#!/usr/bin/env python3
r"""What mutmut's progress counter adds for the OTHER modules' cached verdicts.

``run-mutation-tests.sh`` cross-checks a run's summary (one line per mutant of the module, from
mutmut's ``Mutant results`` list) against mutmut's own progress counter. But mutmut 3.8.1 prints
that counter over EVERY source file in ``mutants/``, not just the ones the mutant-name glob
selected: ``_run`` calls ``print_stats(source_file_mutation_data_by_path)`` and
``collect_source_file_mutation_data`` loads every file of ``only_mutate`` before it filters
(``mutmut/__main__.py``; the sums are ``mutmut/stats.py:calculate_summary_stats``). So a module
measured after another one in the same ``backend/mutants/`` reports the earlier module's verdicts
in its counter. Measured 2026-12-08, three serial runs without ``--clean`` in between:
dependencies 373/1, then external_token 562/2 (= 373 + 189, 1 + 1), then lifecycle_gates 1018/10
(= 373 + 189 + 456, 1 + 1 + 8), and both later modules were reported NOT MEASURED although each
log was one complete run.

This prints ``<checked> <survived>`` for every ``only_mutate`` file except the module's own, read
through mutmut's own loader and its own summary function, so the caller can subtract exactly what
the counter added. The other files are untouched by a glob-scoped run, so reading them after the
run gives the same numbers as before it.

    mutation_counter_scope.py --mutants-root backend --pyproject backend/pyproject.toml \\
        --module-path app/auth/session.py
"""

from __future__ import annotations

import argparse
import os
import sys
import tomllib
from pathlib import Path


def only_mutate(pyproject: Path) -> list[str]:
    """The source files mutmut loads, from ``[tool.mutmut] only_mutate``."""
    with pyproject.open('rb') as fh:
        return list(tomllib.load(fh)['tool']['mutmut']['only_mutate'])


def other_files_tally(mutants_root: Path, paths: list[str], module_path: str) -> tuple[int, int]:
    """``(checked, survived)`` that mutmut's counter holds for files other than ``module_path``.

    Args:
        mutants_root: The directory holding ``mutants/`` (mutmut's working directory).
        paths: Every file mutmut loads (``only_mutate``).
        module_path: The module the run measured, relative to ``mutants_root``.

    Returns:
        Checked mutants (any recorded verdict) and survivors, as mutmut counts them.
    """
    from mutmut.mutation.data import SourceFileMutationData
    from mutmut.stats import calculate_summary_stats

    loaded = {}
    cwd = Path.cwd()
    os.chdir(mutants_root)  # SourceFileMutationData reads the relative path mutants/<path>.meta
    try:
        for path in paths:
            if path == module_path or not (Path('mutants') / f'{path}.meta').is_file():
                continue
            data = SourceFileMutationData(path=path)
            data.load()
            loaded[path] = data
    finally:
        os.chdir(cwd)
    stats = calculate_summary_stats(loaded)
    return stats.total - stats.not_checked, stats.survived


def main(argv: list[str] | None = None) -> int:
    """Print ``<checked> <survived>`` of the other modules' cached verdicts."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--mutants-root', type=Path, required=True)
    parser.add_argument('--pyproject', type=Path, required=True)
    parser.add_argument('--module-path', required=True)
    args = parser.parse_args(argv)
    checked, survived = other_files_tally(
        args.mutants_root, only_mutate(args.pyproject), args.module_path
    )
    sys.stdout.write(f'{checked} {survived}\n')
    return 0


if __name__ == '__main__':
    sys.exit(main())
