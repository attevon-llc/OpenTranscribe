#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.12.*"
# dependencies = [
#   "numpy==2.4.6",
#   "safetensors==0.8.0",
#   "torch==2.11.0",
#   "transformers==5.10.4",
# ]
# ///
r"""O-w2v: the wav2vec2 gender model's and CTC aligner's FP32 oracle (RF-E5, RF-AL), CPU only.

    CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 backend/venv/bin/python -I \\
        scripts/bench/encoder_oracle/wav2vec2_refs.py tiny \\
        --out engine/crates/ot-encoder/tests/fixtures/tiny-wav2vec2
    CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 backend/venv/bin/python -I \\
        scripts/bench/encoder_oracle/wav2vec2_refs.py real \\
        --out <main checkout>/.claude/work/model-parity/encoder-real/gender \\
        --manifest engine/crates/ot-encoder/tests/fixtures/real-wav2vec2/MANIFEST.sha256
    CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 backend/venv/bin/python -I \\
        scripts/bench/encoder_oracle/wav2vec2_refs.py real-ctc \\
        --snapshot <models root>/align-en/22aad52d435eb6dbaf354bdad9b0da84ce7d6156 \\
        --out <main checkout>/.claude/work/model-parity/encoder-real/align-en \\
        --manifest engine/crates/ot-encoder/tests/fixtures/real-wav2vec2/align-en.sha256

Both run the call the Python backend made before v0.8.0
(``SpeakerAttributeService._run_inference``):
``Wav2Vec2FeatureExtractor(clip, sampling_rate=16000, return_tensors="pt", padding=True)``
(``do_normalize``: zero mean, unit variance per clip) and ``Wav2Vec2ForSequenceClassification``,
then ``softmax`` over the logits. Every clip is its own call, unpadded, as in production.

``tiny``: a seeded tiny ``Wav2Vec2ForSequenceClassification`` (group-norm feature encoder,
post-LN encoder, weight-normed grouped positional convolution of even width, projector, two
labels), committed as a Hugging Face snapshot (``w2v-cls/``) the Rust exporter reads, and its
oracle (``w2v-cls/oracle/``); beside it the same encoder as a seeded tiny ``Wav2Vec2ForCTC``
(``w2v-ctc/``, an 8-token vocabulary with ``vocab.json``, blank ``<pad>`` = 0), whose oracle
holds per-frame ``logits`` instead of ``pooled``/``scores``. The audio is two slices of the repository's own
``backend/tests/fixtures/media/sample_short.wav`` (in-house, see that folder's README), named
by offset in ``inputs.json``; no audio is copied into the fixture.

``real``: the pinned gender model (``prithivMLmods/Common-Voice-Gender-Detection@ebbf4129``) on
three 5 s clips of baseline-3 (plan section 5.2): the centre 5 s of the first turn of at least
6 s of Karpathy's "Andrej", ES2004a's FEE013 and IS1009a's FIE088 in the reference RTTMs. The
Karpathy audio is not redistributable (``benchmark/.../provenance.md``: YouTube, acceptance
fixture only), so the clips and outputs stay outside git; ``--manifest`` writes their sha256
lines, which is the file committed. ``real-ctc`` runs ``Wav2Vec2ForCTC`` from ``--snapshot``
(``facebook/wav2vec2-base-960h``, the English alignment set) on the same three clips. The Rust test is
``OT_ENCODER_W2V_DIR=<out> cargo test -p ot-encoder --test reference_wav2vec2 -- --ignored``.

Activations (``activations.safetensors``, FP32, clip ``i``): ``c<i>.input`` (the normalised
waveform), ``c<i>.conv<k>`` after each feature convolution's activation ``[frames, channels]``,
``c<i>.proj`` (feature projection), ``c<i>.enc_in`` (positional convolution added and the
encoder norm), ``c<i>.layer<k>``, ``c<i>.pooled`` (projector, mean over frames),
``c<i>.logits`` (a CTC model's: ``[frames, vocab]``) and ``c<i>.scores`` (classifiers); and ``pos_conv_weight``, the positional convolution's
weight as PyTorch computes it from the weight-norm parametrisation ``[d, d / groups, k]``. The
``real`` run writes the raw clips too (``c<i>.samples``), so the Rust side needs no audio reader.
Torch runs on the CPU with a bounded thread count; reruns are byte-equal.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import wave
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'model_parity'))
import parity_common as pc

if TYPE_CHECKING:
    import numpy as np

REPO = Path(__file__).resolve().parents[3]
SAMPLE_WAV = 'backend/tests/fixtures/media/sample_short.wav'
TINY_CLIPS = ((8000, 16000), (64000, 9600))  # (start sample, samples): 1.0 s and 0.6 s
SEED = 20261206
GENDER = (
    pc.models_dir()
    / 'huggingface'
    / 'hub'
    / (
        'models--prithivMLmods--Common-Voice-Gender-Detection/snapshots/'
        'ebbf41293c8dbea45c5bb0de6e3ef77bf89cc2ee'
    )
)
B3 = pc.inputs_dir() / 'b3'
REAL_SPEAKERS = (('karpathy', 'Andrej'), ('ES2004a', 'FEE013'), ('IS1009a', 'FIE088'))
CLIP_SECONDS, MIN_TURN_SECONDS, RATE = 5.0, 6.0, 16000


def refuse_gpu() -> None:
    """The oracle is CPU only: a visible device means the caller forgot rule 4 of plan §7.0."""
    if os.environ.get('CUDA_VISIBLE_DEVICES', '').strip():
        sys.exit('refused: run with CUDA_VISIBLE_DEVICES= (CPU oracle)')


def read_wav(path: Path, start: int, samples: int) -> np.ndarray:
    """``samples`` mono 16 kHz s16 samples from ``start`` as float32 in [-1, 1) (ffmpeg's f32le)."""
    import numpy as np

    with wave.open(str(path)) as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (RATE, 1, 2):
            sys.exit(f'{path}: expected 16 kHz mono s16')
        w.setpos(start)
        raw = w.readframes(samples)
    clip = np.frombuffer(raw, dtype='<i2').astype(np.float32) / 32768.0
    if len(clip) != samples:
        sys.exit(f'{path}: {len(clip)} samples at {start}, wanted {samples}')
    return clip


#: The tiny CTC model's vocabulary, in id order (``Wav2Vec2CTCTokenizer`` style: blank first,
#: ``|`` the word delimiter).
TINY_CTC_VOCAB = ('<pad>', '|', 'A', 'E', 'H', 'L', 'O', "'")


def tiny_config(ctc: bool = False) -> dict:
    """Return the Hugging Face config of the tiny seeded wav2vec2 classifier or CTC model."""
    head = (
        {'architectures': ['Wav2Vec2ForCTC'], 'vocab_size': len(TINY_CTC_VOCAB), 'pad_token_id': 0}
        if ctc
        else {
            'architectures': ['Wav2Vec2ForSequenceClassification'],
            'classifier_proj_size': 8,
            'id2label': {'0': 'female', '1': 'male'},
            'label2id': {'female': 0, 'male': 1},
            'vocab_size': 32,
        }
    )
    return {
        'model_type': 'wav2vec2',
        **head,
        'conv_dim': [16, 16, 16],
        'conv_kernel': [10, 3, 2],
        'conv_stride': [5, 2, 2],
        'conv_bias': False,
        'feat_extract_norm': 'group',
        'feat_extract_activation': 'gelu',
        'num_feat_extract_layers': 3,
        'do_stable_layer_norm': False,
        'hidden_size': 32,
        'num_hidden_layers': 2,
        'num_attention_heads': 4,
        'intermediate_size': 64,
        'hidden_act': 'gelu',
        'layer_norm_eps': 1e-5,
        'num_conv_pos_embeddings': 16,
        'num_conv_pos_embedding_groups': 4,
        'hidden_dropout': 0.0,
        'attention_dropout': 0.0,
        'activation_dropout': 0.0,
        'feat_proj_dropout': 0.0,
        'final_dropout': 0.0,
        'layerdrop': 0.0,
        'apply_spec_augment': False,
    }


def randomise(model: Any, seed: int) -> None:
    """Weights far from the default init, so the norms and the attention do real work."""
    import torch

    g = torch.Generator().manual_seed(seed)
    with torch.no_grad():
        for name, p in sorted(model.named_parameters()):
            noise = torch.randn(p.shape, generator=g)
            if 'norm' in name and name.endswith('weight'):
                p.copy_(1.0 + 0.1 * noise)
            elif p.dim() == 1:
                p.copy_(0.1 * noise)
            elif 'original0' in name:  # weight-norm magnitude g, one per tap
                p.copy_(1.0 + 0.2 * noise)
            else:
                p.copy_(0.25 * noise)


def run_clips(model: Any, extractor: Any, clips: Any) -> dict:
    """Every stage of every clip, one unpadded call per clip as production makes it."""
    import torch

    w2v = model.wav2vec2
    seen: dict[str, torch.Tensor] = {}

    def keep(name: Any, pick: Any) -> Callable[..., None]:
        return lambda _m, _i, out: seen.__setitem__(name, pick(out).detach().clone())

    hooks = [
        layer.register_forward_hook(keep(f'conv{k}', lambda o: o[0].transpose(0, 1)))
        for k, layer in enumerate(w2v.feature_extractor.conv_layers)
    ]
    hooks.append(w2v.feature_projection.register_forward_hook(keep('proj', lambda o: o[0][0])))
    hooks.append(w2v.encoder.layer_norm.register_forward_hook(keep('enc_in', lambda o: o[0])))
    hooks += [
        layer.register_forward_hook(keep(f'layer{k}', lambda o: o[0][0]))
        for k, layer in enumerate(w2v.encoder.layers)
    ]
    ctc = not hasattr(model, 'projector')
    if not ctc:
        hooks.append(model.projector.register_forward_hook(keep('pooled', lambda o: o[0].mean(0))))
    stages: dict[str, torch.Tensor] = {}
    for i, clip in enumerate(clips):
        seen.clear()
        inputs = extractor(clip, sampling_rate=RATE, return_tensors='pt', padding=True)
        with torch.inference_mode():
            logits = model(**inputs).logits
        stages[f'c{i}.input'] = inputs['input_values'][0]
        for name, value in seen.items():
            stages[f'c{i}.{name}'] = value
        stages[f'c{i}.logits'] = logits[0]
        if not ctc:
            stages[f'c{i}.scores'] = torch.nn.functional.softmax(logits, dim=1)[0]
    for h in hooks:
        h.remove()
    stages['pos_conv_weight'] = w2v.encoder.pos_conv_embed.conv.weight.detach().clone()
    return stages


def save(path: Path, stages: dict) -> None:
    """Save the ``stages`` tensors to a safetensors file at ``path``."""
    from safetensors.torch import save_file

    tensors = {k: v.detach().float().contiguous() for k, v in stages.items()}
    save_file(tensors, str(path), metadata={'format': 'pt'})


def sha_lines(root: Path, paths: Any) -> list[str]:
    """Return ``sha256  relative/path`` lines for ``paths``, sorted, relative to ``root``."""
    return [
        f'{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(root).as_posix()}'
        for p in sorted(paths)
    ]


def tiny(out: Path) -> None:
    """Write the seeded tiny wav2vec2 classifier and CTC model and their oracles under ``out``."""
    if out.exists():
        shutil.rmtree(out)
    tiny_model(out / 'w2v-cls', ctc=False)
    tiny_model(out / 'w2v-ctc', ctc=True)
    files = [p for p in out.rglob('*') if p.is_file()]
    (out / 'MANIFEST.sha256').write_text('\n'.join(sha_lines(out, files)) + '\n')


def tiny_model(target: Path, ctc: bool) -> None:
    """Write one seeded tiny wav2vec2 model as a snapshot under ``target``, and its oracle."""
    import torch
    from transformers import (
        Wav2Vec2Config,
        Wav2Vec2FeatureExtractor,
        Wav2Vec2ForCTC,
        Wav2Vec2ForSequenceClassification,
    )

    kind = Wav2Vec2ForCTC if ctc else Wav2Vec2ForSequenceClassification
    torch.manual_seed(SEED)
    model = kind(Wav2Vec2Config(**tiny_config(ctc)))
    randomise(model, SEED)
    model.eval()
    extractor = Wav2Vec2FeatureExtractor(
        feature_size=1, sampling_rate=RATE, padding_value=0.0, do_normalize=True,
        return_attention_mask=False,
    )  # fmt: skip # hand-wrapped call kept readable
    model.save_pretrained(str(target), safe_serialization=True)
    if ctc:
        vocab = {token: i for i, token in enumerate(TINY_CTC_VOCAB)}
        (target / 'vocab.json').write_text(json.dumps(vocab, sort_keys=True))
    extractor.save_pretrained(str(target))
    for junk in ('README.md', 'generation_config.json'):
        (target / junk).unlink(missing_ok=True)
    for path in target.rglob('*.json'):  # the end-of-file hook would add the newline
        text = path.read_text()
        if not text.endswith('\n'):
            path.write_text(text + '\n')
    # Reload from disk, so the oracle runs the weights the exporter reads.
    model = kind.from_pretrained(str(target)).eval()
    clips = [read_wav(REPO / SAMPLE_WAV, s, n) for s, n in TINY_CLIPS]
    oracle = target / 'oracle'
    oracle.mkdir()
    doc = {'wav': SAMPLE_WAV, 'clips': [{'start': s, 'samples': n} for s, n in TINY_CLIPS]}
    (oracle / 'inputs.json').write_text(json.dumps(doc, sort_keys=True) + '\n')
    save(oracle / 'activations.safetensors', run_clips(model, extractor, clips))


def real_clips() -> tuple[list, list[dict]]:
    """Cut one real speech clip per configured speaker; return the clips and their metadata."""
    clips, meta = [], []
    for name, speaker in REAL_SPEAKERS:
        doc = json.loads((B3 / f'{name}.json').read_text())
        turn = next(
            r
            for r in doc['rttm']
            if r['speaker'] == speaker and r['end'] - r['start'] >= MIN_TURN_SECONDS
        )
        centre = (turn['start'] + turn['end']) / 2
        start = round((centre - CLIP_SECONDS / 2) * RATE)
        samples = round(CLIP_SECONDS * RATE)
        clips.append(read_wav(Path(doc['audio']), start, samples))
        meta.append({'recording': name, 'speaker': speaker, 'start': start, 'samples': samples,
                     'sex': doc['sex'].get(speaker)})  # fmt: skip # hand-wrapped call kept readable
    return clips, meta


def real(out: Path, manifest: Path | None, snapshot: Path | None = None) -> None:
    """Run the real gender model (or the CTC model at ``snapshot``) on the real clips.

    The oracle outputs are written under ``out``.
    """
    import torch
    from transformers import (
        Wav2Vec2FeatureExtractor,
        Wav2Vec2ForCTC,
        Wav2Vec2ForSequenceClassification,
    )

    source = snapshot or GENDER
    kind = Wav2Vec2ForCTC if snapshot else Wav2Vec2ForSequenceClassification
    extractor = Wav2Vec2FeatureExtractor.from_pretrained(str(source))
    model = kind.from_pretrained(str(source)).eval()
    clips, meta = real_clips()
    stages = run_clips(model, extractor, clips)
    for i, clip in enumerate(clips):
        stages[f'c{i}.samples'] = torch.from_numpy(clip)
    out.mkdir(parents=True, exist_ok=True)
    doc = {'snapshot': str(source), 'clips': meta}
    (out / 'inputs.json').write_text(json.dumps(doc, sort_keys=True) + '\n')
    save(out / 'activations.safetensors', stages)
    if manifest:
        manifest.parent.mkdir(parents=True, exist_ok=True)
        files = [out / 'inputs.json', out / 'activations.safetensors']
        manifest.write_text('\n'.join(sha_lines(out, files)) + '\n')


def main() -> None:
    """Parse the command line and write the ``tiny``, ``real`` or ``real-ctc`` fixtures."""
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument('which', choices=('tiny', 'real', 'real-ctc'))
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--manifest', type=Path, help='real: write the outputs sha256 lines here')
    ap.add_argument('--snapshot', type=Path, help='real-ctc: the Wav2Vec2ForCTC snapshot')
    ap.add_argument('--threads', type=int, default=2, help='torch CPU threads (the host is shared)')
    args = ap.parse_args()
    refuse_gpu()

    import torch

    torch.set_num_threads(args.threads)
    torch.use_deterministic_algorithms(True)
    if args.which == 'tiny':
        tiny(args.out)
    elif args.which == 'real-ctc':
        if not args.snapshot:
            sys.exit('real-ctc needs --snapshot')
        real(args.out, args.manifest, args.snapshot)
    else:
        real(args.out, args.manifest)


if __name__ == '__main__':
    main()
