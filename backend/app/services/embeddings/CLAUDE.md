# app/services/embeddings — where search vectors are computed (#1232)

`SEARCH_EMBEDDING_PROVIDER` (env-only, deployment topology) picks one of two adapters behind
one protocol (`base.py`): `opensearch` (default, unchanged: ingest pipeline + `neural` query
inside OpenSearch) or `remote` (an OpenAI-compatible `/v1/embeddings` server; HF
text-embeddings-inference is the reference, API 1.10.1). A server on this host or compose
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
`tests/unit/test_local_adapter_absent.py` fails on any torch / sentence-transformers import
under `services/embeddings/` or `services/search/` (D21).

## Gotchas

- Metrics go through `telemetry.py`, which resolves `app.core.metrics` functions at call time
  (they land in a parallel change); collapse it to direct imports once both are merged.
