"""S9: lightweight-model and LID candidate measurements. Run by the coordinator in throwaway
containers under <repo>/.claude/tmp/, never installed on the host.

Subcommands (each writes one ot-spike-result/v1 and, where it transcribes, ot-parity-hyp/v1):

  whisper   Whisper small/base/distil-large-v3 (or any CT2 dir) through faster-whisper, GPU or
            CPU int8: the reference for what ct2rs will reproduce.
  nemo      Parakeet TDT-CTC 110M through NeMo: word timestamps verified, or reported absent.
  sherpa    Optional: sherpa-onnx Parakeet int8 on CPU.
  lid       LID candidates over `<clips-dir>/<lang>/*.wav` (Common Voice CC0 fixture, >= 5 clips
            each of en, de, fr, es, ja, zh, ar, hi): faster-whisper `detect_language` and
            SpeechBrain VoxLingua107 ECAPA, written as `records.json` for
            `spike-whisper-ct2 lid-threshold`.

Moonshine is a documentation read only (recorded in the result notes, see MOONSHINE_FINDING).
"""

from __future__ import annotations

import argparse
import json
import re
import resource
import time
from pathlib import Path
from typing import Any

import spike_io

MOONSHINE_FINDING = (
    'Moonshine: documentation read only. README (https://github.com/moonshine-ai/moonshine): '
    'MIT code, MIT weights except legacy non-English non-streaming models under the '
    'non-commercial Moonshine Community License. API reference '
    '(https://moonshine-voice.readthedocs.io/en/latest/api/classes/): word timings are said to '
    'arrive through a TranscriptEventListener and the transcript_line_t struct, but the class '
    'page names no word-timestamp field or enabling option; the Speech to Text options page and '
    'transcript_line_t must be read to confirm. Treat as NO confirmed word timestamps until then.'
)


def peak_rss_kib() -> int:
    """Peak resident set size of this process in KiB (Linux `ru_maxrss`)."""
    return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


def lid_label_to_code(label: str) -> str:
    """`'en: English'` (VoxLingua107) or `'<|en|>'` or `'en'` to the bare code `'en'`."""
    match = re.match(r'\s*(?:<\|)?([A-Za-z-]+)', label)
    return match.group(1).lower() if match else label.lower()


def lid_record(clip: str, truth: str, scored: list[tuple[str, float]]) -> dict[str, Any]:
    """One `LidRecord` (the shape `spike-asr-common::lid` reads): top-5, best first."""
    top = sorted(((lid_label_to_code(k), float(p)) for k, p in scored), key=lambda kv: -kv[1])[:5]
    return {'clip': clip, 'truth': truth, 'top': [[k, p] for k, p in top]}


def write_candidate_result(
    path: Path, candidate: str, device: str, metrics: dict[str, Any], pins: dict[str, str]
) -> None:
    """The per-candidate result: WER inputs live in the hypotheses, this holds speed and memory."""
    spike_io.write_result(
        path,
        'S9',
        'light_candidates.py',
        {'candidate': candidate, 'device': device},
        metrics | {'peak_rss_kib': peak_rss_kib()},
        pins,
        [MOONSHINE_FINDING],
    )


def cmd_whisper(args: argparse.Namespace) -> None:
    import hashlib

    from faster_whisper import WhisperModel, __version__
    from fw_reference import words_from_segments

    if args.device == 'cuda':
        spike_io.guard_gpu()
    model = WhisperModel(args.model_dir, device=args.device, compute_type=args.compute_type)
    rows = []
    for recording_id, path in spike_io.load_manifest(args.corpus, args.audio_dir):
        started = time.perf_counter()
        segments, info = model.transcribe(
            str(path),
            language=args.language,
            beam_size=5,
            word_timestamps=True,
            vad_filter=False,
            condition_on_previous_text=False,
        )
        words = words_from_segments(segments)
        wall = time.perf_counter() - started
        spike_io.write_hyp(
            args.out_dir,
            recording_id,
            f'light-{args.label}-{args.device}',
            {'asr_provider': 'faster-whisper', 'asr_model': args.label},
            hashlib.sha256(path.read_bytes()).hexdigest(),
            info.duration,
            words,
        )
        rows.append(
            {
                'id': recording_id,
                'audio_s': info.duration,
                'wall_s': wall,
                'rtfx': info.duration / wall,
            }
        )
    write_candidate_result(
        args.result, args.label, args.device, {'files': rows}, {'faster-whisper': __version__}
    )


def cmd_nemo(args: argparse.Namespace) -> None:
    import nemo
    import nemo.collections.asr as nemo_asr

    if args.device == 'cuda':
        spike_io.guard_gpu()
    model = nemo_asr.models.ASRModel.from_pretrained('nvidia/parakeet-tdt_ctc-110m')
    rows = []
    for recording_id, path in spike_io.load_manifest(args.corpus, args.audio_dir):
        started = time.perf_counter()
        out = model.transcribe([str(path)], timestamps=True)
        wall = time.perf_counter() - started
        stamps = getattr(out[0], 'timestamp', None) or {}
        words = stamps.get('word', [])
        rows.append(
            {
                'id': recording_id,
                'wall_s': wall,
                'word_timestamps_present': bool(words),
                'words': len(words),
            }
        )
        converted = [
            {'w': w['word'], 'start': w['start'], 'end': w['end'], 'speaker': None, 'p': None}
            for w in words
        ]
        spike_io.write_hyp(
            args.out_dir,
            recording_id,
            'light-parakeet-110m',
            {'asr_provider': 'nemo', 'asr_model': 'parakeet-tdt_ctc-110m'},
            '',
            0.0,
            converted,
        )
    write_candidate_result(
        args.result,
        'parakeet-tdt-ctc-110m',
        args.device,
        {'files': rows},
        {'nemo': nemo.__version__},
    )


def cmd_sherpa(args: argparse.Namespace) -> None:
    import sherpa_onnx

    spike_io.write_result(
        args.result,
        'S9',
        'light_candidates.py',
        {'candidate': 'sherpa-onnx'},
        {
            'status': 'sherpa_onnx imported; wire the recogniser to the model dir in --model-dir',
            'version': sherpa_onnx.__version__,
        },
    )


def _clips(clips_dir: Path) -> list[tuple[str, str, Path]]:
    out = []
    for lang_dir in sorted(p for p in clips_dir.iterdir() if p.is_dir()):
        out.extend(
            (f'{lang_dir.name}/{wav.name}', lang_dir.name, wav)
            for wav in sorted(lang_dir.glob('*.wav'))
        )
    return out


def cmd_lid(args: argparse.Namespace) -> None:
    records: list[dict[str, Any]] = []
    pins: dict[str, str] = {}
    if args.engine == 'whisper':
        from faster_whisper import WhisperModel, __version__
        from faster_whisper.audio import decode_audio

        pins['faster-whisper'] = __version__
        model = WhisperModel(args.model_dir, device=args.device, compute_type=args.compute_type)
        for clip, truth, path in _clips(args.clips_dir):
            audio = decode_audio(str(path), sampling_rate=16000)
            _, _, all_probs = model.detect_language(audio, language_detection_segments=args.probes)
            records.append(lid_record(clip, truth, list(all_probs)))
    else:
        import speechbrain
        from speechbrain.inference.classifiers import EncoderClassifier

        pins['speechbrain'] = speechbrain.__version__
        classifier = EncoderClassifier.from_hparams(
            source='speechbrain/lang-id-voxlingua107-ecapa', savedir=str(args.savedir)
        )
        labels = classifier.hparams.label_encoder.ind2lab
        for clip, truth, path in _clips(args.clips_dir):
            probs, _, _, _ = classifier.classify_file(str(path))
            scores = probs.squeeze().exp().tolist()
            records.append(lid_record(clip, truth, [(labels[i], s) for i, s in enumerate(scores)]))
    args.records_out.parent.mkdir(parents=True, exist_ok=True)
    args.records_out.write_text(json.dumps(records, indent=2) + '\n')
    spike_io.write_result(
        args.result,
        'S9',
        'light_candidates.py',
        {'engine': args.engine, 'probes': args.probes},
        {'clips': len(records)},
        pins,
        [
            MOONSHINE_FINDING,
            'SpeechBrain VoxLingua107 ECAPA weights: confirm the licence line on '
            'the model card and record it here before any decision.',
        ],
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='cmd', required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument('--result', type=Path, required=True)
    common.add_argument('--device', default='cuda', choices=['cuda', 'cpu'])
    corpus = argparse.ArgumentParser(add_help=False)
    corpus.add_argument('--corpus', type=Path, required=True)
    corpus.add_argument('--audio-dir', type=Path, required=True)
    corpus.add_argument('--out-dir', type=Path, required=True)

    p = sub.add_parser('whisper', parents=[common, corpus])
    p.add_argument('--model-dir', required=True)
    p.add_argument('--label', required=True)
    p.add_argument('--compute-type', default='int8_float16')
    p.add_argument('--language', default='en')
    p.set_defaults(func=cmd_whisper)
    p = sub.add_parser('nemo', parents=[common, corpus])
    p.set_defaults(func=cmd_nemo)
    p = sub.add_parser('sherpa', parents=[common])
    p.set_defaults(func=cmd_sherpa)
    p = sub.add_parser('lid', parents=[common])
    p.add_argument('--engine', choices=['whisper', 'speechbrain'], required=True)
    p.add_argument('--clips-dir', type=Path, required=True)
    p.add_argument('--records-out', type=Path, required=True)
    p.add_argument('--probes', type=int, default=1)
    p.add_argument('--model-dir', default='')
    p.add_argument('--compute-type', default='int8')
    p.add_argument('--savedir', type=Path, default=Path('pretrained_lid'))
    p.set_defaults(func=cmd_lid)
    args = parser.parse_args()
    args.func(args)


if __name__ == '__main__':
    main()
