"""What every consumer of a key set does first: verify the files it is about to read.

Plan A.4.3: every consumer runs ``verify`` before reading and refuses a mismatch. A consumer
reads some recordings of a key set, and another lane may be exporting more of them into the same
key at the same time, so only the key document and the chosen recordings' files are checked: a
file that is read and not pinned, changed, or missing is a refusal; one that is not read is not
this tool's business.
"""

from __future__ import annotations

from pathlib import Path

from speaker_bank import store
from speaker_bank.errors import BankError


def recordings_of(
    layout: store.Layout, key_id: str, wanted: set[str] | None
) -> list[tuple[str, str]]:
    """``(dataset, recording_id)`` of the key set's ``.safetensors`` files, limited to ``wanted``."""
    key_dir = layout.key_dir(key_id)
    if not layout.key_json(key_id).is_file():
        raise BankError(f'{key_dir} does not exist: no key set {key_id}')
    found = sorted((p.parent.name, p.stem) for p in key_dir.glob('*/*.safetensors'))
    chosen = [(d, r) for d, r in found if wanted is None or r in wanted]
    missing = (wanted or set()) - {r for _, r in chosen}
    if missing or not chosen:
        raise BankError(f'key {key_id} has no recordings {sorted(missing) or "at all"}')
    return chosen


def verify_read_set(
    layout: store.Layout,
    manifest: Path,
    keys_path: Path,
    key_id: str,
    recordings: list[tuple[str, str]],
) -> None:
    """Raise :class:`BankError` naming every problem with the files about to be read."""
    prefixes = (f'sets/{key_id}/KEY.json', *(f'sets/{key_id}/{d}/{r}.' for d, r in recordings))
    problems = store.verify(layout, manifest, keys_path, prefixes=prefixes)
    if problems:
        raise BankError('the key set differs from the committed manifest: ' + '; '.join(problems))
