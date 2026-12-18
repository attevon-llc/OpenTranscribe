# app/services/embeddings — where search vectors are computed (#1232)

`SEARCH_EMBEDDING_PROVIDER` (env-only, deployment topology) picks one of two adapters behind
one protocol (`base.py`): `remote` (default since v0.8.0, FD-7: an OpenAI-compatible
`/v1/embeddings` server, the engine's own unless `SEARCH_EMBEDDING_REMOTE_URLS` names another;
`endpoint.py` resolves URLs and bearer token, and sends the engine's internal secret ONLY to the
engine's URL) or `opensearch` (the legacy ingest pipeline + `neural` query inside OpenSearch, which
nothing registers any more: an upgraded install keeps its already-deployed model as the parity
reference and the fallback until `remote` is accepted). HF text-embeddings-inference stays a
supported operator choice (API 1.10.1). A server on this host or compose
network is `remote` with a loopback/compose URL. There is no in-process provider: PyTorch is
not in the images (owner ruling D21), and `local` is refused at startup. The model CHOICE
stays DB-backed (`search.embedding_model`); `factory.spec_for` turns it into an `EmbeddingSpec`. Callers never branch on the name: they read `provider.server_side`.

- Write path: `services/search/indexing/vectors.py` (all three planes, via `BulkIndexMixin`).
- Query path: `services/search/semantic_clause.py`, the ONE builder of the semantic leg
  (`test_semantic_clause_single_builder.py` fails on an inline `neural`/`knn` dict elsewhere).
  A provider failure answers BM25-only and counts `search_semantic_fallback_total`; never a 500.

## Parity rules (switching `opensearch` -> app provider on an existing index)

The promise is no re-embedding, so the app provider must reproduce the stored vectors to a
minimum cosine of **0.9999** over `parity_probe.json` (64 in-house texts, 5-400 words).

- **Window.** The OpenSearch catalog model embeds **128 tokens, `[CLS]`/`[SEP]` included**
  (measured, `ingest_artifacts/sizing.py`). TEI and sentence-transformers default to the
  model's own maximum (256 for MiniLM), which changes the vector of every chunk over ~92 words.
  `remote` cuts client-side (`truncation.py`: slice the ORIGINAL text at the last kept token's
  offset, which re-encodes to the same pieces; decoding ids would not). Widening the window is a quality change needing a full
  rebuild, never a parity setting.
- **dtype.** Run TEI with `--dtype float32` for parity; fp16 is unmeasured.
- **Who decides.** `parity.run_startup_check` (startup + the bootstrap beat tick, via
  `neural_bootstrap`) embeds the probes with the app provider and with the still-deployed ML
  Commons model (`_predict`), and records the verdict in Redis (`parity_state.py`). Every process
  reads it: `factory.get_embedding_provider()` returns the app provider only once accepted, else
  stays on `opensearch`. No ML Commons model to compare against = `not_applicable` = accepted.
- **Egress.** Embedding sees UNREDACTED text. `egress.py` refuses a `remote` URL that is not
  loopback / RFC1918 / link-local / a compose name (the chat rule's classifier,
  `redaction/llm_guard.is_local_provider`) unless `SEARCH_EMBEDDING_ALLOW_REMOTE_EGRESS=true`.

## Spaces, fingerprints and the served-model registry (#978 phase 2)

A vector space is one model fingerprint; vectors from two spaces are never compared. `space.py`
(`SpaceIdentity`: model, revision, dimension, window, space type, tokenizer sha256, dtype class;
NOT the provider, because the parity gate makes `opensearch` and `remote` one space) gives the
`space_key` (`<slug>-<dim>-w<window>-<sha8>`, names the index family and aliases) and the
`fingerprint` (full sha256, what a server is checked against). Each index's
`_meta.embedding` carries both. An index that does not know its revision or tokenizer hash is
the unpinned side of `SpaceIdentity.matches`; a pinned one is never matched by a server that
cannot say. fp16 is a different space unless M-SM0 shows the 0.9999 parity floor holds.

`registry.py` asks every `SEARCH_EMBEDDING_REMOTE_URLS` entry what it serves (`GET /v1/models`
else TEI `GET /info`) and builds `fingerprint -> [urls]`; URLs with one fingerprint are replicas,
used round-robin. `check_space` + `publish_check` turn a mismatch into
`search_embedding_space_mismatch{space}` and `semantic_enabled(space_key) == False`: that space
answers BM25 only and is never queried with the wrong model. Which tenant uses which space is
DB-backed (`../search/space_queries.py`, `../search/space_registry.py` for the allow-list rules).
`tests/unit/core/test_local_adapter_absent.py` fails on any torch / sentence-transformers import
under `services/embeddings/` or `services/search/` (D21).

### Per-tenant routing (#978 SM-B): `../search/space_routing.py`

`resolve(organization_id)` (`None` = personal) is the ONE way a chunk-plane caller learns where a
tenant lives: a `SpaceHandle` with the tenant's `read_alias` / `write_alias`, its `provider`, its
`stamp` (the `embedding_space` value) and the verdict of its served-model check. One model per
tenant; tenants share a space (and an index family) when they share a model. Rules:

- **A query embeds with `handle.provider` and targets `handle.read_alias`**, built only by
  `semantic_clause.semantic_clause(query, k, space=handle, ...)`, which keeps the per-user ACL
  pre-filter INSIDE the kNN. Query vectors are cached per provider object, so two spaces never
  share one.
- **`handle.semantic_available` is False** for a space in `registry.mismatched_spaces()` or with no
  usable provider (a named space needs `SEARCH_EMBEDDING_PROVIDER=remote`). Readers answer BM25
  only with the BM25-fallback flag; writers refuse (`EmbeddingProviderError`, the task retries).
  A handle never borrows another space's model.
- **The original family** (historical aliases) is the tenant whose space matches the identity its
  live index recorded (`SpaceIdentity.matches`, so the unpinned v476 seed matches a pinned index).
  Its documents stamp `default`; a named family stamps its space key.
- **The tenant of a document is its `organization_id` stamp**: `indexing/bulk.py` routes a write by
  it, the same field every reader's tenant gate keys on. Deletes, counts, prunes and every rewrite
  (ACL, availability, rename, tags, backfill, erasure, surveys) go through `transcript_chunks_all`.
- A flip during a read is retried once (`retried_across_flip`, on `search`, `search_summary_plane`
  and chat retrieval); the chat retrieval cache keys on `space_token` (space key + flip generation).
- `tests/unit/tooling/test_chunks_index_read_write_discipline.py` polices all of it.

## Gotchas

- Metrics go through `telemetry.py`, which resolves `app.core.metrics` functions at call time
  (they land in a parallel change); collapse it to direct imports once both are merged.
