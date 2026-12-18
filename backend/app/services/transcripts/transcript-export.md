# Transcript export (`transcript_export_*`)

`transcript_export_service.build_export_content` is the dispatcher for `txt json csv srt vtt md`; the formats live beside it.
Format token == file extension, hence `md`, not `markdown`. The dispatcher ends in an explicit `csv` branch and a raise: a token
added to `VALID_FORMATS` without a builder used to be silently served as CSV.

- **Seam** — `transcript_export_turns.py`: `masked_segments` (the one masking path), `group_turns` (the one turn rule),
  `merge_by_timestamp`. `transcript_export_text.py` holds TXT/CSV, `transcript_export_json.py` the JSON v2 document,
  `transcript_export_markdown.py` holds `md` (issue #564). YAML front matter is written only through `yaml_scalar` and body text is
  escaped by `escape_line`, both in `transcript_export_markdown_text.py`. Every builder is a pure function of already-masked data
  (no DB, no clock) so a batch collector can reuse it (#796).
- **The AI summary rides in `md` and `json`** (`include_summary`, default true; the v0.10.0 design notes).
  `transcript_export_summary.summary_for_export` masks it under the SAME `cfg` and reveal set as the segments: a category the
  viewer may reveal in the transcript is revealed in the summary too, a locked one never. `SummaryMaskingUnavailableError` becomes
  a 503 in the endpoint (`_export_summary`), never a summary-less document, which would read as "this file has no summary".
- **Markdown layout** — `# Title`, `## Summary` (sections in `summary_envelope.ordered_sections` order, drawn generically by
  `transcript_export_summary_markdown.py`), `## Transcript`; the front matter gains `summary_template` (the stamped template
  name). With no summary the document is byte-identical to before. The two headings and the envelope's section titles are English
  (the backend stays translation-free; the labels the frontend sends cover only the transcript lines).
- **JSON v2** — `schemas/transcript_export_v2.TranscriptExportV2` is the one model: the exporter builds it, the importer (L-IMP2)
  reads it, and the published JSON Schema `docs-site/static/schemas/opentranscribe-transcript-v2.json` is generated from it by
  `scripts/build/generate-transcript-schema.py --write` (`--check` runs in `tests/unit/transcript_import/test_json_export_v2.py`). v1 fields (`filename`,
  `duration`, `segments[].speaker`) stay, so a v1 reader still reads a v2 file. `summary.data` is the masked summary without its
  top-level `metadata`; `summary.template` is that block's stamp.
- **`words` carry the ORIGINAL words**, so a segment's timings are written only when masking left its text unchanged, and only
  when every word has text and both times (all or nothing). A masked or withheld segment has no `words` key.
