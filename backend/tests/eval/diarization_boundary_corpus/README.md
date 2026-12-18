# Diarization boundary benchmark corpus (issue #193)

Test corpus + ground truth for measuring and tuning the speaker-boundary fix. **Audio and
`*.rawinfer.json` caches are NOT committed** (see `.gitignore`); only references, manifests and
`download.sh` scripts are, so the corpus is reproducible. Keep your own backup of the downloaded
audio; it is not recoverable from the repository. The Karpathy clips are local development test
material only, never published results.

## Layout

```text
diarization_boundary_corpus/
  corpus.json                   # manifest (one entry per file)
  <dataset>/<file_id>/          # download.sh, audio.wav (gitignored), reference.*.json/rttm, provenance.md
  karpathy/                     # reusable acceptance clips and the committed hand-labelled reference.rttm
  cache/                        # GPU-once rawinfer fixtures (gitignored)
```

The full file list, the cloud-provider test procedure and the benchmark harness are on the
[diarization boundary correction](../../../../docs-site/docs/developer-guide/diarization-boundary-correction.md)
page.

## Workflow

The backend container mounts only `backend/` as `/app`, so this folder is not visible inside it;
stage inputs with `docker compose cp` into the worker's `/tmp`. The stack must be up through
`./opentr.sh start dev`.

1. **Download**: `bash <dataset>/<id>/download.sh` (yt-dlp and ffmpeg make a 16 kHz mono WAV).
2. **Hand-label** in the segment UI, then run the +/-2 s seam audit in Audacity
   (`python -m scripts.make_seam_labels emit transcript.json --out seams.txt`).
3. **Export the reference** in the container with
   `app.services.transcription.transcript_comparison.export_word_reference(db, file_id, "reference.words.json", "reference.rttm")`,
   and build `reference.turns.rttm` with
   `python -m scripts.make_seam_labels to-rttm corrected.txt --out reference.turns.rttm`.
4. **Public datasets** ship RTTM directly (AMI, VoxConverse) or via `scripts/nlp_to_rttm.py`
   (Earnings-21).
5. **Score**: `python -m scripts.benchmark_boundary --corpus <path>/corpus.json --models large-v3 --smoothing sweep --out <outdir>`
   (`--help` lists `--cache-dir`, `--ref-dir`, `--datasets`, `--sample`, `--bootstrap`).

## Metrics

Headline **WSER** (`wser` in `backend/tests/fixtures/diarization_scoring.py`) plus bleed-island count; cpWER
(meeteval) and DER (pyannote.metrics, collar 0.25 and 0) are cross-checks.
Frozen regression data: [`../../fixtures/boundary/README.md`](../../fixtures/boundary/README.md).
