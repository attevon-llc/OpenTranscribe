"""The offline Python leg of the licence gate: the committed inventory against the pins.

The full Python leg needs a pip resolve (network, minutes), so it cannot run in a commit hook.
This leg reads what that resolve last wrote, ``pinned-requirements-licenses.csv`` (the gate's own
``license-gate.csv``, written with ``--update-inventory``), and holds two things:

* every ``==`` pin of the shipped requirements files has a row for that exact version, so a pin
  that changed cannot be committed until the gate has judged the new version;
* every Python row is classified again by the policy in ``license_policy.py`` (the same one the
  npm leg uses) under the same allowlist, so the ``class`` column is never trusted: a hand edit
  or a policy change shows up as a difference, and a denied licence fails.

It trusts the ``license`` column, which only the resolve can prove; the full leg in CI does that.
"""

from __future__ import annotations

import csv
import re
from collections.abc import Iterable, Mapping
from pathlib import Path

import license_gate as gate

COLUMNS = ('ecosystem', 'area', 'package', 'version', 'license', 'source', 'class', 'allowlisted')
REGENERATE = (
    'regenerate it from the gate: backend/venv/bin/python scripts/guards/check-requirements-resolve.py '
    '--report-dir DIR && python3 scripts/security/check-licenses.py --pip-report-dir DIR --update-inventory'
)

_PIN = re.compile(r'^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*==\s*([^\s;#]+)')


def _public(version: str) -> str:
    """Drop the PEP 440 local tag (``+cpu``, ``+cu128``): the index variant, not the release."""
    return version.split('+', 1)[0]


def shipped_pins(files: Iterable[Path]) -> dict[tuple[str, str], str]:
    """Return ``{(canonical name, public version): file name}`` for every ``==`` pin.

    Raises:
        InputError: a file is missing, or the files hold no pin at all.
    """
    pins: dict[tuple[str, str], str] = {}
    for path in files:
        if not path.is_file():
            raise gate.InputError(f'{path}: requirements file not found')
        for line in path.read_text(encoding='utf-8').splitlines():
            match = _PIN.match(line.strip())
            if match:
                key = (gate.canonical_name('pip', match.group(1)), _public(match.group(2)))
                pins.setdefault(key, path.name)
    if not pins:
        raise gate.InputError('no == pin found in the requirements files (nothing to check)')
    return pins


def load_inventory(path: Path) -> list[tuple[gate.Package, str, str]]:
    """Read the Python rows of the inventory as ``(package, recorded class, recorded allowlisted)``.

    Raises:
        InputError: the file is missing, lacks a column, or holds no Python row.
    """
    if not path.is_file():
        raise gate.InputError(f'{path}: licence inventory not found')
    with path.open(newline='', encoding='utf-8') as fh:
        reader = csv.DictReader(fh)
        missing = [c for c in COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise gate.InputError(f'{path}: missing column(s) {", ".join(missing)}')
        rows = [row for row in reader if row['ecosystem'] == 'pip']
    if not rows:
        raise gate.InputError(f'{path}: no Python row (an npm-only run is not an inventory)')
    out: list[tuple[gate.Package, str, str]] = []
    for row in rows:
        # render_csv writes UNKNOWN for a package that declares nothing.
        licence = '' if row['license'] == 'UNKNOWN' else row['license']
        pkg = gate.Package(
            'pip', row['area'], row['package'], row['version'], licence, row['source']
        )
        out.append((pkg, row['class'], row['allowlisted']))
    return out


def check(
    inventory: Path,
    requirement_files: Iterable[Path],
    allowlist: Mapping[tuple[str, str, str], str],
) -> gate.Result:
    """Judge the committed inventory against the pins and the policy.

    Returns:
        The gate's result for the Python rows; ``errors`` also lists uncovered pins and rows
        whose recorded class differs from the policy's.
    """
    recorded = load_inventory(inventory)
    pins = shipped_pins(requirement_files)
    result = gate.evaluate([pkg for pkg, _, _ in recorded], allowlist, ['pip'])
    have = {(gate.canonical_name('pip', p.name), _public(p.version)) for p, _, _ in recorded}
    for (name, version), source in sorted(pins.items()):
        if (name, version) not in have:
            result.errors.append(
                f'UNCOVERED: pip:{name} {version} is pinned in {source} but {inventory.name} has '
                f'no row for that version; {REGENERATE}'
            )
    for row, (pkg, label, allowlisted) in zip(result.rows, recorded, strict=True):
        now = gate.CATEGORY_LABEL[row.category]
        approved = 'yes' if row.allowlisted is not None else 'no'
        if (label, allowlisted) != (now, approved):
            result.errors.append(
                f'DRIFT: {inventory.name} records class {label!r} (allowlisted {allowlisted}) for '
                f'pip:{pkg.name} {pkg.version}, the policy says {now!r} (allowlisted {approved}); '
                f'{REGENERATE}'
            )
    return result
