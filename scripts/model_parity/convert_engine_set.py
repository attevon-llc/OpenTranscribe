#!/usr/bin/env python3
"""Convert a pulled engine model set's pickle-only files at provisioning, pinned by sha256.

    python -I scripts/model_parity/convert_engine_set.py --set gliner-pii --root MODELS_ROOT
    python -I scripts/model_parity/convert_engine_set.py --set gliner-pii --root MODELS_ROOT --check

Owner rule (FD-4): download what upstream publishes, and convert locally only where the runtime
cannot read it. A set of ``engine/models/manifest.toml`` lists such outputs as ``[[sets.<name>.
converted]]``: the file written (``name``), the pulled files it is made from (``from``), the
conversion (``kind``) and the output's pinned ``size`` and ``sha256``. ``ot-engine models verify``
checks those outputs like the pulled files, so a set that needs a conversion is not served until
this step ran and produced exactly the pinned bytes.

For each converted file of the set, in the set directory ``<root>/<dir>/<revision>/``:

1. every source is re-hashed against its pin first: a pickle is only ever loaded when it is
   byte for byte the file the manifest pins (and then with ``torch.load(weights_only=True)``,
   which refuses anything but tensors and plain containers);
2. an output already on disk with the pinned hash is kept (``--check`` stops here and reports);
3. the conversion writes ``<name>.partial``, whose hash must equal the pin before it is moved into
   place, so a different library version can never leave a file the engine would serve.

The conversion is ``convert_for_mirror.pickle_to_safetensors``, the same code that made the
project mirror's files, so both paths give the same bytes (FD-4).
"""

from __future__ import annotations

import argparse
import os
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from parity_common import REPO, sha256_file

MANIFEST = REPO / 'engine' / 'models' / 'manifest.toml'

Converter = Callable[[Path, Path], Any]


class ConversionError(RuntimeError):
    """A source or an output is not the pinned file; nothing was moved into place."""


def pickle_to_safetensors(source: Path, target: Path) -> Any:
    """The mirror's conversion, imported where it is used so ``--help`` needs no torch."""
    from convert_for_mirror import pickle_to_safetensors as convert

    return convert(source, target)


CONVERTERS: dict[str, Converter] = {'pickle-to-safetensors': pickle_to_safetensors}


def _pinned(path: Path, size: int, sha256: str) -> bool:
    return path.is_file() and path.stat().st_size == size and sha256_file(path) == sha256


def convert_set(
    manifest: dict[str, Any],
    set_name: str,
    root: Path,
    *,
    check: bool = False,
    converters: dict[str, Converter] | None = None,
) -> list[str]:
    """Convert (or with ``check`` only inspect) every converted file of ``set_name`` under ``root``.

    Returns one line per converted file. Raises ``ConversionError`` for a source that is missing or
    not its pin, an unknown kind, a missing output under ``check``, or an output whose hash is not
    the pin (its partial file is removed).
    """
    converters = CONVERTERS if converters is None else converters
    model_set = manifest['sets'][set_name]
    directory = root / model_set['dir'] / model_set['revision']
    pins = {f['name']: f for f in model_set['files']}
    report = []
    for entry in model_set.get('converted', []):
        name = entry['name']
        target = directory / name
        for source in entry['from']:
            pin = pins.get(source)
            if pin is None:
                raise ConversionError(f'{name}: source {source} is not a file of set {set_name}')
            if not _pinned(directory / source, pin['size'], pin['sha256']):
                raise ConversionError(
                    f'{directory / source} is missing or not the pinned file; run '
                    f'`ot-engine models pull --set {set_name}` first (it is never loaded otherwise)'
                )
        if _pinned(target, entry['size'], entry['sha256']):
            report.append(f'{name}: already converted (sha256 {entry["sha256"]})')
            continue
        if check:
            raise ConversionError(f'{target} is missing or not the pinned conversion')
        convert = converters.get(entry['kind'])
        if convert is None:
            raise ConversionError(f'{name}: unknown conversion kind {entry["kind"]!r}')
        partial = target.with_name(target.name + '.partial')
        partial.unlink(missing_ok=True)
        convert(*(directory / s for s in entry['from']), partial)
        if not _pinned(partial, entry['size'], entry['sha256']):
            got = sha256_file(partial) if partial.exists() else 'nothing'
            partial.unlink(missing_ok=True)
            raise ConversionError(
                f'{name}: the conversion wrote {got}, the manifest pins {entry["sha256"]}; '
                'nothing was moved into place'
            )
        os.replace(partial, target)
        report.append(
            f'{name}: converted from {", ".join(entry["from"])} (sha256 {entry["sha256"]})'
        )
    return report


def main() -> int:
    """Convert (or, with ``--check``, verify) the engine model set named on the command line."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0], epilog=__doc__)
    parser.add_argument('--set', required=True, dest='set_name', help='the model set name')
    parser.add_argument('--root', required=True, type=Path, help='the engine models root')
    parser.add_argument(
        '--manifest', type=Path, default=MANIFEST, help='engine/models/manifest.toml'
    )
    parser.add_argument('--check', action='store_true', help='only check the outputs are in place')
    args = parser.parse_args()
    with args.manifest.open('rb') as handle:
        manifest = tomllib.load(handle)
    if args.set_name not in manifest['sets']:
        parser.error(f'no set {args.set_name!r} in {args.manifest}')
    try:
        lines = convert_set(manifest, args.set_name, args.root, check=args.check)
    except ConversionError as error:
        print(f'convert_engine_set: {error}', file=sys.stderr)
        return 1
    print('\n'.join(lines) or f'set {args.set_name} has no converted files')
    return 0


if __name__ == '__main__':
    sys.exit(main())
