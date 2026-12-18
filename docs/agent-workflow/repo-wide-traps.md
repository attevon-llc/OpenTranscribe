# Repo-wide traps: cosine scores and chat masking

Moved intact from the root `CLAUDE.md`. The one-line warnings stay there.

> **Cosine score conversion (repo-wide trap):** OpenSearch `cosinesimil` returns `(1 + cosine) / 2`, NOT raw cosine. Every kNN score read must do `raw_cosine = 2.0 * hit["_score"] - 1.0`. All 10 read sites (measured) live in the speaker/voiceprint plane under `backend/app/services/` (none in `api/`; transcript search ranks by RRF, never raw cosine) and all route through the helper; `test_cosine_conversion_discipline.py` fails on any inline conversion. **It applies to WRITES too** (issue #674): a threshold sent *into* OpenSearch (`min_score`) needs the inverse, `(1 + raw_cosine) / 2`, and no read-site audit can find a bad one. Both directions are named functions in `backend/app/utils/cosine_space.py` — call them. Full table: `backend/app/services/search/CLAUDE.md`.

> **Chat retrieval trap (issue #52), as amended by the redaction policy of 2026-08-13:** the
> `transcript_chunks` index stores transcript text **UNREDACTED**. Whether it must be masked before
> an LLM sees it depends on **where the model runs**: a **local** model receives it unmasked (the
> text never leaves the machine, so masking costs recall and buys nothing), a **remote provider**
> still gets masked text (sending unredacted PII to a third party is a data-egress event). Key that
> off the **provider**, never a global setting.
>
> ✅ **The provider keying is BUILT and shipped**, not just decided. `chat/context_prep.py`'s `_mask_evidence`
> (called from `_prepare_context`) resolves `redaction.llm_guard.is_local_provider(llm.config)` once per turn (via `chat/masking.py`'s
> `_build_mask_kwargs` / `_build_digest_mask_kwargs`) and threads it as
> `unmask_for_local` to all three masking call sites (`mask_chunks`, and both `mask_digests` calls).
> A **local** model (a `vllm`/`ollama`/`custom` config whose `base_url` resolves to
> loopback/RFC1918/link-local/a docker-compose hostname) receives excerpt text unmasked; a
> **remote/cloud provider** still gets masked text. The classification **fails closed** — any
> ambiguity reads as remote. An admin's `redaction.force_redact_before_llm` lock always wins the
> local exemption. Full detail: `backend/app/services/chat/CLAUDE.md`. **Output redaction**
> (`services/chat/output_redactor.py`, masks what the model *writes*, gated on
> `cfg.enabled and cfg.enabled_categories`) is a separate, independent layer — the **display**
> policy, not the `redact_before_llm` **egress** policy this section describes.
>
> ⚠️ **Two maskers, not interchangeable.** `redactor.mask_chunks()` addresses text by **time
> range**; `redactor.mask_digests()` by **provenance** (`segment_ids`). A digest through the chunk
> path is rebuilt from every segment in its span and comes back as the **whole recording
> verbatim** — more text than the digest held, from a function whose name says it masked it. Both
> fail closed, at different units: a chunk whole, a digest per sentence.
>
> ⚠️ **Ranking is not mapping.** `retrieve_digests` ranks; `mapreduce.scope_digest_hits` maps. Using
> the ranked leg as the map step produced a summary headed "recordings: 8" over a 25-file scope.
> Raising `size` does not fix it — ranking gives no coverage guarantee at any K.
>
> Equally: in chat scope resolution `file_uuids=None` means "all accessible" while `file_uuids=[]`
> means "match nothing" — inverting those leaks the whole library. Details:
> `backend/app/services/chat/CLAUDE.md`.
