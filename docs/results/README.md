# Measured results

Benchmark and evaluation results that code, tests or the papers cite. A folder here holds the
numbers and the note that says how they were measured. User documentation is in `docs-site/docs/`.

## Archived: diarization VRAM profile (v0.6.x)

The folder `docs/diarization-vram-profile/` held the VRAM measurements of the Python pyannote
pipeline, which v0.7.0 removed. It was 210 files and 61 MB, so it left the tree. Git history still
has every file; nothing was rewritten.

| Field | Value |
|---|---|
| Archive | `diarization-vram-profile-v0.6.x.tar.gz` |
| SHA-256 | `e9a23ef4284546389e13202694b8167e114e682e0b9148fb4c246d5dac704a44` |
| Files | 210 |
| Size | 3,353,031 bytes |
| Last commit with the folder | `4bfd587b0f8521536460161d2a82547db12504b7` |
| Made with | `git archive --format=tar.gz -o diarization-vram-profile-v0.6.x.tar.gz 4bfd587b0 docs/diarization-vram-profile` |

The archive is attached to the GitHub release that follows this change. Paths inside it start
with `docs/diarization-vram-profile/`. To read one file without the archive:
`git show 4bfd587b0:docs/diarization-vram-profile/README.md`. <!-- move-map: keep -->

Known stale reference inside the archive: its `README.md` says the harness ran through
`docker-compose.benchmark.yml`. No such file exists in the repository; the harness
(`vram-probe-diarization.py`) and its compose file were removed with the Python pipeline.
