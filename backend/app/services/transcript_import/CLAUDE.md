# transcript_import: transcripts that did not come from our ASR

Plan: `docs/design/v0100_plan.md` section 12 (#797). Two callers write a `MediaFile` with
segments and no media through this package: the **transcript importer** (parsers here; the
service, endpoint and task are L-IMP2) and the **RAG-eval corpus injector**
(`app/scripts/corpus_injection`, #403, a thin caller of the same writer). Do not copy either
side's logic into the other: move it here.

| Module | Job |
|---|---|
| `model.py` | `Turn`, `Word`, `MeetingDoc`, `TimingInfo`: what every producer fills |
| `timings.py` | `resolve_timings`: real vs synthetic provenance, all-or-nothing per file |
| `ids.py` | deterministic file/segment/speaker uuids and the content hash |
| `rows.py` | pure row construction (`build_segment_rows`, `separate_duplicate_spans`) |
| `writer.py` | `upsert_media_file`, `get_or_create_speakers`, `write_segments`, `refresh_recorded_date` |
| `parsers/` | `TranscriptParser` per format; `registry.get_parser(token)`; `base.assemble` is the one place cues become a `MeetingDoc` |

Eval-only rows (`rag_eval` metadata, the injected content type, the "points at nothing" storage
key, the corpus-record date) stay in `scripts/corpus_injection/eval_rows.py`; `CorpusInfo` and
`InjectionRecord` in `scripts/corpus_injection/model.py`.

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
- **Captions go through `webvtt-py`** (pinned 0.9.0 in all three requirements files; one library
  reads SRT, WebVTT and SBV, decodes BOM/UTF-16, splits CR/LF/CRLF). Do not add a second caption
  parser. Repairs a parser makes are counted in `doc.extra["parse_warnings"]` (`end_before_start`,
  `negative_start`, `empty_text`, `cues_skipped_invalid`) so they are reported, not hidden.
- **`Name:` prefixes in SRT/SBV are a heuristic**, applied only when the caller sets
  `ParseHints.speaker_prefix_names`; a WebVTT `<v Name>` span is a declared speaker and always used.
- Imported text is untrusted RAG input: data, never instructions (masking rules unchanged).
- `ot_json` reads schema **v1** (the current export). v2 arrives with L-IMP2: the model is
  `schemas/transcript_export_v2.TranscriptExportV2` (the exporter builds it; it ignores unknown fields).
  A v2 file already parses with the v1 reader (`filename`, `segments[].speaker/text/times` are kept).
