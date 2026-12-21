"""Producers of bank vectors; imported lazily so the host tools never need torch or the app."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from speaker_bank.errors import BankError
from speaker_bank.producers.base import Producer
from speaker_bank.store import Layout

# ``rust-speakrs`` is produced by the engine example ``diar_bank export``, not from Python.
PRODUCER_NAMES = ('reference', 'v070-pyannote', 'v070-native', 'rust-embed')


def build_producer(name: str, args: argparse.Namespace, layout: Layout) -> Producer:
    """Construct the producer called ``name``, importing its heavy dependencies lazily."""
    if name == 'reference':
        from speaker_bank.producers.reference import ReferenceProducer

        return ReferenceProducer(layout, device=args.device)
    if name == 'v070-pyannote':
        from speaker_bank.producers.v070_pyannote import V070PyannoteProducer

        return V070PyannoteProducer(device=args.device)
    if name == 'v070-native':
        from speaker_bank.producers.v070_native import V070NativeProducer

        return V070NativeProducer(base_url=args.sidecar_url, models_dir=args.native_models_dir)
    if name == 'rust-embed':
        from speaker_bank.producers.rust_embed import MODELS_ENV, RustEmbedProducer

        models = args.embed_models_dir or (
            Path(os.environ[MODELS_ENV]) if MODELS_ENV in os.environ else None
        )
        if not (args.embed_bucket and args.embed_revision and args.embed_math):
            raise BankError('rust-embed needs --embed-bucket, --embed-revision and --embed-math')
        if args.segmentation.startswith('vendor-sim:'):
            from speaker_bank.producers.vendor_embed import build

            return build(
                layout,
                segmentation=args.segmentation,
                items_dir=args.vendor_items_dir,
                models_dir=models,
                model_revision=args.embed_revision,
                bucket=args.embed_bucket,
                device=args.device,
                math=args.embed_math,
                key_template=args.embed_key_template,
            )
        return RustEmbedProducer(
            layout,
            segmentation=args.segmentation,
            models_dir=models,
            model_revision=args.embed_revision,
            bucket=args.embed_bucket,
            device=args.device,
            math=args.embed_math,
            key_template=args.embed_key_template,
        )
    raise BankError(
        f'unknown producer {name!r}; Python producers: {PRODUCER_NAMES} (rust-speakrs: diar_bank example)'
    )
