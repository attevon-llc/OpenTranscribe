# FLAC against raw PCM for the live-session archive

Question: how much smaller is a lossless FLAC than the 16 kHz mono signed 16-bit PCM the live
archive stores today (115.2 MB per hour)?

## Method

- Audio: the 16 AMI test-split meetings (`docs/results/benchmark-corpus/parity_ami_test16.json`, headset
  mix) and the 8 ICSI meetings (`docs/results/benchmark-corpus/parity_icsi_s8.json`). Both corpora are
  released under CC BY 4.0 (`docs/whitepaper/datasets.md`); no audio is committed.
- Each file was decoded to 16 kHz mono s16le with FFmpeg 9.1 (the pinned version) and piped into
  `-c:a flac` (default compression level) writing to a pipe, so only the encoded size was kept.
- PCM size is the file's duration times 32,000 bytes per second. Ratio is FLAC bytes over PCM bytes.

## Result

| Corpus | Files | PCM | FLAC | Ratio | Per-file range |
|---|---|---|---|---|---|
| AMI test split | 16 | 1,044 MB | 404 MB | 0.387 | 0.288 to 0.593 |
| ICSI | 8 | 925 MB | 446 MB | 0.482 | 0.449 to 0.598 |
| All | 24 | 1,970 MB | 850 MB | 0.432 | 0.288 to 0.598 |

FLAC is about 43 % of the PCM size, a saving of about 57 %: roughly 50 MB per recorded hour
instead of 115 MB. The worst single file still saves 40 %. The plan's
bar for switching the archive to FLAC was a saving of at least 30 %, so the measurement clears it.

The result depends on the recording: background noise compresses less well, near-silence far
better. The per-file range is wide (0.29 to 0.60), so the ICSI row is the cautious estimate for a
noisy room.
