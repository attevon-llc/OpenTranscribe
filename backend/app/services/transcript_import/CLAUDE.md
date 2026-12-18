# transcript_import: transcripts that did not come from our ASR

The v0.10.0 design notes (#797). Two callers write a `MediaFile` with
segments and no media through this package: the **transcript importer** (`POST /api/imports/transcript`,
`tasks/transcript_import/transcript_import_task.py`) and the **RAG-eval corpus injector**
(`app/scripts/corpus_injection`, #403, a thin caller of the same writer). Do not copy either
side's logic into the other: move it here.

| Module | Job |
|---|---|
| `model.py` | `Turn`, `Word`, `MeetingDoc`, `TimingInfo`: what every producer fills |
| `timings.py` | `resolve_timings`: real vs synthetic provenance, all-or-nothing per file |
| `ids.py` | deterministic file/segment/speaker uuids and the content hash |
| `rows.py` | pure row construction (`build_segment_rows`, `separate_duplicate_spans`) |
| `writer.py` | `upsert_media_file`, `get_or_create_speakers`, `write_segments`, `refresh_recorded_date` |
| `service.py` | `parse_import` (pure), `write_import` (rows, flushed not committed), `downstream_tasks` |
| `submit.py` | the route's one call: legal gate, parse (a 422 for a bad file), stage, queue |
| `staging.py` | the uploaded bytes between the request and the worker (Redis, TTL 1 h) |
| `parsers/` | `TranscriptParser` per format; `registry.get_parser(token)`; `base.assemble` is the one place cues become a `MeetingDoc` |

Eval-only rows (`rag_eval` metadata, the injected content type, the "points at nothing" storage
key, the corpus-record date) stay in `backend/app/scripts/corpus_injection/eval_rows.py`; `CorpusInfo` and
`InjectionRecord` in `backend/app/scripts/corpus_injection/model.py`.

## Rules that are not obvious

- **Writer invariants** (`writer.py` docstring has the evidence): status `COMPLETED`, never
  `PENDING` (swept after 30 min) or `PROCESSING` (startup recovery deletes the segments);
  `completed_at` left `NULL` so the 10-minute recovery sweep cannot queue work the owner did not
  ask for; the recorded date only through the shared resolver, so it always carries provenance.
- **Speaker labels are used verbatim**, never through `asr/base.normalize_speaker_label` (it hashes
  names away). Speakers are `verified=False` and never auto-linked to a profile.
- **Parsers are pure functions of bytes** and raise `TranscriptParseError` with a fixed sentence;
  the library's message (which can quote file content) is never forwarded. The format is declared
  by the caller; nothing sniffs.
- **Captions go through `webvtt-py`** (pinned 0.9.0 in `requirements.txt` and `requirements-lite.txt`; one library
  reads SRT, WebVTT and SBV, decodes BOM/UTF-16, splits CR/LF/CRLF). Do not add a second caption
  parser. Repairs a parser makes are counted in `doc.extra["parse_warnings"]` (`end_before_start`,
  `negative_start`, `empty_text`, `cues_skipped_invalid`) so they are reported, not hidden.
- **`Name:` prefixes in SRT/SBV are a heuristic**, applied only when the caller sets
  `ParseHints.speaker_prefix_names`; a WebVTT `<v Name>` span is a declared speaker and always used.
- Imported text is untrusted RAG input: data, never instructions (masking rules unchanged).
- `ot_json` reads schema **v1** (the original export) and **v2** (`schemas/transcript_export_v2.TranscriptExportV2`,
  the model the exporter builds, so a round trip is lossless: `tests/api/test_transcript_import_routes.py`).
  A v2 file contributes speaker labels with display names, word timings, the language, the recorded date and the summary
  with its template stamp (`MeetingDoc.declared`).
- **An imported file has no media.** `source_kind = 'import'`, `content_type` `text/vnd.opentranscribe.imported-transcript`,
  `storage_path` the `no-media/user_{uid}/file_{fid}.imported` sentinel (never an object; the storage seam refuses it),
  `file_size = 0`, `completed_at` NULL (an import never dispatches speaker attributes, so it is never "complete" to the
  recovery sweep, which would otherwise re-enable a summary the owner turned off).
- **The recorded date** a person types, or an export states, is stored manual and locked (the facts task re-derives from
  the imported file's own name otherwise); the exporting server's own source stays in the candidate's evidence.
- **Size cap** `TRANSCRIPT_IMPORT_MAX_BYTES` (8 MiB; the bundled nginx `/api/` ceiling is 10m, so a larger cap needs
  `client_max_body_size` raised on `/api/imports/transcript`).
