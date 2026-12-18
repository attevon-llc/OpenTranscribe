#!/usr/bin/env python3
"""Download the pinned model revisions of the parity manifest into a private Hugging Face cache.

    HF_HUB_OFFLINE= python3 scripts/bench/model_parity/fetch_models.py [--model ID ...] [--list]

``snapshot_download(repo_id, revision=<commit>, allow/ignore patterns)`` (huggingface_hub docs, "Download
files from the Hub") into ``<work>/hf-home/hub``. A private cache keeps the oracles independent of
whatever the main checkout's cache holds (it lacks 8 of the 14 repos and holds older revisions) and
never mutates it. Pickle checkpoints are fetched only for repos without safetensors (gliner-pii,
multilingual toxicity); everything the oracle and the mirror conversion read is included, the ONNX,
OpenVINO and training-checkpoint copies are not. Oracles then run offline against this cache:
``HF_HOME=<work>/hf-home HF_HUB_OFFLINE=1``. The spaCy wheel and Silero are not on the Hub (the
first is read from the host venv, the second from the avencera repo, which this script also fetches).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import cast

sys.path.insert(0, str(Path(__file__).resolve().parent))

from parity_common import SETS_MANIFEST, load_json, work_dir

# Copies of the weights and checkpoints the parity work never reads.
IGNORE = [
    'onnx/*', 'openvino/*', 'checkpoint-*/*', 'assets/*', '*.png', '*.h5', '*.msgpack', '*.ot',
    '*.tflite', '*.pt', '*.pth', 'training_args.bin', 'train_script.py', '*.md',
]  # fmt: skip # hand-aligned literal layout
NOT_ON_HUB = {'spacy-en-core-web-sm'}


def hf_home() -> Path:
    """Return the Hugging Face home directory used for the parity model downloads."""
    return cast(Path, work_dir() / 'hf-home')


def snapshot_plan(model: dict) -> dict:
    """``snapshot_download`` keyword arguments for one manifest model entry."""
    ignore = list(IGNORE)
    if model['safetensors']:
        ignore.append('*.bin')  # a pickle copy next to safetensors is never read
    plan = {
        'repo_id': model['repo'],
        'revision': model['revision'],
        'ignore_patterns': ignore,
        'cache_dir': str(hf_home() / 'hub'),
    }
    if model.get('fetch_only'):  # the GLiNER backbone: its config and tokenizer only
        plan['allow_patterns'] = model['fetch_only']
    return plan


def pin_main(model: dict) -> None:
    """Point ``refs/main`` at the pinned commit so a load by repo id (the app's own call) finds it.

    ``snapshot_download(revision=<sha>)`` writes the snapshot but no ref, and an offline
    ``from_pretrained("org/name")`` resolves ``main``; the cache layout is documented in the
    huggingface_hub guide "Understand caching".
    """
    refs = hf_home() / 'hub' / ('models--' + model['repo'].replace('/', '--')) / 'refs'
    refs.mkdir(parents=True, exist_ok=True)
    (refs / 'main').write_text(model['revision'])


def main() -> int:
    """Download the pinned model snapshots (or list the plan) and return the exit status."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--model', action='append', help='manifest model id (default: all)')
    parser.add_argument('--list', action='store_true', help='print the plan and download nothing')
    args = parser.parse_args()
    models = [m for m in load_json(SETS_MANIFEST)['models'] if m['id'] not in NOT_ON_HUB]
    if args.model:
        unknown = set(args.model) - {m['id'] for m in models}
        if unknown:
            parser.error(f'unknown model ids: {sorted(unknown)}')
        models = [m for m in models if m['id'] in args.model]
    for model in models:
        plan = snapshot_plan(model)
        print(f'{model["id"]}: {plan["repo_id"]}@{plan["revision"][:8]}')
        if not args.list:
            from huggingface_hub import snapshot_download

            snapshot_download(**plan)
            pin_main(model)
    return 0


if __name__ == '__main__':
    sys.exit(main())
