#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.12.*"
# dependencies = [
#   "faster-whisper==1.2.1",
#   "numpy==2.4.6",
#   "transformers==5.10.4",
# ]
# ///
"""Log-mel oracle of the device front end (WN plan section 5.4, LN-B3), CPU only.

    uv run scripts/bench/wn_oracle/oracle_mel.py --out engine/crates/ot-whisper/tests/fixtures/mel

Seven seeded s16 clips, each turned into Whisper features at 80 and 128 mel bins in both padding
modes of the plan (F13):

- ``features_zero``: faster-whisper 1.2.1's batched pipeline, ``FeatureExtractor(chunk)[..., :-1]``
  then ``pad_or_trim`` (``transcribe.py:463-516``). The log-mel is computed on the chunk itself
  (waveform padded by 160 samples, last STFT frame dropped, ``max - 8`` over the chunk's own
  frames), and the features are padded with 0.0 to 3,000 frames.
- ``audio_zero``: ``transformers`` 5.10.4 ``WhisperFeatureExtractor``, which pads the audio with
  zeros to 30 s first. Its numpy path, because torch is never installed for a CPU oracle.

The clips cover: a chunk shorter than one hop, one shorter than the 200-sample reflect pad (numpy
then reflects repeatedly), exactly one hop, a quiet clip whose loudest mel value is below 0 (the
F13 trap: zero-filled padding taken into the maximum lifts it to 0), exact digital silence inside a
clip (the 1e-10 floor), clipping, and a chunk of exactly 30 s (3,001 frames in the maximum, 3,000
kept).

Writes ``clips/<clip>.s16`` (little-endian ``i16``), ``features/<clip>.<mode>.<n_mels>.f32``
(little-endian ``f32``, ``[n_mels][frames]`` over the frame indices listed for that case),
``mel.json`` (versions, clips, cases) and ``MANIFEST.sha256``. Only a subset of the 3,000 frames
is stored per case (the first 48, the six around the end of the audio, every 101st and the last),
so the fixtures stay small; the subset includes padded frames.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import TYPE_CHECKING, Any

from wn_common import dump_json, sha256_file, write_manifest

if TYPE_CHECKING:
    import numpy as np

SR = 16_000
HOP = 160
FRAMES = 3000
MEL_BINS = (80, 128)


def clips(np: Any) -> dict[str, np.ndarray]:
    """The seeded test clips as ``name -> int16 array``."""
    rng = np.random.default_rng(20261205)

    def t(n: Any) -> np.ndarray:
        return np.arange(n, dtype=np.float64) / SR

    def s16(x: Any) -> np.ndarray:
        return np.clip(np.round(x * 32768.0), -32768, 32767).astype(np.int16)

    out = {}
    n = 16_000
    out['tones_1s'] = s16(
        0.3 * np.sin(2 * np.pi * 440 * t(n))
        + 0.2 * np.sin(2 * np.pi * 3150 * t(n))
        + 0.02 * rng.standard_normal(n)
    )
    n = 32_037
    tt = t(n)
    sweep = np.sin(2 * np.pi * (100 * tt + (7000 - 100) / (2 * tt[-1]) * tt**2))
    x = 0.002 * sweep + 0.0002 * rng.standard_normal(n)
    x[24_000:] = 0.0  # digital silence: its -10 stays above max - 8 only if the maximum is right
    out['quiet_chirp_2s'] = s16(x)
    out['sub_frame'] = s16(0.1 * rng.standard_normal(100))
    out['tiny'] = s16(0.5 * rng.standard_normal(37))
    out['one_hop'] = s16(0.25 * rng.standard_normal(HOP))
    n = 112_000
    tt = t(n)
    f0 = 120 + 40 * np.sin(2 * np.pi * 0.7 * tt)
    phase = 2 * np.pi * np.cumsum(f0) / SR
    voiced = sum(np.sin(h * phase) / h for h in range(1, 12))
    envelope = 0.5 * (1 + np.sin(2 * np.pi * 3.1 * tt)) ** 2
    x = 0.08 * voiced * envelope + 0.003 * rng.standard_normal(n)
    for start in (8_000, 40_000, 90_000):
        x[start : start + 8_000] = 0.0
    out['gaps_7s'] = s16(x)
    n = 480_000
    tt = t(n)
    level = 0.05 + 0.9 * tt / tt[-1]
    x = level * (0.6 * np.sin(2 * np.pi * 250 * tt) + 0.3 * rng.standard_normal(n))
    out['full_30s'] = s16(1.6 * x)  # clips in the last seconds
    return out


def stored_frames(valid: int) -> list[int]:
    """Frame indices kept for a case whose audio ends in frame ``valid``."""
    keep = set(range(min(FRAMES, 48)))
    keep |= set(range(max(0, valid - 3), min(FRAMES, valid + 3)))
    keep |= set(range(0, FRAMES, 101))
    keep.add(FRAMES - 1)
    return sorted(keep)


def main() -> None:
    """Write the mel filterbank and spectrogram fixtures from faster-whisper under ``--out``."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument('--out', type=Path, required=True, help='fixture directory to (re)write')
    args = parser.parse_args()

    import faster_whisper
    import numpy as np
    import transformers
    from faster_whisper.audio import pad_or_trim
    from faster_whisper.feature_extractor import FeatureExtractor
    from transformers import WhisperFeatureExtractor

    (args.out / 'clips').mkdir(parents=True, exist_ok=True)
    (args.out / 'features').mkdir(parents=True, exist_ok=True)
    doc = {
        'faster_whisper': faster_whisper.__version__,
        'transformers': transformers.__version__,
        'numpy': np.__version__,
        'frames': FRAMES,
        'clips': [],
        'cases': [],
    }
    for name, pcm in clips(np).items():
        clip_file = args.out / 'clips' / f'{name}.s16'
        clip_file.write_bytes(pcm.astype('<i2').tobytes())
        doc['clips'].append(
            {'name': name, 'samples': int(pcm.size), 'sha256': sha256_file(clip_file)}
        )
        audio = pcm.astype(np.float32) / 32768.0  # faster_whisper.audio.decode_audio
        valid = pcm.size // HOP
        frames = stored_frames(valid)
        for n_mels in MEL_BINS:
            fw = pad_or_trim(FeatureExtractor(feature_size=n_mels)(audio)[..., :-1])
            hf = WhisperFeatureExtractor(feature_size=n_mels)(
                audio, sampling_rate=SR, return_tensors='np'
            )
            hf = hf['input_features'][0]
            for mode, oracle, features in (
                ('features_zero', 'faster_whisper', fw),
                ('audio_zero', 'transformers', hf),
            ):
                assert features.shape == (n_mels, FRAMES), (name, mode, features.shape)
                file = f'features/{name}.{mode}.{n_mels}.f32'
                kept = np.ascontiguousarray(features[:, frames], dtype='<f4')
                (args.out / file).write_bytes(kept.tobytes())
                doc['cases'].append(
                    {
                        'clip': name,
                        'mode': mode,
                        'oracle': oracle,
                        'n_mels': n_mels,
                        'loudest': float(features[:, : max(valid, 1)].max()),
                        'frames': frames,
                        'file': file,
                    }
                )
    dump_json(args.out / 'mel.json', doc)
    write_manifest(args.out)
    print(f'wrote {len(doc["cases"])} cases of {len(doc["clips"])} clips to {args.out}')


if __name__ == '__main__':
    main()
