# v0.8.0 bug-fix plan (2026-12-06)

Owner ruling (2026-12-06): bugs found while building v0.8.0 are **not filed as GitHub issues**. Each
one is planned here and fixed in the v0.8.0 code, red test first, in the lane that owns that code.
Findings, evidence and line numbers: `v080_milestone_pull_in_review.md` §3–§4 (IDs below). Mark a row
done with its commit when the lane's branch merges into `integration/v080-w9`.

## Rules for every fix

1. Re-verify the finding against the current tree first (line numbers drift); a PLAUSIBLE finding that
   does not reproduce is closed here with one line saying why.
2. One commit per finding: the failing test first (show it red), then the fix.
3. A v0.7.0 defect also gets a "v0.7.x backport candidate" line in its commit body.

## Assignments

| ID | Defect (short) | Status | Lane |
|---|---|---|---|
| E-1 | Editing a redacted segment saves the masked text over the original | coding | TXE |
| E-2 (1) | A text edit leaves word timings stale; media redaction trusts them | coding | TXE |
| E-2 (2) | Re-align an edited segment's words through the engine `Align` call | after RF-AL merges | ALN (new) |
| E-3 / U-17 | Reprocess API cannot reach `speaker_clustering`; one stage registry | coding | TXE |
| #1384 | Chunking-settings provenance on the index run record | coding | TXE |
| E-6 | Security scan passes a leg it never examined | coding | TXE |
| E-4 / #624 | Profile centroid as top kNN hit hides a real match; parity fixture | coding | SPK |
| E-5 | GDPR voiceprint erasure reports success after a failed delete | coding | SPK |
| U-7 | yt-dlp download read whole into RAM | coding | SPK |
| U-10 / U-11 / U-18 | Ingest caps; one extension table; yt-dlp output lookup | coding | SPK |
| U-1 / U-3 / U-8 / U-15 / U-16 | Browser extraction: `.mp3` mislabel, 2 GB drop, ffmpeg.wasm never freed, dead modal, uncapped metadata | coding (fix in place, FX-0 open) | FX |
| U-2 | Waveform GET misses the stored shape and decodes in the request | coding | FX |
| U-9 | Download-stream cleanup leaves the store "processing" | coding | FX |
| U-19 | Recorder hardcodes `audio/webm;codecs=opus`, no `isTypeSupported` | with the live capture rewrite | L4-F |
| U-4 / U-5 / U-12 / #1385 | Status GET scan, COMPLETED without transcript, engine cancel, fault injection | done (7 commits) | SH |
| G-1 | A transient engine error in redaction marks the detector FAILED, so the LLM guard refuses permanently | not started | SHG (new) |
| G-2 | Cleanup purge after a failed engine cancel | not started | SHG (new) |
| U-6 | Engine `Probe` from the sandboxed child; drop Python ffprobe/exiftool and whole-file downloads | after L1D-M merges | MP (new) |
| E-7 | Engine result echoes the ASR task that ran; `translated_text` is dead | after L1D-M merges | MP (new) |
| U-13 | Scratch WAV sent with `audio_stream_index > 0` | with the engine decode path | MP (new) |
| U-14 | Subtitle burn-in and audio export still Python FFmpeg | after L1D-M + PB-E | PB follow-up |
| SPK-N | Batch diarization defaults to `max_speakers = 20` (`DEFAULT_TRANSCRIPTION_MAX_SPEAKERS`), so meetings with more speakers get merged. Owner rule (2026-12-06): detect any number; `min_speakers`/`max_speakers`/`num_speakers` removed end to end (engine proto fields reserved, backend, settings + migration, API, UI, i18n, docs) | coding | SPKN |

## New lanes this plan adds

- **SHG** (sonnet / medium, small): G-1 and G-2 in the self-healing area, on top of the merged SH branch.
- **MP** (sonnet / high): U-6, E-7, U-13 on the engine media child (`ot_engine_audio::ffmpeg`), after
  L1D-M merges; its proto edits go after OW's renames (already on integration).
- **ALN** (sonnet / medium, small): E-2 part 2 once RF-AL's `Align` lands.
