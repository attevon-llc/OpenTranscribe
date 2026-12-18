# Exports, captions and browser playback

Moved from `services/CLAUDE.md`; every rule still applies.

- **Media in/out** — `services/media_sources/media_download_service.py` (yt-dlp), `media_mirror_*.py`, `services/media_sources/protected_media_providers.py`
  + `protected_media_plugins/` (+ `services/media_sources/media_source_resolution.py`), `storage/` (`client`, `objects`, `presigned`, `object_controls`, `temp_audio`) +
  `services/storage/storage_backend.py` (**see below**), `services/captions/subtitle_service.py`, `services/files/formatting_service.py`.
  **Every export surface takes a required redaction config** (#85, see the gotcha below).
- **Transcript export** — `transcript_export_service.build_export_content` dispatches `txt json csv srt vtt md`; the
  shared seam is `services/transcripts/transcript_export_turns.py`, every builder is a pure function of already-masked data, and `md` and
  `json` also carry the viewer-masked AI summary (503 on a masking outage, never a summary-less document). Layout,
  masking rules, JSON v2 and its published schema: `backend/app/services/transcripts/transcript-export.md`.

- **Word and PDF transcript documents** — `transcript_document/` (**own CLAUDE.md**, #1278):
  an async job (`POST /files/{uuid}/export/document` -> `tasks/transcript_document.py`), never the
  sync `GET .../export` (which answers 400 for `docx`/`pdf`). One layout model feeds both
  renderers; fpdf2 (LGPL-3.0, unmodified) writes the PDF, python-docx the DOCX. The export
  decision (`redaction/export_policy.resolve_export_reveal`: `export_locked` beats any reveal) and
  the reveal audit (`redaction/reveal_audit.py`) are shared by every export surface, so a new
  surface calls them instead of re-deriving the rule.

- **Captions** — `captions/` is the ONE caption cue segmenter (broadcast rules, sources in
  `captions/rules.py`): the player track (`GET /files/{uuid}/captions`), the subtitle
  download, the bulk ZIP, the burned-in video and the SRT/VTT transcript export all cut cues
  there, so the player and every download agree. `captions/source.py` is the one loader:
  masked text (never written back to the ORM), canonical speaker labels. Cue times come from
  word timestamps when the words still match the text, mapped through redaction placeholders
  by a character diff; otherwise they are interpolated by character position and the WebVTT
  says so in a `NOTE`. `captions/scripts.py` holds the per-script rules (kinsoku, katakana
  words and number+counter kept whole, Thai/Lao/Khmer/Myanmar cut only at the recognizer's
  word boundaries or Thai syllable-safe points, display-column width) — dictionary-free, so a
  Chinese/Japanese break can still fall inside a word; a speaker name too long to share a line
  goes on a line of its own (`label_needs_own_line`). **Every plain-text surface masks `blur` as `label`**
  (`redaction/export_policy.plain_text_policy`): `blur`'s placeholder wraps the ORIGINAL word
  for CSS to blur, so in a file it was the original in clear (all six export formats leaked
  it before this).

- **Browser playback** — `playback/` (the media playback design notes). Some originals do
  not play in Firefox or Chromium (AIFF, WMA, ALAC, AC-3 audio; AVI/WMV/MPEG/TS/FLV/3GP/ProRes video; a video
  whose sound does not play). Nothing is stored for them: `services/playback/decision.py` (measured tables over ffprobe's names; the facts come from the
  engine's `MediaService.Probe` via `services/playback/probe.py`, the backend runs no ffprobe) picks `direct | hls_copy | hls_video | hls_audio` (copy keeps the picture, re-encodes the sound) into `media_file.playback_profile`;
  `delivery.resolve_delivery` turns profile, settings and the engine's `playback.v1` feature into what the
  player loads (`/stream-url`, `POST /files/{uuid}/playback-session`, the speaker preview). HLS sessions live
  on the engine (`engine_client/playback.py`); `api/endpoints/files/playback.py` proxies them behind an HMAC
  path token (`tokens.py`) and one indexed SELECT per request, with one uniform 404. No engine, or an old
  one, means `playback: "unavailable"` and the original. `playback_path` stays a third media object (the
  `pre_render` playlist `<storage_path>.hls/main.m3u8`, deleted only by `pre_render_storage.delete_playback_artifact`, whole prefix;
  its render record `playback_profile["render"]` names route, track and `max_height`, and only a render that fits the current
  settings is served, from storage through the same proxy with a `stored` token; a stale one is retired and re-rendered): purge, takedown tag/untag and the quarantine backfill handle it. Delete,
  erasure, takedown and a track change queue `media.purge_playback_cache` (`purge_service.queue_purge`);
  `tasks/playback_migration.py` retires old `.playback.m4a` objects (once the engine serves playback).
