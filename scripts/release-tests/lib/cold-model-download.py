#!/usr/bin/env python3
"""Oracle for the cold-cache model-provisioning rehearsal (Scenario D).

v0.6.0 shipped a `scripts/ops/download-models.py` whose `pyannote` group exited 1 on EVERY host,
CPU and GPU alike, from an empty cache. No gate saw it, for two independent reasons: the
rehearsal installs with OPENTRANSCRIBE_UNATTENDED=1, which makes setup-opentranscribe.sh skip the
download outright, and every scenario then seeded its model cache from a warm shared copy. The
command a real `curl | bash` user runs had never executed under any release gate.

Provisioning is engine-only now (`scripts/ops/download-models.sh`: `ot-engine models pull | convert |
export-whisper | verify` for every set of engine/models/manifest.toml, plus the punkt_tab data), and
the scenario runs that script from an empty cache. This file is the part that has to be RIGHT
rather than merely run, so it is plain Python with unit tests
(backend/tests/unit/tooling/test_release_cold_model_download.py). Stdlib only: it runs on the release
host, not in an image.

Subcommands:
  verify --cache DIR --manifest FILE --units engine,nltk [--optional-sets LIST]
                                independent artifact check per unit, one TSV row each
                                (unit, pass|fail, detail). Exit 0 all pass, 1 any fail,
                                3 could not check (no cache dir, unknown unit).
  outcome --root DIR --criterion download|weights
                                turn the scenario's TSVs into `outcome<TAB>detail` for
                                65-rehearse.sh's `record`. A missing TSV is `not-measured`,
                                never a pass.

Which sets: exactly the ones a default install provisions. `scripts/ops/download-models.sh` pulls what
`ot-engine models list` names (every set that is not `optional` and has no `[acceptance]` table),
and the optional and licensed sets only when OT_ENGINE_OPTIONAL_SETS names them (comma list, or
`all`). `--optional-sets` carries that variable's value, and the rule below is the manifest's own
flags, never a list of names kept here. Scenario D provisions as a CPU-only install, so the NVIDIA
streaming models a GPU deployment also gets (scripts/lib/streaming-optin.sh) are not among them.

Why artifacts are checked independently of the exit code: `models verify` and the marker are the
engine's own opinion of itself. This reads the files the manifest pins from the cache directory
(every pulled file at its pinned size, every converted output, the exported native layout, a
marker entry per set at the pinned revision) and the punkt_tab data the engine opens.
"""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from pathlib import Path

#: The engine's provisioning marker, written by `ot-engine models verify` under <cache>/engine.
MARKER = 'engine-provision.json'
#: Where `models export-whisper` writes <model>/<revision>/ under <cache>/engine.
NATIVE_DIR = 'whisper-native'
#: The files of an exported native layout (ot-engine-server src/models/export.rs).
NATIVE_FILES = ('manifest.json', 'weights.safetensors', 'tokenizer.json')

#: The one NLTK data package left: punkt_tab, plain data the engine's Punkt port reads
#: (scripts/ops/model_download/nltk.py unpacks it; the stemmers and stopwords are in the engine).
NLTK_RESOURCES = ('tokenizers/punkt_tab',)

#: The units the artifact check knows. The scenario's `provision` run produces all of them.
KNOWN_UNITS = frozenset({'engine', 'nltk'})
#: The one run the `download` criterion expects a row for.
EXPECTED_RUNS = ('provision',)


def _size(path: Path) -> int | None:
    return path.stat().st_size if path.is_file() else None


def provisioned_sets(manifest: dict, optional_sets: str = '') -> dict[str, dict]:
    """The sets ``download-models.sh`` provisions, by name.

    ``optional_sets`` is the value of OT_ENGINE_OPTIONAL_SETS: a comma list of set names, or
    ``all``. A set the manifest marks ``optional`` or gives an ``[acceptance]`` table is left out
    of a default install (what ``ot-engine models list`` prints) and provisioned only when named.
    """
    named = {n.strip() for n in optional_sets.split(',') if n.strip()}
    everything = 'all' in named and len(named) == 1
    return {
        name: model_set
        for name, model_set in manifest['sets'].items()
        if everything
        or name in named
        or not (model_set.get('optional') or 'acceptance' in model_set)
    }


def _engine_check(cache: Path, manifest: dict, optional_sets: str = '') -> list[str]:
    """Problems with the engine models under ``cache/engine`` (empty list = pass)."""
    root = cache / 'engine'
    problems: list[str] = []
    marker_path = root / MARKER
    try:
        marker = json.loads(marker_path.read_text())
    except (OSError, ValueError):
        marker = None
        problems.append(f'{MARKER} missing or unreadable (nothing was verified)')
    verified = (marker or {}).get('sets', {})
    for name, model_set in sorted(provisioned_sets(manifest, optional_sets).items()):
        directory = root / model_set['dir'] / model_set['revision']
        pinned = [(f['name'], f['size']) for f in model_set['files']]
        pinned += [(c['name'], c['size']) for c in model_set.get('converted', [])]
        bad = [n for n, size in pinned if _size(directory / n) != size]
        if bad:
            problems.append(f'{name}: not the pinned size or missing: {", ".join(sorted(bad))}')
        if marker is not None and verified.get(name, {}).get('revision') != model_set['revision']:
            problems.append(f'{name}: no verified marker entry at revision {model_set["revision"]}')
        if name.endswith('-native'):
            model = name.removesuffix('-native')
            layout = root / NATIVE_DIR / model / model_set['revision']
            absent = [n for n in NATIVE_FILES if not (_size(layout / n) or 0)]
            if absent:
                problems.append(f'{name}: exported layout lacks {", ".join(absent)} ({layout})')
    return problems


def _nltk_check(cache: Path) -> list[str]:
    root = cache / 'nltk_data'
    problems = []
    for res in NLTK_RESOURCES:
        directory = root / res
        if not (directory.is_dir() and any(directory.iterdir())) and not (
            directory.with_suffix('.zip').is_file()
        ):
            problems.append(f'nltk_data/{res} missing')
    return problems


def check_unit(cache: Path, unit: str, manifest: dict, optional_sets: str = '') -> list[str]:
    """Return the problems found for one unit (empty list = pass)."""
    if unit == 'engine':
        return _engine_check(cache, manifest, optional_sets)
    if unit == 'nltk':
        return _nltk_check(cache)
    return [f"no expectation defined for unit '{unit}' (could not check)"]


def cmd_verify(args: argparse.Namespace) -> int:
    """Print one TSV row per unit; the exit status is the worst verdict."""
    cache = Path(args.cache)
    if not cache.is_dir():
        print(f'cache dir {cache} does not exist', file=sys.stderr)
        return 3
    units = [u for u in args.units.split(',') if u]
    if not units:
        print('no units to verify', file=sys.stderr)
        return 3
    try:
        manifest = tomllib.loads(Path(args.manifest).read_text())
    except (OSError, ValueError) as exc:
        print(f'cannot read the engine manifest {args.manifest}: {exc}', file=sys.stderr)
        return 3
    rc = 0
    for unit in units:
        if unit not in KNOWN_UNITS:
            print(f'{unit}\tfail\tno expectation defined (could not check)')
            rc = max(rc, 3)
            continue
        problems = check_unit(cache, unit, manifest, args.optional_sets)
        print(f'{unit}\t{"fail" if problems else "pass"}\t{"; ".join(problems)}')
        if problems:
            rc = max(rc, 1)
    return rc


def _read_tsv(path: Path) -> list[list[str]]:
    return [
        line.split('\t')
        for line in path.read_text().splitlines()
        if line.strip() and not line.startswith('#')
    ]


def _raw_outcome(root: Path, criterion: str) -> tuple[str, str]:
    name = {'download': 'groups.tsv', 'weights': 'artifacts.tsv'}
    path = root / name[criterion]
    if not path.is_file():
        return 'not-measured', f'{path.name} not written (scenario did not reach this check)'
    rows = _read_tsv(path)
    if not rows:
        return 'not-measured', f'{path.name} is empty'
    if criterion == 'download':
        # Column 4 is the number of `[ERROR]` lines the run printed: an exit status of 0 with
        # errors logged is a failure here, not a pass.
        failed = [
            f'{r[0]}(rc={r[1] if len(r) > 1 else "?"}'
            + (f', {r[3]} error line(s)' if len(r) > 3 and r[3] not in ('', '0') else '')
            + ')'
            for r in rows
            if r[1:2] != ['0'] or (len(r) > 3 and r[3] not in ('', '0'))
        ]
        if failed:
            return 'fail', 'provisioning failed from an empty cache: ' + ', '.join(failed)
        expected = list(EXPECTED_RUNS)
    else:
        failed = [f'{r[0]}: {r[2] if len(r) > 2 else "?"}' for r in rows if r[1:2] != ['pass']]
        if failed:
            return 'fail', '; '.join(failed)
        expected = sorted(KNOWN_UNITS)

    # A clean run of SOME units is not a clean run.
    missing = sorted(set(expected) - {r[0] for r in rows})
    if missing:
        return 'not-measured', f'{len(rows)} of {len(expected)} checked; missing: ' + ', '.join(
            missing
        )
    verb = 'exited 0 with no error lines' if criterion == 'download' else 'left their models'
    return 'pass', f'all {len(rows)} {verb}: ' + ','.join(r[0] for r in rows)


def outcome(root: Path, criterion: str) -> tuple[str, str]:
    """Map the scenario's evidence files to (pass|fail|not-measured, detail).

    A failure is reported as found. A pass needs one more fact: that the images were shown to be
    the code under test. With an image override (how a historical image is re-examined) the run
    is evidence about THAT image, never about this release, so its pass becomes not-measured.
    """
    verdict, detail = _raw_outcome(root, criterion)
    if verdict != 'pass':
        return verdict, detail
    provenance = root / 'provenance.txt'
    text = provenance.read_text().strip() if provenance.is_file() else ''
    if not text.startswith('verified '):
        return 'not-measured', f'{detail} — but image provenance is not verified ({text or "none"})'
    return verdict, detail


def main(argv: list[str] | None = None) -> int:
    """Run one subcommand and return its exit status."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    sub = parser.add_subparsers(dest='cmd', required=True)
    p_verify = sub.add_parser('verify')
    p_verify.add_argument('--cache', required=True)
    p_verify.add_argument('--manifest', required=True)
    p_verify.add_argument('--units', required=True)
    p_verify.add_argument(
        '--optional-sets',
        default='',
        help='the value of OT_ENGINE_OPTIONAL_SETS the provisioning run had (comma list or all)',
    )
    p_out = sub.add_parser('outcome')
    p_out.add_argument('--root', required=True)
    p_out.add_argument('--criterion', required=True, choices=('download', 'weights'))
    args = parser.parse_args(argv)

    if args.cmd == 'verify':
        return cmd_verify(args)
    verdict, detail = outcome(Path(args.root), args.criterion)
    print(f'{verdict}\t{detail}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
