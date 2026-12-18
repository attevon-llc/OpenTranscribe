# frontend/src/lib/export

## Purpose

Client-side helpers around transcript export. As of issue #673, the export **content
itself** is serialized server-side (`GET /api/files/{uuid}/export`, txt/json/csv/srt/vtt) so
the admin `export_locked` policy floor is consulted for every format — the previous
client-side serializer (`transcriptExport.ts`) never asked the server anything, so
`export_locked` was enforced only for subtitle downloads. Issue #821 finished the job: the
transcript modal's **clipboard copy** was the residual #673 did not reach — it built the
whole consolidated transcript from `processedTranscriptSegments` and wrote it straight to
the clipboard, unredacted whenever the reader had "Show original" on, **and** only the
segments paginated in so far, so a long recording silently copied a PREFIX.

**The clipboard is an export destination.** It does not look like one, which is exactly
why it was missed; `clipboardSurfaces.test.ts` now enumerates every surface in the SPA that
writes to it, each with a written reason, so the next one has to answer the question.

## Key files

- `requestTranscriptExport.ts` — the ONE call onto `GET /api/files/{uuid}/export`, shared by
  the download flow and the clipboard copy. ⚠️ Never give it a local fallback: a `catch` that
  serialized in the browser would reinstate the bypass for precisely the cases the server
  refuses (503 = policy unresolvable, 409 = redaction scan unfinished).
- `requestSummaryExport.ts` — the equivalent for AI summaries (issue #885): the ONE call onto
  `GET /api/files/{uuid}/summary/export`, used by `SummaryModal.svelte`'s copy button. Fed
  from the same masked copy the summary read endpoint returns, so there is one masking
  implementation behind both. ⚠️ Same fallback rule as `requestTranscriptExport.ts` — never
  give it a local fallback.
- `contentDisposition.ts` — `parseContentDispositionFilename`: reads the server's RFC 6266
  `filename*=UTF-8''...` (ASCII `filename=` as fallback). Both request helpers return it as
  `filename`, and the download flow saves under it instead of recomputing `${name}.${format}`
  (issue #1283: the server owns the naming rule, and non-ASCII names only survive in `filename*`).
- `clipboardSurfaces.test.ts` — the allowlist of clipboard-writing surfaces. It proves they
  are _enumerated_, not that each is correct; the reason text is the claim a human checks.
- `requestDocumentExport.ts` — the ONE call for Word and PDF (#1278): `POST
/files/{uuid}/export/document` queues a render and returns a signed job id, then
  `exportJobStream.ts` delivers the presigned URL. Labels travel already translated (the backend is
  translation-free); the two page-furniture ones are TEMPLATES built with `documentTemplateLabels`
  so `{page}`/`{pages}`/`{date}` reach the server literally. ⚠️ Same fallback rule: never build a
  document in the browser when the job fails.
- `exportJobStream.ts` — the ONE `EventSource` consumer of `GET /files/bulk-export-stream?job=`,
  shared by the gallery's bulk subtitle ZIP and the document export (two consumers of one protocol
  drift). The factory takes the JOB ID and the default one holds the literal `new EventSource(
`/api/files/bulk-export-stream?...`)`: a URL passed in as an argument is invisible to
  `test_route_has_a_caller.py`, which then reports the route as having no frontend caller. Resolves on `ready`, rejects with `ExportJobError` carrying the worker's `reason`; a
  dropped connection with no `data` is retried by the browser, not a failure.
- `exportErrors.ts` — `exportErrorKey(error)`: HTTP 409/503 and a job `reason` mapped to a
  translation KEY. Every export or copy failure on the file page toasts it (a `console.error`-only
  catch used to leave a button that silently did nothing; `components/fileDetail/TranscriptExportDialogs.failureToasts.test.ts`
  pins the call sites).
- `anchorDownload.ts` — `triggerAnchorDownload`: save a presigned URL through a transient anchor.
- `documentExportPrefs.ts` — localStorage for line numbering, page size and the two toggles; a
  stored value outside the allowed set is dropped so it can never reach the wire.
- `txtExportPrefs.ts` — `loadTxtPrefs` / `saveTxtPrefs`: localStorage persistence for the TXT
  timestamps/speakers toggles (defaults both-on; partial blobs merge over defaults). Pure
  preference storage, not transcript content — nothing here handles redaction policy.

## How it connects

- `src/routes/files/[id]/+page.svelte` reads `txtExportPrefs` to prefill the TXT options
  modal, then calls `GET /files/{uuid}/export` (via `$lib/axios`, `responseType: 'blob'`) with
  the resolved i18n label strings as query params and triggers the browser download from the
  response blob. See `backend/app/services/transcripts/transcript_export_service.py` and
  `backend/app/api/endpoints/files/transcript_export.py` for the serialization + redaction gate.

## Gotchas

- Markdown is a sync format (`md` in `VALID_FORMATS`, served by `GET .../export`); Word and PDF
  are async jobs. The menu hides the last two when the `exports.documents` capability is off.
- Do not reintroduce a client-side transcript serializer. If a new export format is needed,
  add it to `transcript_export_service.VALID_FORMATS` and the backend builder functions — a
  client-side one would silently opt that format out of `export_locked` again.
- **A "copy" button is an export.** So is anything that hands transcript text to another
  application. Route it through `requestTranscriptExport` (transcripts) or
  `requestSummaryExport` (AI summaries) and add the surface to `clipboardSurfaces.test.ts`'s
  allowlist with a reason.
- The copied text is now the server's **TXT** rendering (`[hh:mm:ss --> hh:mm:ss]` on its own
  line, then `Speaker:`, then the text), not the modal's old
  `Speaker [m:ss-m:ss]: text`. That is deliberate: one renderer for the download and the
  copy, so they cannot disagree about what the transcript says.
