#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.12.*"
# dependencies = [
#   "av==18.1.1",
#   "ctranslate2==4.8.4",
#   "faster-whisper==1.2.1",
#   "numpy==2.4.6",
#   "nvidia-cublas-cu12==12.9.3.13",
#   "nvidia-cudnn-cu12==9.29.0.40",
#   "onnxruntime==1.32.0",
# ]
# ///
r"""O-real-F: faster-whisper 1.2.1 on CTranslate2 4.8.4, the v0.7.0 engine's own decode (WN plan 3.1).

Three steps; ``dump`` is CPU, the others are GPU legs (CUDA_VISIBLE_DEVICES, never GPU 0):

    # 1. the VAD windows and decoded audio of every source in the manifest
    uv run scripts/bench/wn_oracle/oracle_real_faster_whisper.py dump \
        --manifest docs/results/benchmark-corpus/wn_oracle_windows.json --datasets D --karpathy K \
        [--lid-clips L] --out DUMPS_DIR

    # 2. per-window tokens, average log-probability and no-speech probability of one oracle set
    CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 uv run scripts/bench/wn_oracle/oracle_real_faster_whisper.py windows \
        --manifest M --dumps DUMPS_DIR --set O200 --model MODEL_DIR --beam 1,5 [--hotwords TEXT] --out OUT

    # 3. whole-file hypotheses (`ot-parity-hyp/v1`), timing, tokens and window dumps, through
    #    BatchedInferencePipeline
    CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 uv run scripts/bench/wn_oracle/oracle_real_faster_whisper.py hyp \
        --files FILES.json --audio-root D [--recordings ID,ID] [--speech-regions REGIONS.json] \
        --model MODEL_DIR --beam 1,5 --out OUT

``--speech-regions`` (``wn_regions.py``, ``ot-speech-regions/v1``) replaces the VAD stage with
given speech chunks and keeps everything after it (packing to 30 s, word times), so the windows are
the supplied detector's and nothing else changes; it is not ``clip_timestamps``, which would make
each region its own window.

``windows`` calls ``BatchedInferencePipeline.generate_segment_batched``, the pipeline's own batch
decode (temperature 0, no fallback), on features computed exactly as the pipeline does.
``hyp`` runs ``transcribe`` with the product's settings (word timestamps, VAD, no conditioning on
previous text). The windows the two decode are the manifest's. ``hyp`` lays out ``OUT`` as
``wn_hyp_files`` describes: hypotheses in ``OUT/<system>/`` (the directory to score), timing and
per-window tokens beside it, and each file's windows, prompt ids and s16 audio in
``OUT/windows/<recording>/`` for ``ot-whisper-bench transcribe --windows OUT/windows``. The dumped
prompt is the plain one; a ``--hotwords`` system decodes with a longer prompt that ``transcribe``
does not reproduce.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import wn_regions
from wn_common import (
    dump_json,
    ensure_cuda12_runtime,
    refuse_forbidden_gpu,
    require_gpu_selection,
    sha256_file,
    write_manifest,
)
from wn_hyp_files import (
    file_windows_doc,
    merge_timing,
    merge_tokens,
    pcm_s16,
    tokens_by_window,
)
from wn_windows import SR, decode_and_window, source_audio_path, window_audio

if TYPE_CHECKING:
    from faster_whisper.transcribe import TranscriptionOptions

BATCH = 8
HYP_SCHEMA = 'ot-parity-hyp/v1'


def cmd_dump(a: argparse.Namespace) -> None:
    """Decode, run the VAD on and window every manifest source, writing the results."""
    manifest = json.loads(a.manifest.read_text())
    roots = {'datasets': a.datasets, 'karpathy': a.karpathy, 'lid_clips': a.lid_clips}
    for source, record in manifest['sources'].items():
        path = source_audio_path(record, {k: v for k, v in roots.items() if v})
        if sha256_file(path) != record['audio_sha256']:
            raise SystemExit(f'{source}: {path} is not the audio the manifest was built from')
        windowed = decode_and_window(path, manifest['vad'])
        target = a.out / source
        target.mkdir(parents=True, exist_ok=True)
        windowed['audio'].astype('<f4').tofile(target / 'audio.f32')
        doc = {
            'source': str(record['audio']),
            'samples': int(windowed['audio'].shape[0]),
            'sample_rate': SR,
            'vad': windowed['options'],
            'speech_chunks': [
                {'start': int(c['start']), 'end': int(c['end'])} for c in windowed['speech']
            ],
            'windows': [
                {'offset': float(m['offset']), 'duration': float(m['duration']), 'ranges': r}
                for m, r in zip(windowed['meta'], windowed['ranges'], strict=True)
            ],
        }
        dump_json(target / 'windows.json', doc)
        print(f'{source}: {len(doc["windows"])} windows')


def build_options(beam: int, hotwords: str | None) -> TranscriptionOptions:
    """The pipeline's `TranscriptionOptions` for the product's decode (greedy temperature, no fallback)."""
    from faster_whisper.transcribe import TranscriptionOptions

    return TranscriptionOptions(
        beam_size=beam, best_of=5, patience=1, length_penalty=1, repetition_penalty=1,
        no_repeat_ngram_size=0, log_prob_threshold=-1.0, no_speech_threshold=0.6,
        compression_ratio_threshold=2.4, condition_on_previous_text=False,
        prompt_reset_on_temperature=0.5, temperatures=[0.0], initial_prompt=None, prefix=None,
        suppress_blank=True, suppress_tokens=None, without_timestamps=True, max_initial_timestamp=0.0,
        word_timestamps=False, prepend_punctuations='"\'“¿([{-', append_punctuations='"\'.。,，!！?？:：”)]}、',
        multilingual=False, max_new_tokens=None, clip_timestamps='0', hallucination_silence_threshold=None,
        hotwords=hotwords,
    )  # fmt: skip # hand-wrapped call kept readable


def cmd_windows(a: argparse.Namespace) -> None:
    """Run faster-whisper on each recorded window and write its tokens and timings."""
    import numpy as np
    from faster_whisper import BatchedInferencePipeline, WhisperModel
    from faster_whisper.audio import pad_or_trim
    from faster_whisper.tokenizer import Tokenizer
    from faster_whisper.transcribe import get_suppressed_tokens

    if a.device == 'cuda':
        require_gpu_selection()
    manifest = json.loads(a.manifest.read_text())
    entries = manifest['sets'][a.set_name][: a.limit]
    model = WhisperModel(a.model, device=a.device, compute_type=a.compute_type)
    pipe = BatchedInferencePipeline(model)
    tokenizer = Tokenizer(
        model.hf_tokenizer, model.model.is_multilingual, task='transcribe', language=a.language
    )
    audio_cache: dict[str, np.ndarray] = {}
    feats = []
    for item in entries:
        source = item['source']
        if source not in audio_cache:
            audio_cache[source] = np.memmap(a.dumps / source / 'audio.f32', dtype='<f4', mode='r')
        chunk = window_audio(audio_cache[source], item['ranges'])
        feats.append(pad_or_trim(model.feature_extractor(chunk)[..., :-1]))
    for beam in (int(b) for b in a.beam.split(',')):
        for hot in [None, a.hotwords] if a.hotwords else [None]:
            options = build_options(beam, hot)
            options.suppress_tokens = get_suppressed_tokens(tokenizer, [-1])
            rows = []
            t0 = time.perf_counter()
            for start in range(0, len(feats), BATCH):
                _, out = pipe.generate_segment_batched(
                    np.stack(feats[start : start + BATCH]), tokenizer, options
                )
                rows += out
            wall = time.perf_counter() - t0
            tag = f'beam{beam}' + ('_hotwords' if hot else '')
            dump_json(
                a.out / f'windows.{tag}.json',
                {
                    'oracle': 'O-real-F',
                    'model': Path(a.model).name,
                    'set': a.set_name,
                    'beam': beam,
                    'hotwords': hot,
                    'batch': BATCH,
                    'compute_type': a.compute_type,
                    'wall_s': round(wall, 3),
                    'windows': [
                        {
                            'source': e['source'],
                            'window': e['window'],
                            **{k: (list(v) if k == 'tokens' else v) for k, v in r.items()},
                        }
                        for e, r in zip(entries, rows, strict=True)
                    ],
                },
            )
            print(f'{tag}: {len(rows)} windows in {wall:.1f} s')
    write_manifest(a.out)


def words_from_segments(segments: Any) -> list[dict]:
    """Flatten faster-whisper segments into a list of word dicts, skipping empty words."""
    words = []
    for segment in segments:
        for word in segment.words or []:
            text = word.word.strip()
            if text:
                words.append(
                    {
                        'w': text,
                        'start': float(word.start),
                        'end': float(word.end),
                        'speaker': None,
                        'p': float(word.probability),
                    }
                )
    return words


def dump_file_windows(
    model: Any,
    entry: dict,
    path: Path,
    vad: dict | None,
    a: argparse.Namespace,
    regions: dict | None = None,
) -> list:
    """Write ``OUT/windows/<recording>/`` for one file.

    Returns its ``windows.json`` entries (``offset``, ``duration`` and source sample
    ``ranges`` of each window). ``regions`` (a ``wn_regions`` document) replaces the VAD.
    """
    from faster_whisper.tokenizer import Tokenizer
    from faster_whisper.transcribe import get_suppressed_tokens

    tokenizer = Tokenizer(
        model.hf_tokenizer, model.model.is_multilingual, task='transcribe', language=a.language
    )
    recording = entry_recording(entry)
    chunks = wn_regions.chunks_of(regions, recording)['chunks'] if regions else None
    windowed = decode_and_window(
        path, dict(vad) if vad else None, speech=chunks, options=(regions or {}).get('vad')
    )
    target = a.out / 'windows' / recording
    target.mkdir(parents=True, exist_ok=True)
    pcm_s16(windowed['audio']).tofile(target / 'audio.s16')
    doc = file_windows_doc(
        recording_id=recording, audio_sha256=entry.get('sha256'),
        samples=windowed['audio'].shape[0],
        prompt=model.get_prompt(tokenizer, [], without_timestamps=True),
        suppress_tokens=get_suppressed_tokens(tokenizer, [-1]), vad=windowed['options'],
        meta=windowed['meta'], ranges=windowed['ranges'], model=Path(a.model).name,
        language=a.language,
    )  # fmt: skip # hand-wrapped call kept readable
    dump_json(target / 'windows.json', doc)
    return cast(list, doc['windows'])


def entry_recording(entry: dict) -> str:
    """Return the recording id of a manifest entry, from its id or file name."""
    return entry.get('recording_id') or Path(entry['filename']).name.split('.')[0]


def selected_files(files_path: Path, recordings: str | None) -> list[dict]:
    """The manifest's files, or only ``recordings`` (comma list); an unknown id is an error."""
    files = json.loads(files_path.read_text())['files']
    if not recordings:
        return cast(list[dict], files)
    wanted = [r for r in recordings.split(',') if r]
    by_id = {entry_recording(e): e for e in files}
    missing = [r for r in wanted if r not in by_id]
    if missing:
        raise SystemExit(f'{files_path}: no recording {missing}')
    return [by_id[r] for r in wanted]


def cmd_hyp(a: argparse.Namespace) -> None:
    """Transcribe the selected files with faster-whisper and write the hypotheses."""
    import faster_whisper
    from faster_whisper import BatchedInferencePipeline, WhisperModel

    if a.device == 'cuda':
        require_gpu_selection()
    files = selected_files(a.files, a.recordings)
    model = WhisperModel(a.model, device=a.device, compute_type=a.compute_type)
    pipe = BatchedInferencePipeline(model)
    vad = json.loads(a.manifest.read_text())['vad'] if a.manifest else None
    regions = wn_regions.load(a.speech_regions) if a.speech_regions else None
    metas = {
        entry_recording(e): dump_file_windows(
            model, e, a.audio_root / e['filename'], vad, a, regions
        )
        for e in files
    }
    for beam in (int(b) for b in a.beam.split(',')):
        for hot in [None, a.hotwords] if a.hotwords else [None]:
            system = f'fw{faster_whisper.__version__}-{Path(a.model).name}-beam{beam}' + (
                '-hotwords' if hot else ''
            )
            timings, tokens = [], {}
            for entry in files:
                path = a.audio_root / entry['filename']
                recording = entry_recording(entry)
                t0 = time.perf_counter()
                with (
                    wn_regions.replaces_vad(wn_regions.chunks_of(regions, recording))
                    if regions
                    else nullcontext()
                ):
                    segments, info = pipe.transcribe(
                        str(path), language=a.language, batch_size=BATCH, beam_size=beam, word_timestamps=True,
                        without_timestamps=True, hotwords=hot, **({'vad_parameters': dict(vad)} if vad else {}),
                    )  # fmt: skip # hand-wrapped call kept readable
                    segments = list(segments)
                words = words_from_segments(segments)
                wall = time.perf_counter() - t0
                tokens[recording] = tokens_by_window(
                    [(s.seek, s.tokens) for s in segments], metas[recording]
                )
                target = a.out / system
                target.mkdir(parents=True, exist_ok=True)
                dump_json(
                    target / f'{recording}.json',
                    {'schema': HYP_SCHEMA, 'recording_id': recording, 'system': system,
                     'system_meta': {'engine': 'faster-whisper', 'version': faster_whisper.__version__, 'model': Path(a.model).name, 'beam': beam, 'hotwords': hot, 'compute_type': a.compute_type},
                     'audio_sha256': entry.get('sha256'), 'duration_s': float(info.duration), 'words': words, 'turns': []},
                )  # fmt: skip # hand-wrapped call kept readable
                timings.append(
                    {
                        'recording_id': recording,
                        'audio_s': float(info.duration),
                        'wall_s': round(wall, 3),
                    }
                )
                print(
                    f'{system} {recording}: {len(words)} words, {info.duration / wall:.1f}x real time',
                    file=sys.stderr,
                )
            merge_timing(a.out, system, timings)
            merge_tokens(a.out, system, tokens)
            print(a.out / system)


def main() -> None:
    """Dispatch the dump, windows and hyp subcommands."""
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest='cmd', required=True)
    d = sub.add_parser('dump', help='decode, VAD and windows of every manifest source (CPU)')
    d.add_argument('--manifest', type=Path, required=True)
    d.add_argument('--datasets', type=Path)
    d.add_argument('--karpathy', type=Path)
    d.add_argument('--lid-clips', type=Path)
    d.add_argument('--out', type=Path, required=True)
    d.set_defaults(func=cmd_dump)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            '--model', required=True, help='CTranslate2 model directory or faster-whisper id'
        )
        p.add_argument('--beam', default='1,5', help='comma list of beam sizes')
        p.add_argument('--hotwords', help='also run each beam with these hotwords')
        p.add_argument('--language', default='en')
        p.add_argument('--device', choices=['cuda', 'cpu'], default='cuda')
        p.add_argument('--compute-type', default='float16')
        p.add_argument('--out', type=Path, required=True)

    w = sub.add_parser('windows', help='per-window decode of an oracle set (GPU)')
    w.add_argument('--manifest', type=Path, required=True)
    w.add_argument('--dumps', type=Path, required=True)
    w.add_argument('--set', dest='set_name', choices=['O20', 'O200'], required=True)
    w.add_argument('--limit', type=int)
    common(w)
    w.set_defaults(func=cmd_windows)

    h = sub.add_parser('hyp', help='whole-file hypotheses through the batched pipeline (GPU)')
    h.add_argument('--files', type=Path, required=True, help='a parity_*.json corpus manifest')
    h.add_argument('--audio-root', type=Path, required=True)
    h.add_argument('--manifest', type=Path, help='wn_oracle_windows.json, for its VAD options')
    h.add_argument('--recordings', help='comma list of recording ids (default: every file)')
    h.add_argument(
        '--speech-regions',
        type=Path,
        help='ot-speech-regions/v1 (wn_regions.py): decode these chunks instead of Silero VAD',
    )
    common(h)
    h.set_defaults(func=cmd_hyp)
    a = ap.parse_args()
    if a.cmd == 'dump' or a.device == 'cpu':
        refuse_forbidden_gpu()
    else:
        ensure_cuda12_runtime()
    a.func(a)


if __name__ == '__main__':
    main()
