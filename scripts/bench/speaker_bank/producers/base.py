"""What every producer provides to the exporter."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

import numpy as np

from speaker_bank.catalog import Recording


@dataclass(slots=True)
class Product:
    """One recording's output for one kind: tensors, partial rows, and the extra files by suffix."""

    tensors: dict[str, np.ndarray]
    rows: list[dict[str, Any]]
    files: dict[str, bytes] = field(default_factory=dict)


class Producer(Protocol):
    """A source of bank vectors. ``kinds`` are produced in order (a later kind may read an earlier one)."""

    name: str
    kinds: tuple[str, ...]
    # File suffixes besides ``safetensors`` and ``rows.jsonl`` that each kind writes.
    extras: dict[str, tuple[str, ...]]

    def key_document(self, kind: str) -> dict[str, Any]:
        """The ``KEY.json`` of this producer's ``kind`` (identity hashed, provenance not)."""

    def produce(
        self,
        recording: Recording,
        labels: list[dict[str, Any]],
        kinds: list[str],
    ) -> dict[str, Product]:
        """Compute ``kinds`` (the missing ones) for one recording; may share work between them."""
