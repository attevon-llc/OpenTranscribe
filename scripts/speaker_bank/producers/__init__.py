"""Producers of bank vectors; imported lazily so the host tools never need torch or the app."""

from __future__ import annotations

import argparse

from speaker_bank.errors import BankError
from speaker_bank.producers.base import Producer
from speaker_bank.store import Layout

# ``rust-speakrs`` is produced by the engine example ``diar_bank export``, not from Python.
PRODUCER_NAMES = ('reference', 'v070-pyannote', 'v070-native')


def build_producer(name: str, args: argparse.Namespace, layout: Layout) -> Producer:
    if name == 'reference':
        from speaker_bank.producers.reference import ReferenceProducer

        return ReferenceProducer(layout, device=args.device)
    if name == 'v070-pyannote':
        from speaker_bank.producers.v070_pyannote import V070PyannoteProducer

        return V070PyannoteProducer(device=args.device)
    if name == 'v070-native':
        from speaker_bank.producers.v070_native import V070NativeProducer

        return V070NativeProducer(base_url=args.sidecar_url, models_dir=args.native_models_dir)
    raise BankError(
        f'unknown producer {name!r}; Python producers: {PRODUCER_NAMES} (rust-speakrs: diar_bank example)'
    )
