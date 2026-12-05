# v0.8.0 plan: search and embeddings (#1232, #978, #1076)

Planning pass of 2026-12-04, read-only. Nothing here is built. A fresh agent with no conversation
memory can execute it: every lane names its files, the tests to watch fail first, its gates and its
hand-off. The current state of the code is cited by path. Where something is my inference or an
estimate, it is labelled **[estimate]** or **[verify]**.

Sources read: the three issues and their comments (`gh issue view <n> --comments`);
`docs/design/v080_issue_triage.md`; `docs/design/v080_research_native_stt_stack.md` (sections 8, 10,
11 and 13); `docs/design/v080_backend_hot_path_audit.md` (row 13); root, `backend/`, `services/`,
`services/search/` and `services/chat/` `CLAUDE.md`; `services/search/notes/{reindex-and-model-switch,
embedding-models}.md`; `docs-site/docs/developer-guide/rag-{design-and-validation,evaluation}.md`; the
NAS corpus README and manifests at `/mnt/nas/opentranscribe-benchmarks`.

External documentation consulted (cite these in lane briefs and PRs):

| Topic | Source |
|---|---|
| k-NN filtering. A `bool` filter outside the vector clause is a post-filter. Efficient filtering puts `filter` inside the clause and is supported by Lucene HNSW since 2.4 | https://docs.opensearch.org/latest/vector-search/filter-search-knn/index/ |
| `text_embedding` processor parameters (`batch_size`, `skip_existing`, `field_map`) | https://docs.opensearch.org/latest/ingest-pipelines/processors/text-embedding/ |
| Atomic alias moves. `remove_index` plus `add` in one `_aliases` call replaces a concrete index with an alias of the same name | https://docs.opensearch.org/latest/api-reference/alias/aliases-api/ ; https://docs.opensearch.org/latest/im-plugin/index-alias/ ; Elastic's identical API notes that `remove_index` runs before the other actions: https://www.elastic.co/docs/api/doc/elasticsearch/operation/operation-indices-update-aliases |
| ML Commons remote connectors to private endpoints (`connector.private_ip_enabled`, `trusted_connector_endpoints_regex`; read at deploy time; AWS needs a support ticket) | https://opensearch.org/blog/connect-opensearch-to-private-ml-endpoints/ |
| HF text-embeddings-inference (TEI): Apache-2.0, Rust (candle), token-based dynamic batching, `/embed`, OpenAI-compatible `/v1/embeddings`, `/info`, `/metrics`, CPU images and CUDA images per compute capability (`86` = Ampere / RTX 3080 Ti), flags `--max-batch-tokens`, `--max-client-batch-size`, `--max-concurrent-requests`, `--auto-truncate`, `--dtype`, `--revision`, `--pooling`, `--api-key` | https://github.com/huggingface/text-embeddings-inference ; https://huggingface.co/docs/text-embeddings-inference/cli_arguments |
| fastembed-rs (Apache-2.0, `ort`/ONNX Runtime, ships both of our MiniLM models) | https://github.com/Anush008/fastembed-rs |

Lane briefs must also tell each lane to read the docs for the pinned versions of what it touches:
OpenSearch **3.10.1** (`docker-compose.yml:138`), `opensearch-py==3.2.0`,
`sentence-transformers==5.7.0`, `tokenizers==0.22.2`, `onnxruntime(-gpu)==1.32.0`, `requests==2.34.2`
(with urllib3 `Retry`), `prometheus-client==0.26.0`. Each PR cites the pages read.

---

## 0. Summary and recommendation

- **#1232 and #978 overlap. The triage is right, with one correction.** #1232 *is* #978 Phase 1, and
  its acceptance criteria are sharper: vector parity of at least 0.9999 cosine, throughput that scales
  with embedding replicas, default installs unchanged, and a search-ready latency metric. #978 adds
  two things: a Phase 2 (multi-model serving with per-org model choice) and the requirement that a
  model change move between versioned indices through an alias. **Recommendation:** make #1232 the
  Phase 1 vehicle. Retitle #978 to cover Phase 2 only, mark it blocked by #1232, and move it to
  v0.10 or later. Do not close #1232 as a duplicate, because its acceptance text is the better spec.
  (Owner decision D1.)
- **Proposed v0.8.0 scope for this group:** the embedding-provider seam (#1232), zero-downtime
  versioned chunk indices (the #978 migration requirement, which every later search change needs),
  and the measuring slice of #1076 (a search-surface quality and latency gate, plus a recall fix
  for filtered kNN). The rest of #1076, and #978 Phase 2, move out of v0.8.0 as sliced follow-ups
  (section 3.3).
- **Where embeddings are computed:** in a **sibling** service, not inside the media `ot-engine`.
  The sibling is TEI, which is itself a Rust server with cross-request dynamic batching. It is reached
  through an OpenAI-compatible `/v1/embeddings` contract, so `ot-engine` can implement the same contract
  later without any app change. Section 4 gives the reasons: driver-only images, no added cuBLAS or
  cuDNN, and failure isolation for the interactive query path.
- **Retrieval quality:** measured before and after with `./opentr.sh bench rag` on fresh stacks.
  QMSum is MIT and MIRACL, CIRAL and Mr. TyDi are Apache-2.0, all Tier A and publishable. Tier B
  corpora (for example xlsum or MeetingBank) are used internally only and never appear in a
  published number.

---

## 1. Facts the plan rests on (current code)

1. **The embedding runs inside OpenSearch.** Writes go through the `text_embedding` ingest pipeline
   (`services/search/pipelines.py:106`, `field_map {"embedding_text": "embedding"}`,
   `batch_size = SEARCH_NEURAL_BATCH_SIZE = 5`). The pipeline is attached per bulk action
   (`indexing/bulk.py:143,198,329`). The indexing worker runs `celery-embedding-worker -Q embedding
   --concurrency=1` (`docker-compose.yml:896`), so the OpenSearch JVM's CPU is the only place
   inference happens.
2. **Queries are embedded inside OpenSearch too.** There are four inline `neural` clauses, each built
   separately: `chunk_retrieval.py:308` (`_build_body`, used twice), `collapse_bodies.py:147`, and
   `summary_plane_search.py:134`. Chat's semantic cache calls `/_plugins/_ml/models/{id}/_predict`
   (`chat/retrieval_cache.py:230`). The ML verify path is `ml_model_deployment.py:212`.
   `services/search/CLAUDE.md`: "`_generate_query_embedding` returns `None` for the vector by design".
3. **Filter placement.** Every semantic leg is `{"bool": {"must": [neural], "filter": filters}}`.
   According to the OpenSearch docs (table above), that is a **post-filter**: the top-k are found across all
   tenants first, then the ACL, tenant and availability filters are applied. For a user who owns a
   small share of a large shared index, the semantic leg can return well under k results, or none.
   **[verify]** This plan proves it with a red-first test (Lane E) and does not assume it.
4. **The embedding window is 128 wordpieces**, measured in `services/ingest_artifacts/sizing.py`
   (reproduce with `scripts/measure_embedding_window.py`). Chunks are about 200 words
   (`SEARCH_CHUNK_TARGET_WORDS`), which is about 274 wordpieces at the measured 1.37 pieces per word,
   and `embedding_text` adds a header. **More than half of each chunk is not in its own vector
   today.** OpenSearch's catalog TorchScript export fixes this limit. The upstream
   sentence-transformers config for all-MiniLM-L6-v2 uses 256. Section 2.4 explains why this matters
   for parity and for quality.
5. **Measured throughput.** The multilingual model embeds about **3.24 docs/s** on the OpenSearch CPU
   node, about 6.5 times slower than the default (`notes/embedding-models.md`). A full reindex of 432
   files takes 182 s (`services/search/CLAUDE.md`, prune section).
6. **The index is addressed by its concrete name.** `transcript_chunks` (`settings.OPENSEARCH_CHUNKS_INDEX`)
   appears at **63 call sites**, mixing reads and writes. The read alias `transcript_search`
   (`index_schema.CHUNKS_ALIAS_NAME`) has only 24 references. A model switch whose dimension changes
   **deletes the index** (`index_admin.recreate_index_for_dimension`, line 66) and then re-embeds
   everything, so search is empty or partial for the whole rebuild. A switch with the same dimension
   re-embeds in place, so the index holds mixed vectors during the rebuild (#437 survey).
   A `get_mapping` response is keyed by the concrete index. The trap is documented, and the helper
   `opensearch_service/client.py::_resolve_concrete_index` exists. `index_admin.py:86,158,209` and
   `repair.py:171,214,679` read `mapping.get(index_name)`.
7. **The speaker plane already queries with app-side vectors and plain `knn`**
   (`opensearch_service/matching.py:136,216`). Lane B follows that precedent for the query shape.
8. **Dead code candidate:** `opensearch_service/client.py::_get_sentence_transformer`
   (all-MiniLM-L6-v2 loaded via sentence-transformers) is only re-exported from `__init__.py:40,122`.
   No caller was found. Lane B confirms with the `dead-code-audit` skill and deletes it.
9. **Eval harness.** `scripts/benchmark_rag.py` / `scripts/rag_bench/` drive chat's `retrieve_chunks`,
   not `/api/search`. `metrics.json` records the embedding model in its `index` block. The only
   committed baselines are `miracl-es-*` and `probe-523-*`. **There is no committed QMSum control**,
   so wave W0 must produce one.

---

## 2. #1232 (absorbing #978 Phase 1): pluggable embedding provider

### 2.1 Goal

Compute search embeddings outside OpenSearch: at index time in the indexing worker, and at query
time in the API. Index precomputed vectors into plain `knn_vector` fields, and query with a `knn`
clause. Indexing throughput then scales with embedding replicas, the setup works the same on
self-hosted and managed OpenSearch (no ML Commons, no cluster-settings mutation), and default
installs keep working unchanged.

### 2.2 Options considered

| Option | Pros | Cons | Verdict |
|---|---|---|---|
| **O1. ML Commons remote connector → TEI.** Keep the ingest pipeline and `neural` queries, and register a remote model that points at TEI | Zero query-code change | Still needs ML Commons and cluster-settings mutation (`private_ip_enabled`, endpoint regex, redeploy to apply). On AWS it needs VPC egress plus a support ticket. Every document still passes through the OpenSearch JVM. Does not meet #978's "no ml-commons" criterion | Rejected as the main path |
| **O2. App-side provider (recommended)** | Meets both issues. Standard pattern: the speaker plane already does it. The provider is swappable | The API takes an HTTP hop per query, and query embedding moves onto the API's critical path | **Chosen** |
| O3. Triton serving ONNX MiniLM | Multi-model in one server (useful for #978 Phase 2) | Heavier image. Model-repo and tokenizer plumbing (Triton has no tokenizer, so a BLS/Python backend or client-side tokenization is needed). Nothing it gives Phase 1 that TEI does not | Revisit for Phase 2 only |
| O4. Inside `ot-engine` | Shares the CUDA context | See section 4: pulls CUDA toolkit libraries or ORT back into a driver-only image, and couples search availability to the media engine | Not now. The contract keeps it possible |

### 2.3 Design

**Provider seam.** This is a new package, `backend/app/services/embeddings/`, following the existing
provider-package convention of `base.py` + `types.py` + `factory.py` + one file per adapter (`services/CLAUDE.md`, "Providers"):

```python
# types.py
@dataclass(frozen=True)
class EmbeddingSpec:            # identity of a vector space; stored in index _meta (Lane A)
    model: str                  # HF repo id, e.g. "sentence-transformers/all-MiniLM-L6-v2"
    revision: str | None        # HF commit sha when known
    dimension: int
    window_tokens: int          # 128 for parity with today's index
    space_type: str             # "cosinesimil" (only value accepted; see notes/embedding-models.md)
    provider: str               # "opensearch" | "local" | "remote"

# base.py
class EmbeddingProvider(Protocol):
    spec: EmbeddingSpec
    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...   # bounded batch
    def embed_query(self, text: str) -> list[float]: ...
    def health(self) -> ProviderHealth: ...
```

- **`opensearch` adapter (default, unchanged behaviour).** Index time returns a sentinel meaning "attach
  the ingest pipeline". Query time returns a `neural` clause. It wraps the existing
  `pipelines.py` and `ml_model_service` code and moves none of it.
- **`local` adapter.** This is in-process CPU, using `SentenceTransformer(model, backend="onnx")` from
  the already-pinned `sentence-transformers` 5.7 and `onnxruntime` 1.32. It adds no new dependency,
  but it still imports torch (see triage owner question 8). If the owner later wants it torch-free,
  the documented alternative is Qdrant's `fastembed` (ONNX Runtime plus tokenizers), which is one
  new pin. Do not hand-roll ONNX mean-pooling.
- **`remote` adapter.** HTTP to an OpenAI-compatible `/v1/embeddings` endpoint, with TEI as the
  reference server. It reads `GET /info` at startup to learn the served model, revision,
  `max_input_length` and dtype **[verify field names against the pinned TEI version]**. It uses
  `requests.Session` with `urllib3.util.Retry(total=3, backoff_factor=0.5,
  status_forcelist=(429, 502, 503, 504), respect_retry_after_header=True)`, which is a documented
  library feature, not a hand-written retry loop. Timeouts: connect 2 s; read 30 s for index batches
  and 1.5 s for queries. Batches hold at most 32 inputs (`--max-client-batch-size`) and stay within
  `--max-batch-tokens`.
- **Configuration is environment-only**, because it is deployment topology (see
  `services/search/CLAUDE.md` and #566):
  - `SEARCH_EMBEDDING_PROVIDER = opensearch | local | remote` (default `opensearch`).
  - `SEARCH_EMBEDDING_REMOTE_URLS` is a comma-separated list. The registry maps model to URL
    from each URL's `/info`, so no second copy of "which model is where" exists. It needs
    more than one URL only during a model switch (section 2.5).
  - `SEARCH_EMBEDDING_REMOTE_API_KEY` is optional; TEI supports `--api-key`.
  - Do **not** reuse `OPENSEARCH_EMBEDDING_MODE`. That variable means "who registers the ML
    Commons model" (`local|managed`), and its validator rejects `app` on purpose (#893). The new
    variable is orthogonal to it. The model *choice* stays DB-backed (`search.embedding_model`).
- **Egress guard (fail closed).** Embedding runs on **unredacted** transcript text. A remote URL
  that is not loopback, RFC1918, link-local or a compose hostname is refused at startup unless the
  owner allows it (D6). Reuse the address classification behind `redaction/llm_guard.is_local_provider`
  (`llm_guard.py:214,285`) rather than writing a second classifier. This is the same reasoning as
  the chat egress rule in the root `CLAUDE.md`.

**Index time (`indexing/bulk.py`, `indexing_service.py`, `digest_plane.py`, `summary_plane.py`).**
When the provider is not `opensearch`:
- call `embed_documents` over `embedding_text` in batches;
- put `embedding` into each document and send **no** `pipeline`;
- write `embedding_model` from `provider.spec.model`. Keep `"neural"` as the unknown bucket per #437.

All three planes (chunk, digest and summary) go through the same helper, `_attach_vectors(docs)`.
Do not fork the bulk paths.
- Back-pressure: one provider call per bulk batch, at most `SEARCH_EMBEDDING_INFLIGHT` (default 2)
  in-flight calls per worker process, and a 429 from TEI retried by `Retry`. A provider outage fails
  the index task with the existing `SearchIndexError` path, and the existing retry and sweep
  machinery (`index_retry.py`, `search_index_sweep_task.py`) re-drives it. Never index without a
  vector while reporting success (#495).
- Queue: indexing stays on the `embedding` queue. Throughput scales by raising that worker's
  concurrency and TEI replicas. W0 and the wave measure this; it is not assumed.

**Query time.** A new module, `services/search/semantic_clause.py`, becomes the **one** builder that
replaces the four inline `neural` dicts:

```python
def semantic_clause(query: str, k: int, filters: list[dict]) -> dict | None
# opensearch provider -> {"neural": {"embedding": {"query_text", "model_id", "k"}}}
# app providers       -> {"knn": {"embedding": {"vector": provider.embed_query(q), "k": k}}}
```

- In this lane, keep the **same filter placement as today** (a bool filter outside the clause), so
  that the parity measurement compares like with like. Moving the filter inside the clause is
  Lane E's separately measured change.
- Query vectors go in a bounded `functools.lru_cache(maxsize=2048)` keyed by `(spec.model, revision,
  text)`, so that chat fan-out legs and pagination embed once per request family.
- When the provider fails or times out, fall back to BM25 only and flag the response, matching the
  current behaviour when neural is unavailable (`hybrid_search_service._neural_search_available`
  TTL cache). Count the fallback in a metric. Never raise a 500 for it.
- Chat: `retrieval_cache._embed_query` calls `provider.embed_query`. `ml_model_deployment`'s verify
  stays the opensearch adapter's own health check.
- Handlers are sync `def` (`api/endpoints/search.py:47`) and run in the threadpool, so a blocking
  HTTP call with a timeout is correct there. Do not add `asyncio.gather`.

**Bootstrap.** With an app provider, `app/startup/warmups.py::_initialize_neural_search` and the
`neural_bootstrap` beat task skip all ML Commons work: no cluster settings, no download, no
register. Instead they run the **startup parity and health check**:
- `GET /info` must name the model in `search.embedding_model`, and `dimension` must equal the live
  index's dimension.
- **Parity probe:** embed a fixed committed probe set (`backend/app/services/embeddings/parity_probe.json`,
  64 real-shaped texts across lengths 5 to 400 words, written in-house with no third-party text) via the
  provider, and compare with vectors read back from the live index. The comparison uses
  `mget` on the probe docs, or a one-off `_predict` when ML Commons is still deployed. When the
  minimum cosine is below 0.9999, refuse: stay in the current mode, log ERROR, set
  `search_embedding_parity_ok=0`.
- The probe needs a reference. On a fresh install with no ML Commons there is nothing to compare
  against, so parity is "not applicable" and the index is simply built by the provider. The check
  matters on the **switch from `opensearch` to an app provider on an existing index**, which is
  exactly #1232's "no re-embedding" promise.

### 2.4 Parity is not automatic: the window and dtype traps

- **Window.** OpenSearch's catalog model truncates at **128** tokens (fact 4). TEI truncates at the
  model's own maximum, and sentence-transformers at `max_seq_length` (256 for all-MiniLM-L6-v2).
  Every chunk longer than about 92 real words (measured) would then embed differently, and the
  0.9999 check would fail for most of the corpus.
  - **Fix:** the provider truncates on the client side to `spec.window_tokens` using `tokenizers`
    (already pinned, `Tokenizer.from_pretrained(model, revision)` with
    `enable_truncation(max_length=window_tokens)`), then decodes the truncated text and sends that.
    For the local adapter, set `model.max_seq_length = window_tokens`.
  - **[verify in W0]** Decode-then-re-encode must be idempotent for the probe set. If it is not, use
    TEI's `/embed` with token-id input (if the pinned TEI supports it), or pre-build a local model
    directory whose config sets the window.
- **dtype.** Parity mode runs TEI with `--dtype float32`. fp16 may fall below 0.9999 [estimate]; W0
  measures it. MiniLM is about 23M parameters, so fp32 costs little.
- **Normalisation** does not affect cosine, but must match for any future dot-product use.
  `space_type` stays `cosinesimil`. Dot-product models stay refused (`notes/embedding-models.md`).
- **Widening the window to 256 or 512 is a quality change, not parity.** It changes every vector,
  so it needs a full rebuild (Lane A) and a bench arm (slice S8 in section 3).

### 2.5 Model switch under an app provider

A switch from M1 to M2 needs M2 servable **while M1 still answers queries**.
- With `remote`, the operator starts a second TEI with M2 (compose profile, section 2.7) and adds
  its URL. Lane A's rebuild embeds with M2, swaps, and the M1 TEI can then be retired.
- With `opensearch`, M2 is deployed in ML Commons beside M1. Each versioned index carries its own
  `index.default_pipeline` pointing at its model's pipeline (Lane A).
- The existing 409 "undeployed model is refused" guard (`model_switch.py`) generalises to "the
  provider registry cannot embed with M2". Keep the existing test
  `test_embedding_model_admin_reachable.py` green.

### 2.6 Exact files (Lane B unless noted)

New:
- `backend/app/services/embeddings/{__init__,types,base,factory,opensearch_adapter,local_adapter,remote_adapter,truncation,parity,egress}.py`
- `backend/app/services/embeddings/parity_probe.json`
- `backend/app/services/embeddings/CLAUDE.md`. This is the one place for the "window and dtype
  parity" rules. Keep it short and point the search `CLAUDE.md` at it.
- `backend/app/services/search/semantic_clause.py`

Changed:
- `backend/app/core/settings_search.py`: new variables with a validator, like the `OPENSEARCH_EMBEDDING_MODE` one.
- `backend/app/services/search/{indexing_service,indexing/bulk,indexing/digest_plane,indexing/summary_plane,chunk_retrieval,collapse_bodies,summary_plane_search,hybrid_search_service,embedding_provenance,neural_bootstrap,model_switch}.py`
  (`model_switch.py` is only the provider-registry guard here; its rebuild flow is Lane A's).
- `backend/app/services/chat/retrieval_cache.py` (`_embed_query`)
- `backend/app/startup/warmups.py`
- `backend/app/services/opensearch_service/{client,__init__}.py`: delete the dead `_get_sentence_transformer`.
- `backend/app/core/metrics.py`: owned by Lane D, which adds the metrics Lane B calls through a
  thin interface agreed in this plan (section 2.8).
- Docs: `services/search/CLAUDE.md` (the line "Embeddings are generated server-side … no
  client-side encoder"), `docs-site/docs/developer-guide/rag-design-and-validation.md` (the
  stack table and package rule 2, both of which say embeddings run "inside OpenSearch"),
  `docs-site/docs/configuration/neural-search-setup.md`, and `.env.example` (new variables, advanced tier).

### 2.7 Compose and ops (Lane C)

- `docker-compose.embeddings.yml` defines a `text-embeddings` service:
  - image `ghcr.io/huggingface/text-embeddings-inference:cpu-<pinned>` by default; GPU variant
    `:86-<pinned>` (Ampere, RTX 3080 Ti) behind profile `embeddings-gpu`;
  - `CUDA_VISIBLE_DEVICES` from `EMBEDDINGS_GPU_DEVICE_ID` (default 1, **never 0**);
  - `--model-id` from `SEARCH_EMBEDDING_MODEL_ID` pinned with `--revision`, `--dtype float32`,
    `--max-client-batch-size 32`, `--max-batch-tokens 16384`, `--max-concurrent-requests 64`;
  - HF cache mounted from `${MODEL_CACHE_DIR}/huggingface`, read-only in offline mode;
  - a healthcheck on `/health`;
  - non-root; Trivy before publish (per the global Docker rules).
  - A second service, `text-embeddings-next`, under profile `embeddings-switch`, for a model switch.
- `./opentr.sh start … --with-embeddings[=gpu]` adds the overlay and sets
  `SEARCH_EMBEDDING_PROVIDER=remote`. It must follow the `--with-*` fresh-isolation rule (#347):
  extend `backend/tests/unit/test_opentr_fresh_aux_isolation.py`.
- Offline: `scripts/download-models.sh` pre-fetches the TEI model into the HF cache.
- Lite (CPU image) works with `local` or a CPU TEI. Nothing changes by default.

### 2.8 Observability (Lane D)

Add to `backend/app/core/metrics.py` (there are none today; only `search_indexing_failures_total`
and `search_indexing_retries_total` exist):
- `search_ready_latency_seconds` (histogram): from the transcript-saved timestamp (already in
  `file_pipeline_timing` / `stage_timing`) to the index task's success. Answers #1232's open question.
- `search_embedding_request_seconds{provider,kind=document|query}` (histogram) and
  `search_embedding_errors_total{provider,reason}`.
- `search_semantic_fallback_total{reason}`: BM25-only answers caused by the provider.
- `search_embedding_parity_ok` (gauge 0 or 1) and `search_embedding_parity_min_cosine` (gauge).

Interface agreed for Lane B: `metrics.observe_embedding(provider, kind, seconds)`,
`metrics.count_embedding_error(provider, reason)`, `metrics.count_semantic_fallback(reason)`,
`metrics.set_parity(ok, min_cosine)`. Lane D lands them first as no-op-safe functions. Lane B calls
them.

### 2.9 Tests and gates (each watched failing first)

Unit tests (lane-runnable):
- `tests/unit/test_embedding_parity_check.py`: a fake provider returning vectors perturbed to cosine
  0.9998 makes the check refuse; at 0.99995 it accepts. Watch the refusal case pass before
  `parity.py` exists, and fail once a stub passes everything.
- `tests/unit/test_embedding_truncation.py`: text longer than `window_tokens` produces the same
  provider input as its 128-token prefix. Compare the same assertion with no truncation, which fails.
- `tests/unit/test_app_mode_bulk_actions.py`: in an app mode, bulk actions carry `embedding` and
  **no** `pipeline` on all three planes, and `embedding_model == spec.model`.
- `tests/unit/test_semantic_clause_single_builder.py`: an AST sweep of `app/` fails on any inline
  `{"neural": …}` or `{"knn": {"embedding": …}}` outside `semantic_clause.py`. Pattern:
  `test_chunk_plane_compat_arm.py`.
- `tests/unit/test_embedding_egress_guard.py`: a public URL is refused; RFC1918, loopback and compose
  names are accepted.
- `tests/unit/test_semantic_fallback.py`: a provider timeout produces a BM25-only body plus the
  fallback flag, never an exception.

Contract test, pending the wave run: `tests/integration/test_embedding_provider_contract.py`. It is
parameterised by URL. It runs against TEI in the wave and later against `ot-engine`'s route, if one
exists (section 4). It checks `/info` fields, batch limits, the 429 under overload, a deterministic
vector for a fixed input, and `dimension`.

Integration tests (pending the wave run, stack needed):
- `tests/integration/test_app_mode_index_and_query_opensearch.py`: index with `remote`, query with
  `knn`, and get results that rank the same as the `opensearch` mode on a 50-file fixture.
- The parity check runs against the live ML Commons model on the wave's fresh stack.

Gates: `scripts/lane-check.sh`; `scripts/safe-precommit.sh run --files <touched>`; mypy clean;
`python3 scripts/audit-tests.py backend/tests` with no new offenders.

### 2.10 Acceptance (from the issue, made measurable)

1. **Parity:** the minimum cosine on the probe set and on 2,000 real QMSum chunks is at least
   0.9999 between `opensearch` and `remote` (TEI CPU, fp32). The QMSum bench-rag metrics are equal:
   the paired-bootstrap 95% CI of every per-class delta contains 0.
2. **Throughput:** indexing docs/s with 1, 2 and 4 embedding-worker concurrency against 1 and 2 TEI
   replicas. It must scale roughly linearly up to the TEI or GPU limit, where the `opensearch` mode
   stays flat. Report the W0 number beside it.
3. **Search-ready latency:** p50 and p95 over a 200-file burst, before and after.
4. **Query latency:** hybrid p50 and p95 with `remote` are within +15 ms of `opensearch` mode
   [budget proposed; owner D4].
5. A default install (no flags) is byte-identical: the compose config diff is empty and the
   existing suite is green.

---

## 3. Zero-downtime versioned chunk indices (Lane A), the #978 migration requirement

This is needed by #978 ("versioned indices/aliases per model"), by every #1076 mapping change, by a
model switch and by the S8 window experiment. Today each of these is a destructive rebuild.

### 3.1 Target topology

| Name | Kind | Points at | Used for |
|---|---|---|---|
| `transcript_chunks_v6_0001` (and later sequence numbers) | concrete index | — | storage. `_meta.embedding` = `EmbeddingSpec` (section 2.3), `_meta.schema_version`, `_meta.created_at`. For the `opensearch` provider, `settings.index.default_pipeline` = that model's ingest pipeline |
| `transcript_search` | read alias (exists today) | **live index only** | every read: search, count, aggregations, kNN, chat retrieval |
| `transcript_chunks` | write and rewrite alias (today the concrete name) | live index (`is_write_index: true`), **plus** the building or retained index while a rebuild is running or within its retention window | bulk writes, which land only in the write index; `update_by_query` and `delete_by_query` (ACL, availability, rename, tenant backfill, label resync, erasure), which reach **both** |

Why two aliases:
- Reads must never span two indices, because that gives duplicates, and a kNN query across two
  dimensions fails.
- Rewrites and deletes must reach the index being built. Otherwise an ACL revoke or a GDPR erasure
  that runs mid-build is lost in the new index: a permission leak, or erased content resurrected.
- A bulk `index` action goes only to the write index, so rebuild workers name the building index
  **concretely**.

### 3.2 Mechanics

1. **One-time migration from the concrete index to the alias.** This is the first rebuild:
   - Build `transcript_chunks_v6_0001` from Postgres. Postgres is the source of truth, and the
     existing per-owner fan-out (`model_switch.dispatch_reindex_for_every_owner`) gains a
     `target_index` argument.
   - Then, under `opensearch_index_structure_lock` (`tasks/reindex_index_ops.py:176`), set
     `index.blocks.write=true` on the old concrete index and run the catch-up (step 4).
   - Then make **one** `_aliases` call: `remove_index: transcript_chunks`, `add: transcript_chunks →
     v6_0001 (is_write_index)`, `add: transcript_search → v6_0001`.
   - The single call is load-bearing. Between a separate delete and a separate alias create, a
     writer would auto-create a concrete `transcript_chunks` with a dynamic mapping.
   - This migration deletes the old index, so the first rollback point is the snapshot
     (`opensearch_snapshot.py`) taken just before it. Make taking that snapshot a step of the
     migration task. After this, every rebuild keeps the previous index (step 6).
2. **Start a rebuild.** Create `…_000N+1` with the target `EmbeddingSpec` and settings
   (`refresh_interval=-1` and `number_of_replicas=0` during the build, as `bulk.py:60` already does
   per batch). Then add it to `transcript_chunks` without `is_write_index`. Record the run in a
   Redis run record and a Postgres row (owner D7 decides whether a Postgres table is needed; it
   would need an Alembic revision, see `backend/alembic/CLAUDE.md`).
3. **Dirty tracking.** `index_transcript_chunks` and `index_file_summary` are the two bulk-write
   chokepoints. They add the file UUID to `chunks_rebuild_dirty:{run}` while a run is active.
   Rewrites need no tracking, because the alias fans them out.
4. **Catch-up and verify** run under the structure lock, with a short write freeze on the live index:
   - re-index the dirty files into the new index;
   - run the orphan sweep (`opensearch_integrity_task`, chunk arm) against the **new** index, so a
     file erased while its build task was in flight is removed;
   - verify that the per-file document counts and the `(file_uuid, accessible_user_ids,
     organization_id, availability)` tuples match between live and new for a stratified sample,
     plus every dirty file. Any mismatch aborts the swap.
5. **Swap.** Make one `_aliases` call that moves `transcript_search` and the write flag to the new
   index and keeps the old one in `transcript_chunks` (rewrites only). Then bump a Redis
   generation counter, `chunks_index_generation`, that query-side caches key on: the `EmbeddingSpec`
   and model id used to embed queries.
   - A query that started before the swap and finished after it is detected by reading the
     generation counter again, and is retried once.
   - A dimension mismatch from OpenSearch (400) also triggers a refresh and one retry.
6. **Retention and rollback.**
   - The old index stays reachable for rewrites for `SEARCH_INDEX_ROLLBACK_RETENTION_HOURS`
     (default 168), and dirty tracking continues during that time.
   - **Rollback** is the same swap in reverse, plus a catch-up of files that were dirty since the
     swap, using the old spec. That needs the old model to still be servable.
   - After the retention window, the old index leaves the alias and is deleted. The deletion is
     audited.
7. **Disk guard.** A rebuild needs two copies of the index. Before step 2, read `_cat/allocation` and
   the live index's `store.size`. Refuse (409 with a fixed sentence) when free space would cross the
   high watermark. The threshold is part of owner D7.
8. **Model switch becomes** "rebuild to the new spec, then swap" (`model_switch.apply_embedding_model_switch`).
   `recreate_index_for_dimension` is **deleted** once the rebuild path is proven, so there is never
   a second path (root `CLAUDE.md`: "delete the old one").

### 3.3 Exact files (Lane A)

New:
- `backend/app/services/search/chunk_index_topology.py`: name scheme, `read_alias()`,
  `write_alias()`, `live_index()`, `live_spec()` (cached, keyed on the generation counter).
- `backend/app/services/search/chunk_rebuild.py`: the run record, dirty set, catch-up, verify, swap,
  rollback and retention.
- `backend/app/tasks/chunk_rebuild_task.py`: Celery, `embedding` queue for build batches and
  `utility` for the swap and verify steps.
- `backend/app/api/endpoints/search_rebuild.py`: admin start, status, cancel and rollback. Use
  `get_current_admin_user`, matching the reindex gate (#627).

Changed:
- `index_admin.py`: `ensure_chunks_index_exists` creates a versioned index plus both aliases on a
  fresh install; `recreate_index_for_dimension` is removed at the end of the lane.
- `index_schema.py`: the body takes an `EmbeddingSpec`.
- `model_switch.py`, `reindex_scope.py`, `tasks/reindex_task.py`, `tasks/reindex_index_ops.py`,
  `tasks/search_maintenance_task.py`.
- `indexing_service.py`: an explicit `target_index` keyword; the default is the write alias.
- `opensearch_service/repair.py` (chunks alias teardown), `index_health.py`,
  `opensearch_service/indices.py:264` (`ensure_availability_mapping` must cover every index behind
  the write alias), `erasure_receipt/stores_external.py:82` (residual counts through the write
  alias, so a building or retained index is measured too), and `opensearch_snapshot.py`
  (snapshot the `transcript_chunks_v*` pattern and the aliases).
- **The read and write split: every one of the 63 `OPENSEARCH_CHUNKS_INDEX` sites is classified.**
  Reads (search, count, msearch, aggregations, the kNN probe) move to `CHUNKS_READ_ALIAS`; writes and
  rewrites stay on the write alias; `mget` and the prune gate (`indexing/orphans.py:70`) target the
  write index concretely.
- Every `mapping.get(index_name)` goes through `_resolve_concrete_index`: `index_admin.py:86,158,209`,
  `repair.py:171,214,679`, `client.py:357`.

### 3.4 Tests (each watched failing first)

Unit:
- `test_chunks_index_read_write_discipline.py`: an AST sweep fails on a read call made against the
  write alias, and on a write made against the read alias. It keeps an allowlist with written
  reasons, the shape of `test_chunk_plane_compat_arm.py`.
- `test_rebuild_dirty_tracking.py`: an index call during an active run adds the file to the dirty
  set; the same call with no active run adds nothing.
- `test_swap_aliases_body.py`: the migration body contains `remove_index` and both `add` actions in
  **one** call.

Integration, pending the wave run (fresh stack):
- `test_chunk_index_migration_no_gap_opensearch.py`: a concurrent writer loop and a reader loop run
  through the migration. Assert that no concrete `transcript_chunks` index is auto-created, that no
  read returns 404 or 0 for a seeded file, and that the document count is conserved.
- `test_rebuild_rewrites_reach_building_index_opensearch.py`: an ACL revoke and a file erasure issued
  mid-build are present in the new index after the swap.
- `test_rebuild_no_duplicates_during_build_opensearch.py`: during a build, search returns each chunk
  once.
- `test_rebuild_rollback_opensearch.py`: build, swap, index new files, roll back. The old index then
  holds the new files too, embedded with the old spec, and `survey_embedding_models()` reads
  `uniform`.
- Dimension change 384 to 768 with no empty-search window: poll search every 200 ms throughout and
  assert that it is never empty.

### 3.5 Shared code with the speaker plane (collision list)

Per the owner's decision, v0.8.0 replaces the v3 and v4 speaker indices with **one** community-1
speaker index, migrated by `docs/design/v080_optimization_plan.md`.
- This plan does **not** touch speaker-index code and does **not** reuse
  `opensearch_service/aliases.py` (`swap_speaker_alias`, `_reindex_and_alias`), which that plan
  replaces.
- The chunk rebuild machinery lives in `services/search/` and depends on nothing in the speaker plane.
- Files both plans may edit, which the coordinator must sequence or assign to one lane:
  - `opensearch_service/client.py`: `_resolve_concrete_index`, the kNN health probe, and the dead
    `_get_sentence_transformer`. This plan only deletes the dead function and reads the helper.
  - `opensearch_service/indices.py`: `ensure_availability_mapping` over all indices.
  - `opensearch_service/repair.py`: corruption repair covers both planes.
  - `tasks/opensearch_integrity_task.py`: orphan sweeps over both planes.
  - `core/embedding_models.py`: holds the **text** model table `OPENSEARCH_EMBEDDING_MODELS` *and*
    the speaker modes, `EMBEDDING_MODE_V3`/`V4` and `get_speaker_index*`. **Recommendation:** the
    optimization plan's lane owns any split of this file. This plan only reads
    `OPENSEARCH_EMBEDDING_MODELS`.
  - `erasure_receipt/stores_external.py`, `opensearch_snapshot.py`, `app/startup/warmups.py`,
    `tasks/search_maintenance_task.py`.
- If both plans need a generic "atomic alias swap" helper, the first lane to merge owns
  `opensearch_service/alias_swap.py` (a pure `_aliases` body builder plus a call), and the other
  adopts it. There must be no second implementation.

---

## 4. Interfaces with the Rust pipeline (`ot-engine`)

**Where text embeddings should be computed:** in a sibling service, TEI, beside `ot-engine`. They
should not be computed inside it, at least for v0.8.0. Reasons, from the v0.8.0 research doc
sections 8 and 10.1:
1. **[Cross-plan note 2026-12-04, optimization plan rev 2]** Partly superseded: while the CTranslate2 bridge is the GPU Whisper (until the optimization plan's gate
   GN), the engine ships a `-ct2` image carrying cuBLAS and cuDNN, and the default engine path uses cuBLAS
   (`MatmulPlan`) anyway. The sibling-TEI decision rests on reasons 2–4. A GPU TEI sharing a card with an engine
   must be declared in the engine profile (`gpu.reserved_external_mb`, optimization plan §3.11.4). Original text:
   `ot-engine`'s CUDA path is built on avencera's own kernels (`cudakit`) and is **driver-only**.
   No ORT, no cuDNN and no cuBLAS on the default path. BERT-family inference inside it would need
   `candle-transformers` with cuBLAS, or `ort` with the CUDA execution provider. Either brings back
   the toolkit libraries and about 2 GB of image that the research doc measures as a win to drop.
2. **Failure isolation.** Query embedding sits on the interactive search and chat path. A crash,
   restart or long admission queue in the media engine must not turn search into BM25-only.
3. **Release cadence.** A search model change (a rebuild with a new `EmbeddingSpec`) should not
   require an engine release, and the reverse holds too.
4. **TEI already is the thing being proposed:** a Rust (candle, axum) server with token-based
   cross-request dynamic batching, one shared copy of weights, Prometheus metrics, and CPU and CUDA
   images per compute capability. Building the same inside `ot-engine` would re-implement TEI's
   router.

**Contract**, so that `ot-engine`, or any future server, can take over without app changes:
- `POST /v1/embeddings` (OpenAI-compatible): `{model, input: [str] (≤32), encoding_format: "float"}`
  returns `{data: [{index, embedding}], model, usage}`. The client has already truncated the input
  to `window_tokens`, so the server must not truncate further. Errors: 429 or 503 with
  `Retry-After` under load; 413 or 422 for an oversize request.
- `GET /info` must expose `model_id`, `model_sha` (revision), `model_dtype` and `max_input_length`,
  plus the tokenizer identity (`tokenizer.json` sha256). That is an extension field beyond TEI's
  `/info`; the client takes it from the HF repo when the server lacks it **[verify TEI /info shape]**.
- `GET /health`, and `/metrics` in Prometheus format.
- A server is admitted when it passes `test_embedding_provider_contract.py` **and** the startup
  parity probe at cosine ≥ 0.9999 against the live index.

**VRAM budget, against the research doc's Architecture A on 12 GB (≈9.2 GB used, ≈2.8 GB free, with
redaction about 1.3 GB):**

| Placement | Model | VRAM [estimate, W0 measures] |
|---|---|---|
| TEI **CPU** (recommended default) | MiniLM-L6 (23M parameters) / multilingual MiniLM-L12 (118M) | 0 GB GPU. CPU and RAM about 0.3 to 1 GB |
| TEI GPU, a separate process on GPU 1 | MiniLM-L6 fp32 | CUDA context about 0.3 to 0.5 GB, weights about 0.09 GB, activations at 16k batch tokens about 0.1 to 0.2 GB: **≈0.5 to 0.8 GB** |
| TEI GPU | multilingual MiniLM-L12 fp32 | ≈0.8 to 1.2 GB (250k-token vocabulary embedding about 0.4 GB) |
| Inside `ot-engine` (future) | MiniLM-L6 | about 0.1 to 0.3 GB (no extra context) |

On 12 GB, a GPU TEI fits only if redaction moves off the card or Whisper-fallback eviction is
relied on. So: **CPU TEI for steady-state indexing and queries.** A GPU TEI is used only for bulk
rebuilds, either on GPU 1 when `ot-engine` is idle or on GPU 2 when `nvidia-smi` shows it idle
(owner rule). **Never GPU 0.** If W0 shows CPU TEI keeps up with steady-state indexing at least
10 times faster than the OpenSearch path (3.24 docs/s multilingual), the GPU variant stays optional.

**What can start now, and what must wait:**
- **Now, with no dependency on `ot-engine`:** all of Lanes A to E, W0, the TEI overlay, and the
  contract test.
- **Waits for `ot-engine` Phase 2 and its Phase-0 co-residency numbers:** whether `ot-engine` should
  also serve `/v1/embeddings`. The criteria for revisiting are:
  1. W0 shows the extra CUDA context is the binding VRAM constraint on the target card;
  2. `ot-engine` gains BERT support without losing its driver-only image;
  3. it passes the contract and parity tests.
  If all three hold, it is a deployment switch (`SEARCH_EMBEDDING_REMOTE_URLS`), not an app change.
- **Independent and not to be conflated:** speaker voiceprint embeddings (audio, `/embed_window`)
  belong to `ot-engine` and to the optimization plan's single community-1 speaker index. **The text
  search indices must not depend on the v3 or v4 speaker index or on its alias machinery.** Chunk
  documents carry `speaker`, `speaker_id` and `profile_id` resolved from Postgres, never from the
  speaker index. Section 3.5 lists the shared files.
- **The AWS scale path** (after v0.8.0): TEI replicas behind a load balancer, or a GPU TEI pool, are
  scaled on `search_embedding_request_seconds` and the embedding queue's backlog, matching the
  engine's backlog-per-instance pattern.

---

## 5. #1076 epic: web-search-grade results

### 5.1 Goal and stance

The search page should give the right file first, fast, with no silently dropped matches, for both
exact words and meaning. This is an XL epic. Every slice is **gated by measurement** (#363
precedent: "RRF stays" was measured). Slice it; do not build it in one go.

### 5.2 Slices

**S1, in v0.8.0: a search-surface quality and latency gate (Lane E).**
- **Quality.** Extend `scripts/benchmark_rag.py` / `scripts/rag_bench/` with `--surface search`.
  It scores `HybridSearchService.search`, the collapsed per-file path the UI uses, at file level:
  - qrels: QMSum gold spans become the gold *files*. Write a new `tests/eval/harness/file_qrels.py`.
  - measures: nDCG@10, R@50, MRR through `pytrec_eval_terrier` with the existing tie-break re-sort.
  - Report per mode: keyword, hybrid, semantic.
  - The **Tier column travels into `metrics.json`**. Only Tier A rows enter `metrics.md`'s
    publishable table.
- **Latency.** Add `--latency N` to the same CLI. It reports p50 and p95 per mode, for page 1 and
  page 5, and for a browse (empty query), over the injected corpus. Its pattern is
  `tests/integration/test_keyword_search_latency_opensearch.py`.
- **Gate.** A ratchet like coverage's `fail_under`: commit the W0 numbers as
  `backend/tests/eval/baselines/search-surface-w0/`. A later change fails when nDCG@10 falls with a
  CI that excludes 0, or when p95 regresses by more than 15%. The owner confirms the budget (D4).

**S2, in v0.8.0: comprehensive semantic recall (Lane E).**
- First, a red-first two-tenant test,
  `tests/integration/test_semantic_recall_under_acl_filter_opensearch.py`:
  - tenant A owns 5 relevant files in an index where tenant B owns 5,000 near-duplicates;
  - a semantic-mode query as A must return A's 5 files;
  - expected to fail today because of the post-filter (fact 3).
- Then move `filters` into the clause: `neural.filter` / `knn.filter` (efficient filtering, Lucene
  HNSW) inside `semantic_clause.py`. Hybrid keeps the BM25 leg's bool filter.
- Measure with S1 before and after. Re-check the #606 starved-leg guard in `collapse_bodies.py`,
  whose count pre-check must still apply.
- Also measure the limits the issue comment records: 10 snippets per file, 1,000 reachable files,
  the page-1 total capped at 200, and semantic-only matches beyond the 200-chunk window. Record
  them as numbers. Changing them is S6.

**S3, later: query syntax.**
- Use `simple_query_string` for the text leg's `"phrase"`, `-exclude`, `|`/OR and `prefix*`. It is
  documented and never throws on bad syntax, unlike `query_string`, which exposes Lucene syntax.
- Extend `query_building._parse_query_operators` (today `speaker:` only) to `tag:`, `collection:`,
  `date:`/`date:>…`, `type:audio|video`. They map onto the **existing** `_build_filters` parameters.
  A hidden collection filters to nothing (`collection_visibility.resolve_collection_filter`).
- Include a help popover with the syntax, in 12 locales, with light and dark parity.

**S4, later: assistance.**
- A completion suggester on title, speaker and tags. It is a new `completion` subfield, an
  `ADDITIVE_MAPPING_STEPS` entry populated by the next rebuild (Lane A).
- "Did you mean" from a phrase suggester over the existing shingle subfield.
- Recent searches are personal data. They need a table, an Alembic revision, erasure coverage
  (`erasure_receipt`) and opt-in. Owner decision D9.

**S5, later: facets with counts.**
- Use a separate `size:0` aggregation request. **Never put `aggs` on the collapsed hybrid body**
  (OpenSearch bug, `collapse_bodies.py`).
- The counts are defined over the keyword matches plus the fused window, because kNN has no total.
  The owner confirms that semantic is acceptable (D10).

**S6, later: speed and limits.**
- Use `request_cache=true` on the facet aggregations and on index sorting, which exists already as
  `file_uuid, chunk_index`.
- Revisit the limits measured in S2. Each change must pass S1's gate.

**S7, later: multilingual analyzers and synonyms.**
- Per-language subfields are a mapping change and need a Lane A rebuild.
- Synonyms through a search-time `synonym_graph`. **[verify]** whether 3.10 offers reloadable
  search analyzers.

**S8, later (#978 / #1076 joint): the embedding-window and model experiment.**
- Run bench arms on the QMSum, MIRACL-es and CIRAL Tier A corpora:
  - window 128 (control) vs 256;
  - `all-MiniLM-L6-v2` vs `multi-qa-MiniLM-L6-cos-v1` (offered, "NOT yet benchmarked",
    `core/embedding_models.py`);
  - a multilingual arm.
- Only possible with an app provider, because the OpenSearch catalog fixes the window at 128.
- Each arm is a Lane A rebuild on a fresh stack.

### 5.3 What moves out (owner D2)

S3 to S8 and #978 Phase 2 become child issues in v0.9.0 or v0.10.0. **This plan does not create
them**; the coordinator does that after the owner answers.

---

## 6. Owner decisions (questions, each with a recommendation)

| # | Question | Recommendation |
|---|---|---|
| D1 | Merge #1232 into #978? | Keep #1232 as the Phase 1 vehicle. Retitle #978 to cover Phase 2 only (multi-model, per-org), blocked by #1232, and move it to v0.10 or later |
| D2 | What stays in v0.8.0 from this group? | #1232, Lane A (versioned indices), #1076 S1 and S2. Everything else moves out. If v0.8.0 capacity is consumed by `ot-engine`, move the whole group except W0 and S1 |
| D3 | Engine for the `remote` adapter: TEI, Triton or `ot-engine`? | TEI (Apache-2.0, Rust, dynamic batching, CPU and Ampere images). Triton only if #978 Phase 2 needs many models in one process. `ot-engine` only by the section 4 criteria |
| D4 | Latency and quality budgets | Hybrid p95 at most +15 ms for `remote` against `opensearch`. The S1 gate fails at more than 15% p95 regression or an nDCG@10 drop whose CI excludes 0 |
| D5 | Default provider | Stays `opensearch` for v0.8.0 (#1232 requires it). Revisit `remote` with CPU TEI as the default in v0.9 once measured. It would also let the OpenSearch heap drop below the 4 GB that ML Commons needs (`notes/embedding-models.md`) |
| D6 | Remote embedding to a third-party (non-local) endpoint | Refused by default (fail closed), because the text is unredacted. Allow it only with an explicit operator flag, and record it in the provenance |
| D7 | Rebuild policy: rollback retention, disk headroom, automatic or confirmed swap, Postgres run table | 168 h retention. Refuse below the high watermark. Swap automatically after the verify step passes, while the admin UI shows status and offers rollback. Use a Postgres run table (needs an Alembic revision) so the run survives a Redis flush |
| D8 | Window 128 for parity now, 256 later? | Yes. Parity first (#1232). Window 256 only through S8 measurement |
| D9 | Recent searches (S4): store them? | Only if opted in, with erasure coverage. Otherwise drop the item |
| D10 | Facet counts semantics under hybrid | Count over keyword matches plus the fused window, and label the counts accordingly |
| D11 | GPU for TEI | CPU by default. GPU 1 or an idle GPU 2 only for bulk rebuilds. Never GPU 0 |

---

## 7. Lanes (one worktree each, `<repo>/.claude/worktrees/<name>`, sonnet, effort medium)

**[Cross-plan note 2026-12-04, optimization plan rev 2]** Cross-plan IDs: these lanes are **SE-A..SE-E** and the coordinator-only measurement is **SE-W0** in
other plans (this plan's "Wave 1/2" sweeps are SE sweeps, run inside the optimization plan's wave of the same
period). Sequencing with the optimization plan (its §14.1): **SE-A merges before LE-A**, and LE-A adopts
`opensearch_service/alias_swap.py`; **SE-C merges after L0-A and before L1-F/L4-I** (shared `opentr.sh`, compose
overlays and `download-models.sh`), and its acceptance adds: `EMBEDDINGS_GPU_DEVICE_ID` joins the
`--gpu-device` remap and the L0-A GPU-0 refusal guard. SE-W0's TEI GPU leg runs on GPU 2 only after the
optimization plan's M0 spike rows finish.

Lane rules: commit per concern with hooks on; never `--no-verify`, push or merge. Run only light
checks (`scripts/lane-check.sh`, `scripts/safe-precommit.sh run --files <touched>`, the targeted
unit tests). **No stack, no OpenSearch, no GPU in any lane.** Integration tests are listed as
"pending wave run". Each brief tells the lane to read the docs listed at the top for its pinned
packages and to cite them in its report.

| Lane | Branch | Owns | Depends on | Size |
|---|---|---|---|---|
| **W0** (coordinator, measurement only; no code) | — | baselines (section 8) | idle GPU 2 or 1 for the TEI-GPU leg | M |
| **D** metrics | `lane/search-metrics` | `core/metrics.py` additions, `search_ready_latency_seconds` emit site in `tasks/search_indexing_task.py` | — | S |
| **B** provider seam | `lane/embedding-provider` | sections 2.3 to 2.6, 2.9 | D's interface (stub OK) | L |
| **C** TEI overlay | `lane/embeddings-overlay` | section 2.7, `opentr.sh`, compose, `.env.example`, `download-models.sh`, isolation test | B's env-var names (fixed in this plan) | M |
| **A** versioned indices | `lane/chunk-index-versions` | section 3 | coordinates the section 3.5 files with the optimization plan | L to XL |
| **E** search gate and recall | `lane/search-surface-gate` | #1076 S1 and S2 | `semantic_clause.py` from B for S2's code change. S1 is independent | M |

**Merge order** into the integration branch (`--no-ff`):
1. D
2. B (rebased on D)
3. C
4. E-S1
5. A, which rebases on B because both touch `indexing_service.py` and `model_switch.py`, and is
   the last to touch them
6. E-S2

Lanes A and B touch disjoint parts of `indexing_service.py`: B touches vector attachment, A touches
`target_index`. The coordinator resolves any conflict when merging, not the lanes.

---

## 8. Sequencing and verification

**W0, before any code.** Coordinator, fresh stacks only (`./opentr.sh start dev --fresh se0
--port-offset 100`); never the live data.
1. Inject QMSum (`./scripts/inject-eval-corpus.sh --fresh se0 --corpus qmsum`), then run
   `./opentr.sh bench rag --fresh se0`. Commit the result as `backend/tests/eval/baselines/qmsum-w0-opensearch/`.
   Repeat for MIRACL-es and CIRAL (all Tier A).
2. Measure indexing throughput and search-ready latency, opensearch mode, on a 200-file burst. Use
   `stage_timing` `search_indexing` until Lane D's metric exists.
3. Measure search latency p50 and p95 per mode (until S1 lands, use the
   `test_keyword_search_latency_opensearch.py` method).
4. TEI probes. Run TEI from `.claude/tmp`, CPU fp32, then GPU 1 or an idle GPU 2 in fp32 and fp16:
   - `scripts/measure_embedding_window.py` pointed at TEI;
   - cosine against ML Commons on the probe set and on 2,000 QMSum chunks, with and without
     client-side truncation;
   - docs/s at batch 32;
   - VRAM from `nvidia-smi`.
   These numbers decide the section 2.4 truncation method and section 4's GPU need.

**Wave 1 (after D, B, C and E-S1 merge).** One sweep on the merged tree:
- `scripts/safe-precommit.sh run --all-files` and `--hook-stage pre-push`;
- `./scripts/run-integration-tests.sh`;
- the integration and contract tests marked "pending wave";
- `bench rag` with **opensearch** (control) vs **remote** (TEI CPU) vs **local**, on fresh stacks:
  - must show parity per section 2.10, item 1;
  - throughput, search-ready latency and query latency per section 2.10, items 2 to 4;
  - the S1 search-surface baseline committed.
- Green: tag the wave.

**Wave 2 (after A and E-S2 merge).** Same sweep, plus:
- the Lane A integration suite;
- a live demonstration on a fresh stack: migrate the concrete index to the alias, then switch 384
  to 768 (`all-mpnet-base-v2`) with search never empty, then roll back;
- S2's red test, now green; S1 metrics before and after the filter move;
- `bench rag` again, which must not regress against W0 (paired bootstrap).

**Results publication:** only Tier A rows (QMSum, MIRACL, CIRAL, Mr. TyDi) may appear in docs or
the PR. Tier B corpora used during development stay in internal notes (`.claude/work/`).

**Docs at merge:**
- `services/search/CLAUDE.md`: the server-side-only line, the model-switch section, and the index
  topology;
- `notes/reindex-and-model-switch.md`: the rebuild replaces recreate;
- `rag-design-and-validation.md`: the stack table;
- `docs-site/docs/configuration/neural-search-setup.md`: providers, TEI, offline use.

---

## 9. Standards checklist

| Standard | How it is met and checked |
|---|---|
| SQL only in the repository layer | The only new SQL is the optional rebuild-run table (D7). Queries go in a service module with an index and a query-plan test, per `backend/app/db/CLAUDE.md` |
| Timeouts and bounds everywhere | Provider connect and read timeouts, at most 32 inputs per batch, an in-flight cap, `Retry` with `Retry-After`, a bounded LRU, and the TEI `--max-concurrent-requests` limit. Unit tests assert the configured values |
| Long work to a job queue | Rebuild, catch-up and verify are Celery tasks. The API only starts them and reports status |
| Handlers never block an event loop | The search handlers are sync `def` and run in the threadpool. No `asyncio.gather` is added |
| No hand-rolling | TEI, `tokenizers` truncation, urllib3 `Retry`, the `_aliases` atomic API, sentence-transformers' ONNX backend, OpenSearch efficient filtering, `pytrec_eval`. Custom code is the provider seam and the rebuild orchestration, because no library does it for this index |
| One implementation | `semantic_clause.py` replaces four inline builders. `recreate_index_for_dimension` is deleted. The dead `_get_sentence_transformer` is deleted. Alias-swap code is shared with the speaker plane per section 3.5 |
| Tests that would fail if the code were wrong | Each test in sections 2.9, 3.4 and 5.2 is watched failing first, and the lane report states how |
| Measured, not assumed | W0 baselines, the parity cosine, throughput and latency, VRAM, and the S2 red test. Estimates in this plan are labelled |
| Cosine trap | No new kNN score reads. RRF ranks, not cosine. Any future threshold goes through `utils/cosine_space.py`. `space_type` stays `cosinesimil` |
| i18n and UI | The admin rebuild status, rollback controls and the S3 help popover ship in 12 locales, light and dark, opened in a browser before the lane reports done |
| **[Cross-plan note 2026-12-04, optimization plan rev 2]** UI ownership | The admin rebuild/rollback UI is owned by **SE-A** (it owns section 3's API); `npm run check`, `npm run build`, vitest, `npm run check:i18n` |
| **[Cross-plan note 2026-12-04, optimization plan rev 2]** Database rules for the D7 run table | int PK, public `uuid`, one index per query with a query-plan test, migration up/down test; Alembic head re-derived at merge (optimization plan §14.1 merges migrations one at a time) |
| **[Cross-plan note 2026-12-04, optimization plan rev 2]** Contract from code | `search_rebuild.py` responses regenerate OpenAPI and frontend types in the route commit (`generate-openapi.py --check`, `api-types-current` hook) |
| **[Cross-plan note 2026-12-04, optimization plan rev 2]** Shell and Docker | `opentr.sh` and `download-models.sh` edits (SE-C): shellcheck hook, `test_opentr_fresh_aux_isolation.py`; the TEI image is pinned by digest, runs non-root where the image allows, and is Trivy-scanned in the wave |
