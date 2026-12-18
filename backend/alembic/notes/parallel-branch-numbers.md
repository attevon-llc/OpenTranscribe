# Parallel branches: reserved revision numbers

Moved from `backend/alembic/CLAUDE.md`. A historical coordination table (derived 2026-10-27); use the derived head, not this table.

| Work | Branch | Holds | **Take** |
|---|---|---|---|
| v0.7.0 data-safety cluster (#1091, the data-safety design notes) | `v070/dsafety-*` | v463 trash, v464 erasure grace index, v465 hidden media, v468 organization owner (v466 left unused); v462 is the identity-history branch's | the number your branch holds; chain after the derived head, it is re-chained at merge |
| v0.7.0 legal holds (the legal hold design notes) | `v070/legal-hold-operator` | v467 content hold authority | v467; chain after the derived head, it is re-chained at merge |
| v0.10.0 bring your own model and format (the v0.10.0 design notes) | `v0100/*` | v490 task assignment, v491 connection health + `provider_options`, v492 `usage_event.llm_config_id`; v493 template fields (re-chained after v492 at merge); v494 `media_file.source_kind`; v495 `user_llm_settings.is_enabled` (connection Disable/Enable) | the number your branch holds; chain after the derived head, it is re-chained at merge |
| #1132 privacy | `fu/p1132-*` (`fu/priv-l1`) | v498 voiceprint consent record, v499 data subject request + export | v498, v499; chained after v497 |
| Document ingestion | `feat/doc-ingestion` | v394–v399 (v394–v396 renumbered from v393–v395, see note 3) | not applicable to master: this branch already uses `v397`–`v399`, and `master` ALSO has a `v397` (`v397_add_platform_super_admin_link_authorized`) — a number collision to resolve when the branch merges |

The RAG / chat branch (`feat/rag-corpus-scale-403`, v390–v392) and the test-hardening branch
(`chore/test-suite-perf-and-quality-overhaul`, v389) have both **merged**; those branches no longer
exist. `master` has since moved well past them — use the derived head, not a branch table.

`master` itself published `v393_add_overlap_timing_columns` — the document-ingestion branch's
original `v393` collided with it exactly the way the paragraph above warns, and was renumbered.

The chain will be re-linearised at the final merge to `master`, so these blocks are a
coordination convenience rather than a guarantee — but observe them, because the cost of not
doing so lands on whoever merges last. **Derive the current head from the `down_revision` graph
(`scripts/release-tests/lib/alembic-head.py`), never from a number written in prose** — including
the one in the next section, which rots.
