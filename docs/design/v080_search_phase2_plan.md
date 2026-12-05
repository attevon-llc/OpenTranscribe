# v0.8.0 plan, phase 2: web-search-grade search (#1076) and multi-model embeddings (#978 Phase 2)

Planning pass of 2026-12-05, read-only. Nothing here is built. The plan is written so that a fresh
agent with no memory of this conversation can execute it. Every lane names its files, the tests it
must watch fail first, its gates and its hand-off. Inference and estimates are labelled
**[estimate]**. Claims still to check against the pinned version are labelled **[verify]**.

**Why this plan exists.** `docs/design/v080_search_embeddings_plan.md` (the "phase-1 plan") moved
"the rest of #1076, and #978 Phase 2" out of v0.8.0 (its §5.3 and D2). **The owner has overruled
that: the whole v0.8.0 milestone ships.** This plan covers everything in those two issues that the
phase-1 lanes (SE-A to SE-E) do not deliver. Where they overlap, the phase-1 plan stays
authoritative and this plan builds on it.

**Owner ruling D21 (2026-12-05), which applies throughout.** PyTorch leaves the images entirely in
v0.8.0.
- There is no in-process `local` embedding adapter (sentence-transformers or torch). The phase-1
  plan's §2.3 `local` adapter is **dropped**. If SE-B has already landed it, lane SM-A deletes it
  in its first commit.
- Text embeddings are served by HF **text-embeddings-inference (TEI)**, one container per model,
  through the `remote` provider. Later they may be served by **`ot-engine`** behind the same
  OpenAI-compatible contract (§11).
- The ML Commons `opensearch` provider stays as the default single-space mode for installs that
  never enable TEI. Its inference runs inside the OpenSearch JVM, not in our images.
- **Multi-model (per-tenant) selection requires the `remote` provider** (owner question Q4).

Sources read:
- the `gh issue view 1076 -R attevon-llc/OpenTranscribe --comments` body and comment, and the same
  for #978;
- the phase-1 plan;
- `docs/design/v080_optimization_plan.md` §3.1 to §3.3, §3.11.3, §3.11.4 and §14 / §14.1;
- root `CLAUDE.md`, `backend/app/services/search/CLAUDE.md`, `services/search/notes/embedding-models.md`
  and `backend/app/services/chat/CLAUDE.md` (retrieval, the English-only note, scope);
- `docs-site/docs/developer-guide/rag-design-and-validation.md` and `rag-evaluation.md`;
- the merged E-S1 gate (`scripts/rag_bench/{search_surface,search_gate,parser}.py`,
  `backend/tests/eval/harness/file_qrels.py`);
- lane SE-C's branch `feat/1232-tei-embedding-server` (`docker-compose.embeddings{,-gpu}.yml`, TEI
  1.10.1 pinned by digest);
- the NAS manifests at `/mnt/nas/opentranscribe-benchmarks/{MANIFEST.tsv,multilingual/MANIFEST.tsv}`.

## 0. External documentation consulted (cite in lane briefs and PRs)

| Topic | Source | What it decides here |
|---|---|---|
| Hybrid query: `pagination_depth`, fusion mode `fusion.window_size` | https://docs.opensearch.org/latest/query-dsl/compound/hybrid/ ; https://docs.opensearch.org/latest/vector-search/ai-search/hybrid-search/pagination/ | SQ-P: replaces the hand-sized fused window (§9) |
| Hybrid + `collapse`, and `inner_hits` inside `collapse` (documented as supported from 3.2) | https://docs.opensearch.org/latest/vector-search/ai-search/hybrid-search/collapse/ ; https://docs.opensearch.org/latest/vector-search/ai-search/hybrid-search/inner-hits/ | SQ-H: precise highlights on the hybrid path, measured against the synthetic-snippet fallback |
| Efficient k-NN filtering (filter inside the `knn` clause) | https://docs.opensearch.org/latest/vector-search/filter-search-knn/index/ | SQ-Q's exclusion filter and SM-B's per-space queries; SE-E-S2 lands the base |
| Did-you-mean: term and phrase suggesters, the `trigram` shingle analyzer | https://docs.opensearch.org/latest/search-plugins/searching-data/did-you-mean/ | SQ-S |
| Phrase suggester `collate` (prunes suggestions with no matching doc; the query can carry filters) | https://www.elastic.co/docs/reference/elasticsearch/rest-apis/search-suggesters#_collate (same API in OpenSearch) **[verify against the 3.10 suggester page]** | SQ-S's tenant- and ACL-safe did-you-mean (§6.2) |
| Completion suggester: an FST field, navigational, filterable only by `contexts` | https://docs.opensearch.org/latest/search-plugins/searching-data/autocomplete/ | **Rejected** for autocomplete: it cannot apply `accessible_user_ids` (§6.1) |
| `search_as_you_type` field type | https://docs.opensearch.org/latest/field-types/supported-field-types/search-as-you-type/ | SQ-S autocomplete with a normal, filterable query |
| `simple_query_string` (never throws; `"phrase"`, `-`, `\|`, `*`, `flags`) | https://docs.opensearch.org/latest/query-dsl/full-text/simple-query-string/ | SQ-Q's syntax path |
| Language analyzers (built into core, no plugin) | https://docs.opensearch.org/latest/analyzers/language-analyzers/index/ | SQ-L; the 3.10.1 image ships no `analysis-icu` (`docker-compose.yml:138`, stock image) |
| Multilingual field design ("one language per field") | Elastic's multilingual guide, https://www.elastic.co/guide/en/elasticsearch/guide/current/one-lang-fields.html | SQ-M / SQ-L field layout |
| Search-time synonyms with `updateable: true` plus refresh search analyzer | https://docs.opensearch.org/latest/im-plugin/refresh-analyzer/ **[verify: page body not retrievable 2026-12-05; SQ-L confirms on 3.10.1 before relying on it]** | SQ-L |
| `index.final_pipeline` and the ingest `script` processor | https://docs.opensearch.org/latest/install-and-configure/configuring-opensearch/index-settings/ ; https://docs.opensearch.org/latest/ingest-pipelines/processors/script/ | SQ-M: one implementation of derived fields for both writes and `_reindex` |
| `_reindex` with a destination pipeline | https://docs.opensearch.org/latest/api-reference/document-apis/reindex/ | SQ-M: copy-mode rebuild that keeps vectors (§5.4) |
| Filter aggregations and `post_filter` (multi-select facets) | https://docs.opensearch.org/latest/aggregations/bucket/filter/ ; https://docs.opensearch.org/latest/search-plugins/searching-data/filter-results/ | SQ-F |
| Shard request cache (only `size: 0` requests cached by default) | https://docs.opensearch.org/latest/search-plugins/caching/request-cache/ | SQ-F / SQ-P |
| Search Relevance Workbench (query sets, judgments, `HYBRID_OPTIMIZER`) | https://docs.opensearch.org/latest/search-plugins/search-relevance/using-search-relevance-workbench/ ; https://docs.opensearch.org/latest/search-plugins/search-relevance/optimize-hybrid-search/ | **Considered, not the gate** (§8.2) |
| Semantic sentence highlighting (`type: semantic`, an ML Commons-deployed TorchScript model) | https://opensearch.org/blog/introducing-semantic-highlighting-in-opensearch/ ; https://docs.opensearch.org/latest/ml-commons-plugin/pretrained-models/ | **Rejected** as the default: needs ML Commons, the dependency #978 removes (§7.2) |
| TEI: one model per instance; several instances may share a GPU; bound `--tokenization-workers` | https://github.com/huggingface/text-embeddings-inference/discussions/92 ; https://huggingface.co/docs/text-embeddings-inference/cli_arguments | SM-D serving topology |
| Triton model management (`--model-control-mode=explicit`, load/unload) | https://github.com/triton-inference-server/server/blob/main/docs/user_guide/model_management.md | Pattern adopted for SM-D's lazy/pinned states; the server itself is not run (§10.2) |
| Triton rate limiter (per-device resources, priority across models) | https://github.com/triton-inference-server/server/blob/main/docs/user_guide/rate_limiter.md | Pattern for SM-D's VRAM budget check and the engine governor (§11) |
| Infinity (multi-model in one process, OpenAI `model` field) | https://github.com/michaelfeil/infinity | **Rejected**: the v3 server is under a custom "Infinity Restricted MIT" source-available licence, which needs a licence review for an AGPL product; its own comparison notes weak memory management across models |
| OpenAI `GET /v1/models`, `POST /v1/embeddings` | https://platform.openai.com/docs/api-reference/models/list ; https://platform.openai.com/docs/api-reference/embeddings | The multi-model contract that TEI, `ot-engine` or any later server implements (§11) |

Pinned versions that lanes read the docs for: OpenSearch **3.10.1**, `opensearch-py==3.2.0`, TEI
**1.10.1** (SE-C's digest pins), `tokenizers==0.22.2`, `requests==2.34.2` with urllib3 `Retry`,
`prometheus-client==0.26.0`, and `openapi-typescript 7.13.0` on the frontend. Every PR cites the
pages it read.

---

## 1. Summary

- **#1076** is delivered as nine slices (SQ-E to SQ-P, §2 to §9). Each slice is gated by the merged
  E-S1 ratchet (`scripts/benchmark_rag.py --surface search --latency N --gate-against <baseline>`).
  - SQ-E adds the corpora, query classes and latency shapes that the gate does not cover yet:
    typos, known-item queries, operators, facets, suggestions, multilingual, and scale. It also
    adds absolute SLOs.
  - All mapping changes ride **one** schema bump (SQ-M) and **one** Lane-A rebuild. That rebuild
    runs in **copy mode**: `_reindex` through a final pipeline, which keeps the existing vectors.
    So adding the mapping costs no re-embed.
- **#978 Phase 2** is a **per-tenant embedding space**.
  - A tenant is the organization, or the personal scope. Every transcript search is already
    scoped to exactly one tenant (`tenant_scope.org_filter_clauses`).
  - Each **space** is one model with its fingerprint. Each space has its own family of versioned
    indices and its own aliases, reusing Lane A's topology parameterised by space.
  - Moving a tenant to a new model re-embeds **only that tenant**, swaps it atomically through a
    Postgres pointer plus a generation counter, keeps a rollback window, and then deletes the
    tenant's documents from the old space.
  - Models are served by **one TEI container per model** (CPU by default). `ot-engine` can take
    over later behind the same contract.
  - The registry refuses an assignment that the served set or the VRAM/RAM budget cannot carry.
  - Per-**user** choice is mapped onto the user's active tenant and is not a separate axis, for the
    sharing reason in §10.1 (owner question Q1).
- **Tier 3** of the #978 comment (per-language sub-indices with fan-out merge) is **not built**. The
  issue itself says not to build it speculatively. Its evidence gate is recorded in §10.9 (Q3).
- **Order:** phase-1 Wave 2 is tagged (Lane A and E-S2 merged). Then measurement P-W0, then three
  coding waves P-W1, P-W2 and P-W3 (§13).

---

## 2. SQ-E: evaluation and gate extensions (first; every other slice depends on it)

### 2.1 Goal
The merged gate scores QMSum topic queries at file level for `keyword` and `hybrid`, with p95 for
page 1, page 5 and browse. Most #1076 slices change behaviour that QMSum topic queries never
exercise. SQ-E adds the inputs and measures those slices need, without weakening the existing
gate.

### 2.2 Design
1. **More Tier A corpora on the search surface.**
   - Extend `file_qrels.py` so MIRACL, Mr. TyDi and CIRAL qrels map from the gold passage to the
     injected file.
   - The corpus injector has a `miracl.py` adapter. **[verify]** whether CIRAL and Mr. TyDi need
     adapters (the phase-1 W0 assumed they work). If they do, add `adapters/{ciral,mrtydi}.py` in
     the shape of `miracl.py`.
   - All three are Apache-2.0 (Tier A per the NAS `multilingual/MANIFEST.tsv`). Their Wikipedia
     text is CC BY-SA, which stays publishable as Tier A under `rag-evaluation.md`'s rule.
2. **Query classes** (a `query_class` column already travels in rows):
   - `typo`: every QMSum query with seeded, deterministic perturbations. One edit per content
     word longer than 4 characters: an adjacent transposition, a substitution or a deletion. The
     seed is recorded. Gold is the clean query's gold. Derived from MIT data, so Tier A.
     **Measured property:** nDCG@10(typo) / nDCG@10(clean). It must not fall.
   - `known_item`: the synthetic tier (`tests/eval/synthetic/`). The query is a title fragment or
     a speaker plus a phrase. Gold is one file, known by construction. This scores title boosts,
     autocomplete-to-result, and the field operators.
   - `operator`: synthetic queries using `speaker:`, `tag:`, `collection:`, `date:`, `type:`,
     `lang:`, quoted phrases, `-term` and `OR`. Gold is the exact file set by construction.
     **Scored as set precision and recall equal to 1.0** (correctness), not as nDCG. Any
     difference fails.
3. **Latency shapes added to `--latency N`:**
   - `facets` (SQ-F), `suggest` (SQ-S), `didyoumean` (SQ-S), `infile` (`file_uuid` scoped);
   - `syntax` (an operator query);
   - `deep` (page 20);
   - plus a **scale** run (item 5).
   Each is timed through the service function the endpoint calls, as `search_surface._timed` does.
4. **Absolute SLO mode.**
   - `--slo backend/tests/eval/slo/search.json` fails (exit 4, like `GATE_EXIT`) when a shape's
     p95 exceeds its absolute budget.
   - The relative 15% ratchet stays as it is.
   - Budgets are proposed in §9.3 and confirmed by the owner (Q6).
5. **Scale corpus for latency only.**
   - `tests/eval/synthetic/` gains a `--files 10000` profile (deterministic, seeded) that is
     injected on a fresh stack.
   - Quality is not scored on it (its realism is the risk `rag-evaluation.md` names). It exists
     because latency on 500 QMSum files says nothing about a 10k-file library.
6. **Per-tenant runs (needed by SM-*).**
   - `--tenant org:<id>|personal` drives the search as a user of that tenant, and `metrics.json`'s
     `index` block records the tenant's **space key and fingerprint** (§10.3) as well as the model
     id.
   - A number that does not name its space is not comparable. This extends the existing rule that
     a result must name its embedding model.
7. **Tier rule, unchanged and mechanical.** Rows carry `license_tier`. `metrics.md` lists Tier A
   rows only. Tier B corpora (MeetingBank, ELITR, xlsum) may be run with `--allow-tier-b` into
   `.claude/work/` only. SQ-E adds a unit test that fails if a Tier B row reaches `metrics.md` or
   any path under `backend/tests/eval/baselines/`.

### 2.3 Files
- New: `scripts/rag_bench/query_classes.py`, `scripts/rag_bench/slo.py`,
  `backend/tests/eval/slo/search.json`, `backend/tests/eval/harness/typo_perturb.py`,
  `backend/tests/eval/synthetic/known_item.py`, `backend/tests/eval/synthetic/operators.py`.
- Changed: `scripts/rag_bench/{search_surface,search_gate,parser,cli}.py`,
  `backend/tests/eval/harness/file_qrels.py`, `backend/app/scripts/corpus_injection/adapters/`
  (only if the `[verify]` above finds adapters missing).

### 2.4 Tests (red first)
- `tests/eval/test_typo_perturb.py`: the same seed gives the same output; every perturbed word is
  within edit distance 1; words of 4 characters or fewer are untouched. It goes red against a stub
  that returns its input.
- `tests/eval/test_search_slo.py`: a synthetic `latency.json` over budget exits 4 and one under
  budget exits 0. It goes red before `slo.py` exists.
- `tests/eval/test_tier_b_never_published.py`: as described above. Watch it fail by planting a
  Tier B row in a temporary results directory.
- `tests/eval/test_operator_class_scoring.py`: a run that misses one gold file of an operator
  query scores recall below 1 and fails.
- Extend `tests/eval/test_eval_search_surface.py` with the MIRACL file-qrels mapping.

### 2.5 Acceptance
- On a fresh stack, `./opentr.sh bench rag --fresh sq0 --surface search --latency 200` produces
  rows for QMSum, MIRACL-es, Mr. TyDi (at least one language) and CIRAL, across the four classes.
- The coordinator commits them as `backend/tests/eval/baselines/search-surface-p0/` (§13, P-W0).
- **Lane:** SQ-E, branch `lane/sq-eval-ext`, **sonnet, effort medium**. No stack in the lane.

---

## 3. SQ-Q: smart queries (query syntax and query understanding)

### 3.1 Goal
Support quoted phrases anywhere in a query, `-exclusion`, `OR`, and the field operators `speaker:`,
`tag:`, `collection:`, `date:` (with ranges), `type:audio|video` and `lang:`.

**Plain queries must stay byte-identical.** The tuned should-clause builder
(`query_building._build_text_query`, fixed through #606) keeps answering every query that uses no
syntax. That protects every existing gate number.

### 3.2 Design
- **Parse, then route.** `services/search/query_syntax.py` holds one parser, built on stdlib
  `shlex` (POSIX mode, `whitespace_split`, quotes kept).
  - Operators come off first and map onto the **existing** `_build_filters` parameters:
    `speakers`, `tags`, `collection_uuid`, `date_from`/`date_to`, `file_type`, `language`.
  - The parser returns
    `ParsedQuery(text, phrases, excluded, or_groups, filters, has_syntax)`.
  - Today `_parse_query_operators` handles `speaker:` only. It is **deleted**, and the parser
    replaces it. There is one implementation.
- **Date grammar.**
  - Forms: `date:2026-11`, `date:2026-11-03`, `date:>2026-01-01`, `date:<…`, `date:2026-01..2026-03`.
  - Parsing uses `datetime.date.fromisoformat`; no regex for the dates themselves.
  - An invalid date is a 400 with a fixed, translatable error key. It is never silently ignored.
- **Visibility rule.**
  - `collection:<name>` resolves through `collection_visibility.resolve_collection_filter`. A
    hidden or ambiguous name matches **nothing**, the same rule as today's `collection_uuid`.
  - `speaker:` matches the display name exactly. The rename-propagation rule
    (`services/search/CLAUDE.md`) applies unchanged.
- **Text leg when `has_syntax`.**
  - `simple_query_string` runs over the same `_get_search_fields(...)` list, with
    `default_operator: and`, `flags: PHRASE|NOT|OR|PREFIX|WHITESPACE|ESCAPE`
    (no `FUZZY`, `NEAR` or `SLOP` exposed), and `lenient: true`.
  - The doc'd property that decides this: it never raises on bad syntax.
  - An uppercase ` OR ` is rewritten to `|`; a lowercase "or" stays a word (Google's convention,
    Q9).
  - The typo tolerance of the plain path is kept by adding the existing AND-fuzzy clause over the
    non-excluded, non-phrase terms. That reuses `_build_text_query`'s clause; it is not a second
    fuzzy rule.
- **Semantic leg when `has_syntax`.**
  - The query is embedded with the operators, the excluded terms and the quote characters
    stripped.
  - The exclusions become a `must_not` match on `content` **inside** the kNN clause's `filter`
    (efficient filtering, through `semantic_clause.py` from SE-B and SE-E-S2). The semantic leg
    then cannot bring back a chunk the user excluded.
  - Phrases become a `filter` only when the whole query is a single quoted phrase. A phrase is
    lexical, and a kNN neighbour without it is not a match.
- **Query understanding.** Light and rule-based, with no LLM on the search path:
  - A query that is a single date, or a single known speaker, offers an operator chip ("Filter to
    speaker X?"). It does not auto-apply the filter.
  - This follows the repo's rule that suggestions are surfaced, not applied. The chip is the UI
    of the same parser output.
- **Help popover.** Lists the syntax, in 12 locales, with light and dark parity. A `?` button sits
  beside the query field on the search page and in the in-file find bar (in-file parity, §7).

### 3.3 Files
- New: `backend/app/services/search/query_syntax.py`, `frontend/src/components/search/SearchSyntaxHelp.svelte`.
- Changed:
  - `services/search/query_building.py`: delete `_parse_query_operators`; add the `simple_query_string` branch;
  - `hybrid_search_service.py` (call the parser) and `filters.py` (merge parsed filters with the
    explicit query parameters; **an explicit parameter wins** and the parser's duplicate is dropped
    with a `filters_applied` note);
  - `semantic_clause.py` (exclusion filter);
  - `api/endpoints/search.py` (400 on an invalid operator value);
  - `routes/search/+page.svelte`, `components/TranscriptSearch.svelte`;
  - all 12 `frontend/src/lib/i18n/locales/*.json`.

### 3.4 Index or mapping changes
None.

### 3.5 Tests (red first)
- Unit `tests/unit/test_query_syntax.py`:
  - one row per grammar form, including `speaker:"Ana María" -budget "next quarter" OR roadmap`;
  - unbalanced quotes fall back to plain text without raising;
  - an unknown `foo:bar` stays text;
  - goes red against a stub returning `ParsedQuery(text=raw)`.
- Unit `tests/unit/test_plain_query_body_unchanged.py`: for 40 committed plain queries, the
  OpenSearch body built after the change is **byte-identical** to a fixture captured before it.
  Capture the fixture in the lane's first commit, before any code change.
- Unit `tests/unit/test_exclusion_reaches_knn_filter.py`: `-budget` puts a `must_not` inside the
  `knn.filter`, not in the outer bool.
- Integration (pending the wave run) `tests/integration/test_query_syntax_opensearch.py`: on
  seeded files, every grammar form returns exactly the expected file set. An excluded word never
  appears in any returned occurrence's snippet. `test_search_completeness_opensearch.py` is
  extended with a syntax query and pages through it.
- Frontend vitest for the popover and the chip; `npm run check:i18n`.

### 3.6 Gate
- `operator` class at set precision and recall of 1.0.
- QMSum `clean` and `typo` classes not worse (the CI must not exclude 0 on the negative side).
- `syntax` latency shape within SLO.

**Lane:** SQ-Q, `lane/sq-query-syntax`, **sonnet, effort medium**.

---

## 4. SQ-F: facets with counts, and filters

### 4.1 Goal
Facets with counts **for the current query**: speakers, tags, collections, dates (histogram),
type and language. Multi-select works within a facet, OR within a facet and AND across facets, as
web search engines do.

Today `GET /api/search/filters` (`suggestions.get_available_filters`) returns corpus-wide speakers,
tags and a date range, so its counts ignore the query.

### 4.2 Design
- **A separate `size: 0` request.** Never put `aggs` on the collapsed hybrid body: it raises the
  `ArrayIndexOutOfBoundsException` documented in `collapse_bodies.py`.
- **Count semantics (Q10, recommendation from phase-1 D10).**
  - Counts are over the **keyword (BM25) matches** of the query, plus the tenant, ACL,
    availability, chunk-plane and hidden-file clauses (`access_filter_clause`,
    `org_filter_clauses`, `chunk_plane_clause`, `exclude_files_clauses`).
  - For an empty query (browse) they count every visible file.
  - The UI labels them "files containing your words". kNN has no total, so semantic-only matches
    are not counted, and the label says so.
- **Unit: files, not chunks.**
  - Every facet is a `terms`/`date_histogram` with a `cardinality` sub-aggregation on `file_uuid`.
  - Doc counts are chunk counts, so they would inflate by file length. `cardinality` with
    `precision_threshold: 10000` is the pattern `collapse_bodies.py:360` already uses.
- **Multi-select facets.**
  - Each facet's aggregation is wrapped in a `filter` aggregation holding **all other** facets'
    selections. The main hit query then applies every selection.
  - This is the documented pattern: per-facet `filter` aggs, or `post_filter`. Pick the per-facet
    `filter` aggs, because the hit query lives in a different request anyway.
- **Collections.**
  - The index carries `collection_ids` (integers). Names, and whether each one is visible, come
    from Postgres in **one** query per request, through the repository function that already
    exists (`collection_visibility.org_readable_collection_ids` plus a name lookup in
    `collection_queries.py`).
  - Buckets of collections the caller cannot see are dropped.
  - No query runs per bucket.
- **Caching.** The request carries `request_cache: true`. The shard request cache keys on the full
  body, which contains the ACL terms, so it is per caller and safe.
- **Endpoint.**
  - `GET /api/search/facets` takes the same query and filter parameters as `GET /api/search` (one
    shared dependency that parses them, so the two cannot drift).
  - The response model is a Pydantic `SearchFacets`.
  - The handler is thin and calls `services/search/facets.py`.
  - The old `GET /api/search/filters` stays for the gallery if it has other callers
    **[verify with rg]**. Otherwise it is deleted and the page moves to `/facets`, so there is one
    implementation.
- **UI.**
  - The search sidebar shows facet groups with counts, a "show more" control, selected chips, and
    a date histogram rendered with the existing chart pattern.
  - 12 locales, light and dark.
  - Facet selection writes the same URL parameters as today (`lib/mediaSearch/searchParams.ts`),
    so links and back and forward keep working.

### 4.3 Files
- New: `backend/app/services/search/facets.py`, `backend/app/schemas/search_facets.py`,
  `frontend/src/components/search/SearchFacets.svelte` (+ test).
- Changed: `api/endpoints/search.py` (and `search_helpers.py` for the shared parameter dependency),
  `services/search/suggestions.py` (remove `get_available_filters` if it has no other caller),
  `routes/search/+page.svelte`, `stores/search.ts`, `lib/mediaSearch/searchParams.ts`,
  `backend/openapi.json` with `frontend/src/lib/api/generated/openapi.d.ts` (regenerated in the
  route commit), and the 12 locales.

### 4.4 Mapping changes
None. `content_type`, `language`, `tags`, `speaker`, `collection_ids` and `upload_time` already
exist. Add `eager_global_ordinals` to `language` and `content_type` only if SQ-P measures a win;
that is a mapping update, not a rebuild.

### 4.5 Tests (red first)
- Unit `test_facet_body_shape.py`: per-facet `filter` aggs exclude their own selection and include
  the others; `cardinality` on `file_uuid` is present; there is no `aggs` on any collapsed body.
  The AST sweep extends `test_chunk_plane_compat_arm.py`'s pattern, and every facet reader must
  decide its plane.
- Integration `test_search_facets_opensearch.py` (pending wave):
  - a two-tenant fixture where tenant B's speakers and tags never appear in tenant A's facets
    (the leak test, watched red by temporarily dropping `org_filter_clauses`);
  - counts equal the number of distinct files;
  - a hidden collection never appears;
  - a quarantined file is counted only for an admin.
- API test: the `/facets` parameter set equals `/search`'s (fails on drift).
- Query-plan test: the collection-name lookup uses its index, following the `EXPLAIN` pattern of
  `tests/api/test_gallery_held_query_shape.py`.

### 4.6 Gate
- Facet p95 within SLO on the scale corpus.
- QMSum quality unchanged. Facets do not touch ranking, so a change there is a bug.

**Lane:** SQ-F, `lane/sq-facets`, **sonnet, effort medium**.

---

## 5. SQ-M: the mapping bundle and copy-mode rebuild (one rebuild for all of #1076)

### 5.1 Goal
Land every new field that SQ-S, SQ-L and SM-* need in **one** schema change. Populate those fields
for the existing corpus **without re-embedding**.

### 5.2 New fields (additive)

| Field | Type / analyzer | For |
|---|---|---|
| `title.sayt` | `search_as_you_type` | SQ-S autocomplete |
| `speaker.sayt` | `search_as_you_type` (a subfield of the keyword `speaker`) | SQ-S autocomplete |
| `content.trigram` | text, custom `trigram` analyzer (standard tokenizer, lowercase, shingle 2–3, **no stemming**), per the did-you-mean docs | SQ-S phrase suggester |
| `content.syn` | text, standard + lowercase; `search_analyzer` = the same plus `synonym_graph` (`updateable: true`) | SQ-L synonyms |
| `content_<lang>` for the bounded set in §8 | text, the built-in language analyzer | SQ-L |
| `embedding_space` | keyword | SM-*: which space wrote this vector (the #437 survey becomes per space) |

`content.syn` and `content_<lang>` are **not** multi-fields of `content` for every language. Every
document would then be analysed by every language analyzer. Instead:
- `content_<lang>` is filled only for documents whose `language` equals `<lang>` ("one language
  per field");
- the fields are populated by an **ingest pipeline**, `chunk_derived_fields_v1`, with one `script`
  processor;
- that pipeline is set as each versioned index's `index.final_pipeline`.

`final_pipeline` runs after any default or request pipeline. That includes the ML Commons
embedding pipeline under the `opensearch` provider, and it applies to `_reindex` writes as well.
So writes and the backfill share **one** implementation, with no Python copy of the rule.

### 5.3 Schema version
This is a **minor** bump through `ADDITIVE_MAPPING_STEPS` (step 4) in
`services/ingest_artifacts/index_mapping.py`. It changes no field type and does not bump
`_INDEX_VERSION`.

Existing documents lack the new values until they are rewritten, so the step records "needs
backfill". `index_health` then reports `backfill_pending` until the copy-mode rebuild (§5.4)
completes.

### 5.4 Copy-mode rebuild (an extension of Lane A)
Lane A's rebuild always rebuilds from Postgres, which re-embeds. A mapping-only change does not
need new vectors. SQ-M adds `strategy = copy | rebuild`:
- `copy`:
  - create `…_000N+1` with the new mapping and `final_pipeline`;
  - `POST _reindex` from the live index to it with `dest.pipeline` unset (the `final_pipeline`
    applies). Run it as `wait_for_completion=false` and poll the task inside the Celery task, with
    a deadline. Do not poll from a handler;
  - then Lane A's dirty-set catch-up, verify and swap, unchanged.
  - Vectors are copied from `_source`. **[verify]** whether 3.10.1 indices use k-NN derived
    source (`index.knn.derived_source.enabled`). If so, vectors are reconstructed on read and
    `_reindex` still sees them. The lane proves it with the sample check below.
- `rebuild`: Lane A's existing path, used for model or window changes.
- **Verify step addition:** for a stratified sample of 200 documents, the cosine between the live
  and new vectors is ≥ 0.999999, plus the per-file document count and ACL tuple checks Lane A
  already runs.

### 5.5 Files
- Changed: `services/ingest_artifacts/index_mapping.py` (fields, analyzers, step 4),
  `services/search/index_schema.py` (body), `services/search/pipelines.py` (`chunk_derived_fields_v1`
  body, plus drift detection in the style of `_check_existing_pipeline_config`),
  `services/search/chunk_rebuild.py` and `tasks/chunk_rebuild_task.py` (`strategy`, both from Lane
  A), `services/search/index_health.py` (`backfill_pending`), `services/search/indexing/bulk.py`
  (stamp `embedding_space`; until SM-B it is the single default space key).
- New: `backend/app/services/search/derived_fields.painless` (script source, loaded as a resource),
  plus its golden tests.

### 5.6 Tests (red first)
- Unit `test_derived_fields_pipeline_body.py`: the pipeline body is a single `script` processor;
  the language set in the script equals `SEARCH_LANGUAGE_FIELDS` (one constant, read by both the
  mapping and the script generator).
- Integration (pending wave) `test_derived_fields_opensearch.py`:
  - index an `es` chunk and an `en` chunk; `content_es` exists only on the first; `content_en`
    follows the bounded set;
  - goes red before the pipeline is attached.
- Integration (pending wave) `test_copy_rebuild_keeps_vectors_opensearch.py`:
  - the copy rebuild leaves the vectors identical, the document count conserved and the search
    never empty (Lane A's 200 ms poller);
  - `survey_embedding_models()` stays uniform.
- Lane A's AST read/write discipline test covers the new module.

### 5.7 Gate
- P-W1 sweep runs the copy rebuild on the QMSum fresh stack.
- `--gate-against search-surface-p0` passes: the new fields are unused until P-W2, so quality must
  be identical and latency within 15%.
- Commit the new baseline `search-surface-p1`.

**Lane:** SQ-M, `lane/sq-mapping-bundle`, **sonnet, effort high**. It touches the rebuild path, so
it is reviewed by opus at merge. **Depends on:** Lane A merged.

---

## 6. SQ-S: assistance (autocomplete, did-you-mean, recent searches)

### 6.1 Autocomplete
- **Keep the filtered-query design.** Replace `match_phrase_prefix` on `title` and `prefix` on
  `speaker` with `multi_match type: bool_prefix` over `title.sayt` and its `._2gram`/`._3gram`/
  `._index_prefix` subfields, and the same for `speaker.sayt`. This is the documented
  `search_as_you_type` query.
- The same `scope_filter` as today stays: ACL, tenant, chunk plane and hidden files.
- **Do not use the completion suggester.** It filters only by `contexts`. Per-user ACL with shared
  files cannot be expressed as contexts, so it would suggest titles of files the user cannot open.
  This is the exact leak class #817 fixed for speakers.
- Add "recent searches" and "operator hints" groups to the dropdown (`SearchAutocomplete.svelte`).

### 6.2 Did-you-mean
- Shown when the result count is below `SEARCH_DIDYOUMEAN_MAX_RESULTS` (default 3) or when the
  `typo`-class detector fires.
- Uses a phrase suggester on `content.trigram` with a `direct_generator`, and **`collate`**.
  - The collate query is a template that contains the caller's full filter list: tenant, ACL,
    availability, chunk plane and hidden files. With `prune: false`, a suggestion is offered only
    if it matches at least one document **the caller can read**.
  - Without collate, the suggester's term dictionary spans every tenant. "Did you mean <a word
    only in another org's private meeting>" is a data leak.
- The response returns the suggestion with highlight markers. The UI shows "Did you mean X?" as a
  link and **never auto-replaces** the query.
- **Side channel, recorded:** the suggester's candidate scores use index-wide term statistics.
  Collate removes leakage through which terms are offered. Only the ordering among
  tenant-visible candidates can be influenced by other tenants. That is accepted and written into
  `services/search/CLAUDE.md`.

### 6.3 Recent searches (Q7)
- Per user, **in `localStorage` only**: at most 10 entries, cleared on logout and on a scope
  (tenant) switch, and opt-out in the user settings.
- There is no server table, so there is no erasure surface and no Alembic revision.
- **Popular searches are not built.** Across tenants they leak. Within a tenant, query text
  carries personal data, and a k-anonymity threshold is a new data-governance surface (Q7).

### 6.4 Files
- New: `backend/app/services/search/did_you_mean.py`, `frontend/src/lib/search/recentSearches.ts` (+ test).
- Changed: `services/search/suggestions.py`, `api/endpoints/search.py` (`/suggestions` response
  model gains `did_you_mean` via the search response or `GET /api/search/did-you-mean`; prefer
  **in the search response**, computed only when below the threshold, to save a round trip),
  `components/search/SearchAutocomplete.svelte`, `routes/search/+page.svelte`, user settings
  (opt-out), and the 12 locales.

### 6.5 Tests (red first)
- Integration `test_did_you_mean_tenant_safe_opensearch.py`: tenant B indexes "zyxtrolex";
  tenant A queries "zyxtrolax" and gets **no** suggestion; tenant B gets "zyxtrolex". Watched red
  with collate removed.
- Integration `test_autocomplete_acl_opensearch.py`: a title of a file shared to A appears for A;
  an unshared title never appears.
- Unit `test_recentSearches.test.ts`: cap, dedupe, cleared on logout and on tenant switch.

### 6.6 Gate
- `typo` class: nDCG@10 with "accept the suggestion" simulated in the harness rises, or stays equal.
- `suggest` p95 ≤ SLO, and `didyoumean` p95 ≤ SLO.
- `known_item`: autocomplete top-4 contains the gold title at ≥ the P-W0 rate.

**Lane:** SQ-S, `lane/sq-assist`, **sonnet, effort medium**. **Depends on:** SQ-M fields and the P-W1
copy rebuild.

---

## 7. SQ-H: highlights, snippets, grouping, jump-to-timestamp and in-file parity

### 7.1 Exact highlighting on the hybrid path
- Today, RRF plus collapse strips inner-hit highlights. `_detect_keyword_match_fallback` and
  `_generate_synthetic_snippet` exist for that reason, and `services/search/CLAUDE.md` says not
  to "simplify" them away.
- OpenSearch documents `collapse.inner_hits` with hybrid queries as supported from 3.2. We run
  3.10.1.
- **Arm H1:**
  - send `collapse.inner_hits` with `highlight` on the hybrid body;
  - measure latency against the current body (the #1064 cost class: inner hits are one
    sub-search per group);
  - measure highlight precision on QMSum gold spans: the fraction of highlighted tokens inside a
    gold span.
- **Arm H2:** keep collapse without inner hits, and highlight only the displayed page with one
  `ids` query plus `highlight`. This mirrors `_hydrate_page_highlights` on the keyword path.
- **Ship whichever passes the gate. The expectation is H2** **[estimate]**. Delete the synthetic
  fallback only if the chosen arm makes it unreachable (dead-code audit), never by assumption.

### 7.2 Semantic passage highlighting
- For each displayed `semantic`-match occurrence, mark the **sentence** most similar to the query:
  - split with the existing `sentence_splitter`;
  - embed the sentences through the tenant's space provider (`embed_documents`, one batch per
    page, at most 200 sentences);
  - cosine against the cached query vector, in app memory.
- No score is read from OpenSearch, so the cosine trap does not apply. The cosine is computed
  directly. **No threshold is shown as a similarity number.**
- **Masking interplay** (read `services/search/notes/snippet-masking.md` first):
  - selection runs on the unmasked text, inside the deployment, with no egress (the provider egress
    guard from phase 1 applies);
  - the marker is applied to the **masked** snippet by sentence index;
  - a sentence that masking removed or merged is not marked.
- **Budget:** the page's semantic highlighting adds at most `SEARCH_SEMANTIC_HIGHLIGHT_BUDGET_MS`
  (default 60). It is skipped (logged and counted) when the provider is slow. It is a progressive
  enhancement, never a failure.
- **Rejected: OpenSearch `type: semantic` highlighting.** It needs an ML Commons-deployed
  TorchScript highlighter model, which reintroduces the dependency #978 removes and does not work
  on managed domains.

### 7.3 Grouping and limits
- **"Showing N of M" in a file.** `SEARCH_MAX_SNIPPETS_PER_FILE = 10` stays the card limit. A "Show
  all M matches in this file" link opens the in-file search (`file_uuid=` scope), which pages
  through **every** occurrence with a cursor (§9.4). That removes the silent cap noted in the
  issue comment.
- **Grouping by file is kept**, because collapse is the product shape. A file's occurrences are
  ordered by time, with the best match marked. This is an option toggle and is measured as UX
  only, not as a ranking change.

### 7.4 Jump-to-timestamp and in-file parity
- `SearchOccurrence.svelte` already deep-links by `start_time` **[verify in the browser]**.
- **In-file parity:** the in-file find bar (`TranscriptSearch.svelte`) uses the same parser (SQ-Q),
  the same highlighter and the same masking, by calling `/api/search?file_uuid=`.
- A vitest test plus an e2e smoke check confirm that one query returns the same occurrences in
  both places.

### 7.5 Files
- Changed: `services/search/{collapse_bodies,collapsed_search,highlighting,result_processing}.py`,
  `snippet_redaction.py` (marker application by sentence index).
- New: `services/search/semantic_highlight.py`.
- Frontend: `components/search/{SearchOccurrence,SearchResultCard}.svelte`,
  `components/TranscriptSearch.svelte`, the 12 locales.

### 7.6 Tests (red first)
- Integration `test_hybrid_highlight_precision_opensearch.py` (pending wave): on seeded files with
  known spans, every keyword occurrence returned by hybrid carries a highlight inside its span.
  It goes red on today's synthetic path for the cases that path misses **[the lane records which]**.
- Unit `test_semantic_highlight_masking.py`: a masked sentence never carries a marker; a timeout
  produces no markers and no exception.
- Extend `test_search_completeness_opensearch.py`: "show all" for one file returns M occurrences
  with no duplicates.
- e2e (pending wave): search, then show all, then click an occurrence; the player seeks within
  ±0.5 s of `start_time`.

### 7.7 Gate
- Highlight precision (a new measure reported by SQ-E's harness on QMSum gold spans) ≥ P-W1.
- Page-1 p95 within 15%, or the arm is rejected.

**Lane:** SQ-H, `lane/sq-highlights`, **sonnet, effort high**. **Depends on:** SQ-Q (shared parser
for in-file parity).

---

## 8. SQ-L and SQ-R: multilingual analyzers, synonyms and relevance tuning

### 8.1 SQ-L: multilingual analyzers and synonyms

- **Bounded language set.** `SEARCH_LANGUAGE_FIELDS` = `ar, de, es, fr, it, ja, ko, nl, pt, ru, zh`
  (the UI's 12 locales minus `en`, which `content` serves). `ja`, `ko` and `zh` use the built-in
  `cjk` analyzer (bigrams). The rest use their built-in language analyzers.
- Other languages fall back to `content` plus `content.exact`. Adding a language is a mapping step
  plus a copy rebuild.
- **Query side.**
  - Add `content_<lang>^w` to the field list (`_get_search_fields`) for the languages present in
    the tenant's corpus.
  - That set comes from a cached `terms` aggregation on `language` per tenant, keyed on the corpus
    version.
  - If `lang:` is given, only that field is used.
- **The existing measurements are the control.** `miracl-es-bm25-default-506` and
  `miracl-es-bm25-nostem-506` (#506) measured English stemming against no stemming on Spanish
  BM25. Read them first. The arm here is `content_es` (Spanish analyzer) against both.
- **Synonyms.**
  - An instance-wide, admin-editable list (Q8). It is stored as a DB-backed `SystemSettings` JSON
    value, validated (at most 2,000 rules, Solr format).
  - It is written into the `synonym_graph` filter of `content.syn`'s search analyzer.
  - It is applied with the refresh-search-analyzer API **[verify on 3.10.1; if not available, a
    change needs a close/open of the index, which is refused (repair rules), so the fallback is a
    copy rebuild]**.
  - Off by default. The query adds `match content.syn` only when rules exist.
  - Per-tenant synonyms are **not** possible with an index analyzer and are not offered.
- **Files:**
  - `services/search/query_building.py` (fields);
  - new `services/search/language_fields.py` (the constant and the cached set; the mapping
    generator in SQ-M reads the constant);
  - new `services/search/synonyms.py`;
  - new admin endpoint `api/endpoints/search_synonyms.py` (`get_current_admin_user`);
  - `components/settings/SearchSettings.svelte` (a synonyms editor);
  - the 12 locales.
- **Tests (red first):**
  - unit `test_language_field_selection.py`;
  - integration `test_language_fields_opensearch.py` (a Spanish morphological variant, e.g.
    "canciones" against "canción", is found through `content_es` and **not** through `content`
    alone; red before the field is queried);
  - integration `test_synonyms_refresh_opensearch.py` (add a rule, refresh, the query matches; no
    reindex).
- **Gate:**
  - MIRACL-es, Mr. TyDi and CIRAL keyword and hybrid nDCG@10 rise with a CI excluding 0 on at
    least one corpus, and no Tier A corpus falls (paired bootstrap);
  - QMSum (English) unchanged;
  - synonyms gated on a synthetic synonym query class (SQ-E adds it in P-W2 if SQ-L lands) and
    must not move QMSum.
- **Lane:** SQ-L, `lane/sq-multilingual`, **sonnet, effort high**. **Depends on:** SQ-M and the
  P-W1 copy rebuild.

### 8.2 SQ-R: relevance tuning (measured; only winners ship)

Every arm is an env or bench flag on a fresh stack, scored by the gate with paired bootstrap per
class and corpus. Per the #363 precedent, "RRF stays" until something beats it on **both**
QMSum and the synthetic tier. The arms:

1. **Field boosts.**
   - Today the weights are `content^3`, `content.exact^2`, `title^2` and `speaker^3`.
   - Arms: title in {2, 4, 6}, speaker in {1, 3}, and a `summary` source boost. The summary plane
     already exists (`search_summary_plane`); the arm fuses its file-level rank as a third RRF
     list at file level only, **[estimate: largest expected win on `known_item`]**.
2. **Recency.**
   - A `function_score` with `gauss` decay on `upload_time` (scale 180 d, decay 0.5), in the BM25
     leg only (decay functions are documented in the function-score query page).
   - QMSum has no meaningful dates, so this is gated on the synthetic tier with planted recency
     intent. It **ships off** unless the owner wants it (Q11).
3. **File-level scoring.**
   - Collapse keeps a file's best chunk. Arm: a file score equal to its best chunk's RRF plus
     `β·log(1 + n_matching_chunks)`, computed in app over the fused window.
   - The window is already in memory, so this costs no extra request.
4. **Fusion re-check at file level.**
   - The #363 arms were chunk-level chat retrieval. The search surface is file-level.
   - Re-run the three best #363 arms (`notes/fusion.md`) on `--surface search`.
   - It ships only on a both-corpus win.
5. **Not used as the gate: OpenSearch Search Relevance Workbench.**
   - It needs Dashboards, stores experiments in a cluster index, and its metric implementation is
     not `trec_eval`. The tie-break trap in `rag-evaluation.md` makes metric identity part of the
     claim.
   - Its `HYBRID_OPTIMIZER` idea (a weight sweep over two clauses) is what arm 4 does in our
     harness.

**Files:** `services/search/{query_building,fusion,collapsed_search}.py`, `core/settings_search.py`
(env-only knobs per #566), `scripts/rag_bench/` (an arm flag per knob).

**Tests:** for each knob, unit tests that the body changes only when the knob is on (the
byte-identical fixture from SQ-Q stays green with every knob at its default).

**Acceptance:** a results table (Tier A rows) in the PR and in
`docs/rag-results/rag-evaluation-record.md`, negative arms included.

**Lane:** SQ-R, `lane/sq-relevance`, **sonnet, effort high**. Code in P-W2; the coordinator runs
the arms in the P-W2 sweep, and winners flip defaults in P-W3.

---

## 9. SQ-P: speed, limits and SLOs

### 9.1 The limits recorded in the #1076 comment, and what changes

| Limit (#1074/#1080 check) | Mechanism | Change |
|---|---|---|
| 10 snippets per file | `SEARCH_MAX_SNIPPETS_PER_FILE` | Kept as the card limit; "show all" (§7.3) removes the dead end |
| 1,000 files reachable | `SEARCH_MAX_OVERFETCH = 1000` (`settings_search.py:138`) | Measure p95 at 1,000, 2,000 and 5,000 on the scale corpus. Raise to the largest value within SLO. Above it, the UI states the cap ("Showing the top N files. Refine your query or add a filter."), as web engines do. **No silent cap** (Q12) |
| Page-1 total capped at 200, growing while paging | Total derived from collapsed groups in the window | `total_files` comes from a `size: 0` BM25 cardinality count (`/count` already exists) and is labelled "about N files" for hybrid. It is **stable across pages** (a test) |
| Semantic-only matches beyond the 200-chunk window not listed | Hand-sized fused window (#1079 rule: sized as page 1 on every page) | Adopt the hybrid query's documented `pagination_depth` / fusion `window_size` instead of the hand-sized window. Keep the #1079 invariant (the window does not grow with the page number). Measure R@50 on the semantic-only gold subset, before and after |

### 9.2 Speed work, each a measured arm
- `request_cache` on facets and counts (SQ-F).
- `eager_global_ordinals` on `language` and `content_type`.
- The query-vector LRU (phase 1) hit rate for pagination.
- Splitting the BM25 leg's `content` against `content.exact` clauses.
- Profile the hybrid body with `profile: true`, and **remember the #1064 lesson**: the expand
  phase is not profiled, so time the request end to end.

### 9.3 SLOs (proposed, Q6; dev host, single node, 10k-file scale corpus, warm)

| Shape | p50 | p95 |
|---|---|---|
| keyword page 1 | 60 ms | 150 ms |
| hybrid page 1 (`remote` provider, CPU TEI) | 120 ms | 350 ms |
| hybrid page 5 | 150 ms | 400 ms |
| facets | 40 ms | 120 ms |
| suggest | 15 ms | 50 ms |
| did-you-mean | 30 ms | 100 ms |
| in-file (`file_uuid`) | 30 ms | 100 ms |

**[estimate; P-W0 measures and the owner sets them]**

### 9.4 Paging and the cursor rule
- The search page pages **inside a bounded in-memory window** (client-side cut, #1078). That is
  not database `OFFSET`, and it stays.
- The **in-file "show all" list and any new list endpoint use an opaque cursor**: `search_after`
  on `(start_time, chunk_index)` with a point-in-time (PIT) id. This follows the repo's "cursor
  paging, never OFFSET" rule.
- PIT is documented at https://docs.opensearch.org/latest/search-plugins/searching-data/point-in-time/.
  It is opened with `keep_alive=1m` and closed when the list ends.

### 9.5 Files
`services/search/{collapse_bodies,collapsed_search,two_phase_search,split_bm25,hybrid_search_service}.py`,
`core/settings_search.py`, a new `services/search/infile_paging.py`, `api/endpoints/search.py`,
and the frontend pagination components.

### 9.6 Tests
- `test_search_completeness_opensearch.py` extended to a 2,000-file seeded corpus and the new cap.
- `test_total_stable_across_pages_opensearch.py`, red today (the total grows while paging).
- `test_keyword_search_latency_opensearch.py` budgets aligned with the SLO table.
- Unit tests for the PIT cursor encode and decode (an opaque base64 JSON with a version byte; a
  tampered cursor is a 400).

### 9.7 Gate
- The SLO mode passes on the scale corpus.
- QMSum and multilingual quality do not fall.

**Lane:** SQ-P, `lane/sq-speed-limits`, **opus, effort high**. Hard performance debugging across
the collapse, RRF and window interactions that broke #1078/#1079. **Last of the SQ lanes** (P-W3).

---

## 10. #978 Phase 2: multi-model embedding serving with per-tenant selection

### 10.1 Decision record (the #978 comment asks for one before Tier 2 is built)

**The routing unit is the tenant.**
- Two models give two vector spaces, so a query cannot be compared across them (#978 comment;
  #437 measured the mixed state at nDCG 0.44 against 0.66 and 0.76 for either clean space,
  `notes/embedding-models.md`).
- The unit that is "searched together" here is the **tenant**. Every transcript-plane reader ANDs
  `org_filter_clauses(organization_id)`, and org documents can never meet personal ones.
- **Per user is not coherent in the personal scope.** A personal-scope user's results include
  files *shared* by other personal-scope users (`accessible_user_ids`). If user A's model differed
  from user B's, B could not search A's shared file without a second embedding of it.
- So "per-user" selection is delivered as **the user's active tenant** (Q1). Community edition
  has no organizations, so it is one tenant, which is today's behaviour.

**Options for holding several spaces:**

| Option | For | Against | Verdict |
|---|---|---|---|
| **S1. Index family per space** (`transcript_chunks__<space>_<seq>`, with per-space aliases) | One dimension, `space_type` and HNSW config per index. Lane A's machinery reused, parameterised by space. Retiring a model deletes an index. #437's mixed state is impossible by construction (`_meta` pins the spec). A kNN query touches one index | More aliases. BM25 statistics are per index, so a tenant's keyword ranking shifts slightly when it moves (measured) | **Chosen** |
| S2. One index, one `knn_vector` field per model | No new indices | A field cannot be dropped, so retiring a model leaves dead data until a rebuild. A move updates every document of the tenant (a Lucene update is a full re-write). One HNSW graph per field per segment. Breaks phase 1's "the index `_meta` names the spec" | Rejected |
| S3. Index per tenant | Simplest isolation | Unbounded shard count (one per organization); the cluster's per-node shard limits | Rejected |
| S4. Cross-lingual aligned model only (LaBSE-style), no switch | Zero routing | Does not meet the issue's "different models per org". Still a candidate for the **default** (M-SM0 measures it) | Measured, not chosen as the mechanism |

**Bounds.**
- At most `SEARCH_EMBEDDING_MAX_SPACES` (env, default 3) live spaces.
- One space per model fingerprint. Many tenants share a space.

**The research pointers from the #978 comment, answered here:**
- Aligned models: measured in M-SM0.
- Multi-model score merging: not needed, because the design never merges across spaces (Tier 3
  only).
- Per-org re-embed cost: §10.5, measured in the P-W2 sweep.

### 10.2 Serving layer (D21: no torch, TEI or `ot-engine` only)

- **One TEI container per served model.** TEI does not serve several models in one process; its
  maintainers state that running several TEI instances on one GPU is the intended pattern
  (discussion #92).
  - SE-C's overlay already has `text-embeddings` plus `text-embeddings-next`. SM-D generalises
    them into **named slots** `text-embeddings-<slot>`, where slot ∈ {`a`, `b`, `c`} (bounded by
    `SEARCH_EMBEDDING_MAX_SPACES`). Each slot has `EMBEDDINGS_<SLOT>_MODEL_ID`, `_REVISION`,
    `_PLACEMENT=cpu|gpu`, `_DTYPE`, and `--tokenization-workers` set (TEI defaults to one per
    core, and N containers on one host would oversubscribe).
  - `text-embeddings-next` becomes slot `b`, so there is one mechanism. Delete the old name.
- **Registry discovery.**
  - `SEARCH_EMBEDDING_REMOTE_URLS` (phase 1) remains the single list of servers.
  - For each URL the registry reads `GET /v1/models` when it exists (multi-model servers, i.e.
    `ot-engine` later). Otherwise it reads `GET /info` (TEI, one model).
  - It builds `fingerprint → [urls]`. Several URLs for one fingerprint are replicas, spread
    round-robin.
  - Topology stays env-only (#566). **Which tenant uses which served model** is DB-backed (§10.4).
- **Why not Triton in v0.8.0.**
  - Triton has no tokenizer; it needs a Python/BLS backend or client-side tokenization.
  - It is a second CUDA owner on the engine card (optimization plan §3.11.3 item 4).
  - Its multi-model value (one process, `explicit` model control, rate limiter) is matched by TEI
    on CPU plus, later, `ot-engine`'s one-context registry and VRAM governor.
  - Its patterns are adopted:
    - registry states `pinned | lazy | stopped`, mirroring `explicit` load and unload;
    - the budget check mirrors the rate limiter's per-device resources.
- **Why not Infinity:** the licence (§0).

### 10.3 Fingerprints (per-index and per-document)
- **`space_key`** = `<model-slug>-<dim>-w<window>-<sha8>`, where `sha8` is the first 8 hex
  characters of `sha256(canonical_json(EmbeddingSpec + tokenizer_sha256 + dtype_class))`.
  - `dtype_class` is `fp32` or `fp16`. The parity floor (0.9999) decides whether fp16 is a
    different space. M-SM0 measures it; **if fp16 is below the floor, it is a different space**.
- **Per index:** each concrete index's `_meta.embedding` = `EmbeddingSpec` plus `space_key` plus
  `fingerprint` (phase-1 Lane A already writes `_meta.embedding`; SM-A adds the two keys).
- **Per document:** `embedding_space` keyword (SQ-M).
- **Startup and health check (per space).** The served model's fingerprint, from `/info` or
  `/v1/models` plus the tokenizer sha, must equal the live index's `_meta.fingerprint`. If it
  does not:
  - that space's semantic leg is disabled, falling back to BM25 with the flag (phase-1 fallback
    semantics);
  - `search_embedding_space_mismatch{space}` is set to 1;
  - an admin banner is shown.
  It is **never** queried with the wrong model.
- **`survey_embedding_models()` becomes per space.** A document whose `embedding_space` differs
  from its index's `space_key` is a #437-class mixed index, and that is a health failure.

### 10.4 Data model (Postgres; Alembic; repository layer)
Tables, with integer primary keys and a public `uuid`:
- `search_embedding_space`:
  - `id`, `uuid`, `space_key` (unique), `spec` (JSONB, check: an object),
    `state` (`building | live | retiring | retired`, check constraint), `created_at`, `retired_at`.
- `search_tenant_space`:
  - `id`, `organization_id` (nullable FK, `ondelete CASCADE`), `space_id` (FK),
    `pending_space_id` (nullable FK), `generation` (int), `updated_by_user_id`, `updated_at`;
  - **two partial unique indexes**: `organization_id` unique where not null, and a unique
    expression on `(organization_id IS NULL)` where null. That makes exactly one personal row.
- Lane A's D7 run table, generalised: `kind` ∈ {`rebuild`, `copy`, `tenant_move`}, plus
  `organization_id` (nullable) and `source_space_id`/`target_space_id`. **SM-A extends the table
  Lane A created** rather than adding a second run table.
- **Migration of the existing setting.**
  - `search.embedding_model` (SystemSettings) seeds the personal row and its space on upgrade.
  - Readers move to the repository; `settings_service.get_search_embedding_model` is deleted
    after its callers move.
  - There is one source of truth.
- **Repository:** all SQL in `services/search/space_queries.py`:
  - `tenant_space(org_id)`;
  - `spaces_live()`;
  - `assign_pending(...)` and `flip(...)` (a compare-and-set on `generation` inside one
    transaction);
  - `runs_page(cursor, limit)`: **cursor** on `(created_at, id)` descending, never `OFFSET`;
  - `language_mix(org_id)`: `SELECT language, count(*) FROM media_file WHERE organization_id = :o
    AND ... GROUP BY language`, with an index on `media_file (organization_id, language)`.
    **[verify]** whether a suitable index exists; if not, add it in the same revision.
- **Query-plan tests** for each repository query, in the `EXPLAIN` pattern of
  `tests/api/test_gallery_held_query_shape.py`: index scan, no seq scan on `media_file`.
- **Caching:** `tenant_space(org)` is cached per process, keyed on a Redis
  `tenant_space_generation:{org|personal}` counter (Lane A's generation idea, per tenant). There is
  one Postgres read per generation change, not per request.

### 10.5 Tenant move (reindex-on-change with alias swaps; reuses Lane A)
1. **Request.** An org admin selects a model from the allow-list (Q2). Platform admins pick the
   personal scope's model. The service refuses with 409 and a fixed sentence when:
   - the model is not served (registry);
   - a live space for it would exceed `SEARCH_EMBEDDING_MAX_SPACES`;
   - the budget check fails (§10.6);
   - disk headroom is short (Lane A's watermark check, sized by the **tenant's** store share,
     from a `_count` and the average document size).
2. **Space.** If the target fingerprint has no live space, create `transcript_chunks__<space>_0001`
   (empty) and its aliases:
   - `transcript_search__<space>` (read);
   - `transcript_chunks__<space>` (write, `is_write_index`).
   Every concrete index of every space is also added to **`transcript_chunks_all`**, the global
   **rewrite** alias, which has no write index. A bulk `index` to it fails loudly, by design.
3. **Run.** Insert a `tenant_move` run and set `pending_space_id`.
   - Dirty tracking is keyed by run, as in Lane A, but limited to the tenant's files.
   - Build by dispatching the existing per-owner fan-out (`model_switch.dispatch_reindex_for_every_owner`
     → `reindex_scope` gains an `organization_id` filter) with `target_index` = the target space's
     write alias, using the target provider.
   - The build batches run on the `embedding` queue.
4. **Catch-up and verify.** Lane A's step 4 runs on the tenant's subset: dirty files, the orphan
   sweep for the tenant, then per-file document counts and the ACL/availability tuple sample
   between source and target.
5. **Flip.** In one Postgres transaction: `space_id = target`, `pending = NULL`,
   `generation += 1`. Then bump the Redis counter.
   - Queries resolve the space per request from the cache. A query that straddles the flip is
     detected by re-reading the generation, and retried once (Lane A's rule).
6. **Retention.**
   - The tenant's documents stay in the source space for `SEARCH_INDEX_ROLLBACK_RETENTION_HOURS`
     (default 168). During that time, rewrites (ACL, availability, rename, erasure) reach both
     spaces through `transcript_chunks_all`.
   - After that, a `delete_by_query` with the tenant clause runs on the source space, audited, with
     a residual count of 0 verified.
   - A space with no tenants left after its retention is set to `retiring`; its indices and
     aliases are deleted (audited); `retired`. The admin UI then shows its slot as freeable.
7. **Rollback** (within retention) is a flip back, plus a catch-up of files dirty since the flip,
   embedded with the source model. That needs the source model still served, so the registry
   **refuses to drop a slot that has a space within retention** (startup check plus UI).

**Erasure and the receipt.**
- `erasure_receipt/stores_external.py` counts residuals through `transcript_chunks_all`, so source,
  target and retained copies are all measured.
- **The erasure test runs mid-move** (§10.8).

**Cost model (reported, not assumed).** The move cost equals the tenant's chunk, digest and
summary documents divided by the target provider's docs/s. The admin UI shows an estimate from the
live `search_embedding_request_seconds` rate before confirming. The P-W2 sweep measures one
QMSum-sized tenant move on CPU TEI and on GPU TEI (GPU 2 if idle, otherwise GPU 1 when the engine
is idle).

### 10.6 Memory budgeting across models

**Static catalogue.** `core/embedding_models.py`'s `OPENSEARCH_EMBEDDING_MODELS` entries gain
measured `ram_mb_cpu`, `vram_mb_fp32` and `vram_mb_fp16`, written by M-SM0. The optimization plan
owns any split of that file; **SM-A edits only the new keys, after LE-A per §14.1** (§12).

**The check runs when a slot is enabled and when a tenant is assigned:**
- **CPU slots:** Σ `ram_mb_cpu` + overhead ≤ `EMBEDDINGS_RAM_BUDGET_MB` (default 4096). Each
  container's `EMBEDDINGS_MEM_LIMIT` is derived from its own entry.
- **GPU slots:** Σ (`vram_mb_<dtype>` + CUDA context ≈ 400) ≤ `EMBEDDINGS_GPU_BUDGET_MB`.
  - That value **must equal** the engine profile's `gpu.reserved_external_mb` for the same card
    (optimization plan §3.11.4).
  - Startup compares it with `ot-engine`'s `Admin.Capacity` / `/healthz`. This needs the engine to
    expose `reserved_external_mb` (§11). A mismatch refuses GPU slots, and CPU keeps serving.
- **A model with any tenant assigned must be `pinned`** (running). A query never waits on a cold
  start. `lazy` exists only for a move's target, which is started before the run and must be
  healthy and parity-checked before the build begins.

**12 GB RTX 3080 Ti budget** (engine planning numbers from the optimization plan §3.3: about 8.7 to
9.2 GB resident, 1 GB headroom; **[estimate, M-SM0 measures]**):

| Placement on GPU 1 (12 GB) | Extra VRAM | Fits beside the engine? |
|---|---|---|
| none (all CPU TEI) | 0 | yes. **Steady-state default** |
| 1× GPU TEI MiniLM-L6 fp32 | 0.5–0.8 GB | yes, if `reserved_external_mb ≥ 800` and the engine profile keeps 1 GB headroom (≈ 11.0 GB total) |
| 1× GPU TEI multilingual-MiniLM-L12 fp32 | 0.8–1.2 GB | marginal. Only with the non-default ASR family evicted (optimization plan §3.3) |
| 2× GPU TEI (two contexts) | 1.3–2.0 GB | **no** on 12 GB beside the engine. Use GPU 2 (A6000) when it is idle |
| inside `ot-engine` (later): MiniLM-L6 + multilingual-L12, fp16, one context | ≈ 0.3 GB of weights + workspaces | yes. This is the reason to move them there (§11) |

**Rule:** on a 12 GB card, every **steady-state** space is served on CPU TEI. GPU TEI is used only
for **moves and rebuilds**, on GPU 2 when `nvidia-smi` shows it idle, or on GPU 1 when the engine is
idle. **Never GPU 0.** The phase-1 D11 recommendation is unchanged.

### 10.7 Per-tenant routing in code (SM-B)

**One resolver,** `services/search/space_routing.py`:
`resolve(tenant) -> SpaceHandle(space_key, read_alias, write_alias, provider, spec, generation)`.
Every reader and writer of the chunk plane takes a `SpaceHandle`:
- **Indexing:** the target write alias comes from the file's `organization_id`. `indexing/bulk.py`
  stamps `embedding_space`.
- **Search:** `HybridSearchService.search`, the facets, suggestions, did-you-mean, count, two-phase
  and split-BM25 paths all use `read_alias` of the caller's tenant. `semantic_clause.py` takes the
  handle, so the provider matches the space.
- **Chat:**
  - `chunk_retrieval.retrieve_chunks` / `retrieve_digests` and `retrieval_cache._embed_query`;
  - the retrieval cache key gains `space_key` plus the tenant generation;
  - `supported_rag_languages(db)` becomes `supported_rag_languages(db, tenant)`, so the
    English-only warning is per tenant.
- **Rewrites** (ACL, availability, rename, tenant backfill, label resync, erasure, the integrity
  sweeps) use `transcript_chunks_all`.
- **Cross-tenant moves of a file** (`org_content_transfer`, which exists: see
  `test_org_content_transfer_opensearch.py`) re-index the file into the receiving tenant's space
  and delete it from the source space. Moving `organization_id` in place would strand it in the
  wrong vector space.
- **Discipline test.** An AST sweep extends Lane A's `test_chunks_index_read_write_discipline.py`:
  - a kNN or `neural` body may only target a `SpaceHandle.read_alias`;
  - `transcript_chunks_all` may only appear in `update_by_query` / `delete_by_query` / `count`;
  - no code names a concrete `transcript_chunks__*` index outside `chunk_index_topology.py`.

### 10.8 Tests (SM-A, SM-B, SM-C; red first)

Unit:
- `test_space_key_fingerprint.py`: a change to the revision, window, dtype class or tokenizer
  changes the key; the same spec gives the same key.
- `test_budget_check.py`: GPU slots over budget are refused; a model with tenants cannot be
  `lazy`.
- `test_registry_discovery.py`: a `/v1/models` server with two models and a TEI `/info` server
  build `fingerprint → urls`; two URLs with the same fingerprint are replicas.
- `test_tenant_space_cache_generation.py`: a generation bump forces a reread.
- `test_local_adapter_absent.py`: no module under `app/services/embeddings/` imports `torch` or
  `sentence_transformers` (D21 regression guard; red if SE-B's local adapter is still present).

Migration (pending wave): Alembic up and down; the seed row for personal equals
`search.embedding_model`; the partial unique indexes reject a second personal row.

Query-plan: one per repository query (§10.4).

Integration (pending wave, fresh stack, two TEI slots on CPU):
- `test_two_tenants_two_spaces_opensearch.py`:
  - org X on MiniLM-L6 (384), org Y on mpnet (768);
  - each tenant's hybrid search returns only its files;
  - a kNN body never reaches the other space;
  - goes red when routing is bypassed.
- `test_tenant_move_no_gap_opensearch.py`: org X moves 384 → 768 while a reader polls every 200 ms
  (never empty, never a duplicate) and a writer indexes new files (present after the flip).
- `test_tenant_move_erasure_mid_build_opensearch.py`:
  - erase a file and revoke a share mid-build;
  - after the flip neither is present in either space;
  - the erasure receipt residual is 0.
- `test_tenant_move_rollback_opensearch.py`: flip, index new files, roll back. The source space
  holds the new files, embedded with the source spec, and the space survey is uniform.
- `test_space_fingerprint_mismatch_opensearch.py`: start a slot with a different revision; that
  space falls back to BM25 with the flag; the other tenant's semantic search is unaffected.

Quality (`--tenant`, P-W2 sweep): after the move, org X's search-surface metrics equal a **fresh
build** of the same corpus in the target model (paired bootstrap CI contains 0 for every class).
That proves the move loses nothing.

### 10.9 Tier 3 (not built) and its gate
Per-language sub-indices inside one tenant, with query fan-out and cross-space merging, are **not
built**. Gate to reopen it:
- a real tenant whose files are heterogeneous in language;
- **and** a measured nDCG loss on Tier A multilingual corpora for the best single multilingual
  model against per-language models (M-SM0 produces the per-language numbers);
- **and** a merging method (rank fusion across spaces, never score mixing) that beats the single
  model on both QMSum and MIRACL.

This is recorded in `rag-design-and-validation.md`'s "Deliberately not built" table by SM-E.

### 10.10 Admin UI (SM-E), 12 locales, light and dark

**Platform admin** (`SearchSettings.svelte`, which already has the model switch). It becomes three
panels:
1. **Served models:** the registry's slots, with health, fingerprint, dtype, placement, RAM/VRAM
   against budget, and the tenants using each.
2. **Spaces:** document count, size and state.
3. **Runs:** a cursor-paged list with status, cancel and rollback (Lane A's UI generalised).

The personal-scope model choice moves here as a tenant move. **The old "switch model" flow is
deleted**, so there is one path. The allow-list of models org admins may pick is edited here too.

**Org admin** (a new card in the org-admin settings, gated like `/org-admin/policy` by
`require_org_admin` plus a capability `search.model_choice`, refused under support access):
- current model;
- **language-mix suggestion** (Tier 2 of the #978 comment): "N % of your files are not English.
  The multilingual model scored X vs Y on MIRACL-es (Tier A)". The numbers come from committed
  baselines, never live;
- allow-listed choices;
- cost estimate;
- confirm;
- run status;
- rollback within retention.

**Endpoints** (thin handlers over `services/search/space_admin.py`, Pydantic response models, and
OpenAPI regenerated with the TS types in the route commit):
- `GET /api/search/spaces`, `GET /api/search/space-runs?cursor=`,
  `POST /api/search/space-runs/{uuid}/rollback|cancel` (`get_current_admin_user`);
- `GET|PUT /api/org-admin/search-model`, `GET /api/org-admin/search-model/language-mix`.

Done means the pages were **opened in a browser** (`DISPLAY=:11` or `~/bin/browser-tools/browse.js
--display=:13`) in light, dark and `ar` (RTL) before the lane reports.

### 10.11 Lanes for #978 Phase 2

| Lane | Branch | Owns | Model, effort | Depends on |
|---|---|---|---|---|
| **SM-A** registry, spaces, fingerprints, DB | `lane/sm-registry-spaces` | §10.3, §10.4, the D21 deletion, `chunk_index_topology.py` parameterised by space, `transcript_chunks_all`, the Alembic revision, `space_queries.py` | sonnet, high (opus review at merge) | Lane A, SE-B merged |
| **SM-B** per-tenant routing | `lane/sm-tenant-routing` | §10.7 | sonnet, high (opus review: isolation) | SM-A |
| **SM-C** tenant move runs | `lane/sm-tenant-move` | §10.5, the run-kind generalisation, retention and rollback, erasure residuals via `transcript_chunks_all` | sonnet, high (opus review) | SM-A; rebases on SM-B |
| **SM-D** serving topology | `lane/sm-serving` | §10.2, §10.6: compose slots, `--with-embeddings=<slots>` in `opentr.sh`, `.env.example` (advanced tier), `download-models.sh` per slot, the budget check, `/v1/models` discovery, `test_opentr_fresh_aux_isolation.py` | sonnet, medium | SE-C merged; L0-A per optimization plan §14.1 |
| **SM-E** admin UI | `lane/sm-admin-ui` | §10.10, docs (`docs-site/docs/configuration/neural-search-setup.md`, a new `docs-site/docs/operations/embedding-spaces.md`), the `rag-design-and-validation.md` rows | sonnet, medium | SM-B and SM-C APIs merged |

---

## 11. Interfaces with `ot-engine`

**Where embeddings run.**
- In v0.8.0: CPU TEI per model (steady state), with GPU TEI on an idle card for moves.
- Later: `ot-engine` may host the text models in its one CUDA context, with one weight copy each
  and cross-request batching, through the **same** contract. That is a deployment switch: add the
  engine URL to `SEARCH_EMBEDDING_REMOTE_URLS` and drop the TEI slot. It needs no app change. The
  revisit criteria from phase-1 §4 still hold:
  1. the extra CUDA context is the binding VRAM constraint;
  2. the engine gains BERT without losing its driver-only image after LN-E;
  3. contract plus parity pass.

**The contract, extended for multi-model** (TEI already satisfies the single-model subset):

| Endpoint | Single-model (TEI 1.10.1) | Multi-model server (`ot-engine`) |
|---|---|---|
| `GET /v1/models` | optional | **required**. `data[]` with `id` plus extension fields `revision`, `dimension`, `window_tokens`, `dtype`, `tokenizer_sha256`, `residency` (`pinned`/`lazy`), `space_type` |
| `GET /info` | model, revision, dtype, `max_input_length` **[verify field names on 1.10.1]** | optional |
| `POST /v1/embeddings` | `model` ignored or must match | `model` = the `id` from `/v1/models`. **404** for an unknown model. **503 + `Retry-After`** while a lazy model loads. **429 + `Retry-After`** on admission refusal (`RESOURCE_EXHAUSTED`). Input is already truncated by the client to `window_tokens`; the server must not truncate further |
| Priority | n/a (TEI ignores it) | header `X-OT-Priority: interactive \| bulk`. Query embeddings are `interactive`; index, move and rebuild batches are `bulk`. The header maps onto the engine's priority classes (live > interactive > bulk > backfill, optimization plan §3.5), so a tenant move never delays live ASR or interactive search |
| `/health`, `/metrics` | yes | yes. Per-model `ot_engine_model_*{model="<embedding-id>"}` metrics (optimization plan §3.11.3 table) |

**What the engine must expose for the budget check (§10.6).**
- `gpu.reserved_external_mb` and the profile name in `Admin.Capacity` and `/healthz`.
- The optimization plan's L1-K owns the config and its validation. **Request:** add
  `reserved_external_mb` to the `/healthz` JSON. This is a one-line contract item for L1-K's brief.

**Engine config when it hosts text models** (later; shape only): `[models.minilm-l6-v2]
residency = "pinned"`, `precision = "fp16"` only if M-SM0 shows fp16 ≥ 0.9999 parity (otherwise
fp32), `batching = { preferred_batch_sizes = [8, 32], max_queue_delay_us = 2000 }`. Any model with
assigned tenants is `pinned`, and the engine's eviction never evicts it. That mirrors the registry
rule.

**Admission:** the conformance test is `tests/integration/test_embedding_provider_contract.py`
(phase 1), parameterised by URL and **by model id**, plus the parity probe at cosine ≥ 0.9999 against
the live space. `ot-engine` is admitted per model, not wholesale.

**Not shared:** speaker voiceprint embeddings (audio, engine `Embed` RPC, the one `speakers_v5`
index) and their alias machinery. The chunk spaces never depend on the speaker plane. Each plan keeps
its own alias code, through the shared `opensearch_service/alias_swap.py` body builder (phase-1
§3.5).

---

## 12. Shared files and merge discipline (with phase 1 and the optimization plan)

| Files | Phase-2 lanes | Other lanes | Rule |
|---|---|---|---|
| `services/search/hybrid_search_service.py`, `collapse_bodies.py`, `collapsed_search.py` | SQ-Q, SQ-H, SQ-R, SQ-P, SM-B | SE-E-S2 | Waves serialise them: SQ-Q (W1), then SM-B, SQ-H, SQ-R (W2, merged in that order), then SQ-P (W3). Each rebases on the previous |
| `services/search/query_building.py` | SQ-Q, SQ-L, SQ-R | — | SQ-Q W1, then SQ-L, then SQ-R |
| `services/search/semantic_clause.py` | SQ-Q, SM-B | SE-B, SE-E-S2 | After SE-E-S2. SQ-Q adds the exclusion filter; SM-B changes the signature to take a `SpaceHandle` |
| `chunk_index_topology.py`, `chunk_rebuild.py`, the run table | SQ-M, SM-A, SM-C | SE-A | SE-A first. SQ-M (strategy) before SM-A (space parameter) before SM-C (`tenant_move`) |
| `core/embedding_models.py` | SM-A (new keys only) | LE-A, LE-E own any split | After LE-A (optimization plan §14.1) |
| `opentr.sh`, compose overlays, `download-models.sh`, `test_opentr_fresh_aux_isolation.py` | SM-D | L0-A, SE-C, L1-F, L4-I | After SE-C. Before L1-F if both are in flight; otherwise rebase |
| Alembic revisions | SM-A | SE-A (D7 table), LE-A, L1-H, … | Serial. `down_revision` is re-derived at merge |
| `frontend/src/lib/i18n/locales/*.json` | SQ-Q, SQ-F, SQ-S, SQ-H, SQ-L, SM-E | every UI lane | One UI lane merges at a time; `npm run check:i18n` after each |
| `erasure_receipt/stores_external.py` | SM-C | SE-A | After SE-A |

---

## 13. Sequencing and verification

### P-W0: coordinator measurement only, no code (after phase-1 Wave 2 is tagged)
Run on fresh stacks only (`./opentr.sh start dev --fresh sp0 --port-offset 100`), never on the
live data.
1. **Search-surface baselines.**
   - Inject QMSum, then `./opentr.sh bench rag --fresh sp0 --surface search --latency 200`.
   - Repeat for MIRACL-es, Mr. TyDi and CIRAL **once SQ-E merges** (the first P-W1 merge).
     Until then, QMSum only.
   - Commit `backend/tests/eval/baselines/search-surface-p0/` (Tier A only in `metrics.md`).
2. **M-SM0, the model matrix** (decides Q5, the fingerprint dtype rule and the §10.6 catalogue).
   - TEI 1.10.1 on CPU; then GPU 2 if `nvidia-smi` shows it idle, otherwise GPU 1 while no engine
     or worker runs. **Never GPU 0.** Do not overlap the optimization plan's M0 spike rows on
     GPU 2.
   - Models (all cosine-trained, licence checked at the model card):
     - `all-MiniLM-L6-v2` (control);
     - `paraphrase-multilingual-MiniLM-L12-v2`;
     - `LaBSE`;
     - `intfloat/multilingual-e5-small` (needs `query: `/`passage: ` prefixes; check TEI's prompt
       support on 1.10.1, otherwise the client adds them and the prefix is part of the spec);
     - `BAAI/bge-m3` (dense only; 1024-d, heavy; for the 48 GB row only).
   - Per model:
     - QMSum (English) and MIRACL-es, Mr. TyDi and CIRAL search-surface quality;
     - docs/s on CPU and GPU;
     - RAM and VRAM (`nvidia-smi` delta and TEI `/metrics`);
     - fp16 against fp32 parity cosine.
   - Results go into the catalogue keys and `docs/rag-results/` (Tier A rows only).
3. **Latency at scale.** Run the 10k-file synthetic profile and record the SLO candidates (§9.3).

### P-W1: coding (lanes in their own worktrees; light checks only)
SQ-E, SQ-M, SQ-Q, SQ-F, SM-A, SM-D.

**Merge order:** SQ-E, SM-A (Alembic), SQ-M, SQ-Q, SQ-F, SM-D.

**Sweep (one, on the merged tree):**
- `scripts/safe-precommit.sh run --all-files` and `--hook-stage pre-push`;
- `./scripts/run-integration-tests.sh`;
- the pending integration tests of these lanes;
- a **copy-mode rebuild** demonstration on the QMSum fresh stack (§5.7);
- `--gate-against search-surface-p0` (plus the SLO mode in report-only);
- commit `search-surface-p1`. Green → tag `v0.8.0-search-p1`.

### P-W2: coding
SQ-H, SQ-S, SQ-L, SQ-R (arms code), SM-B, SM-C.

**Merge order:** SM-B, SM-C, SQ-L, SQ-S, SQ-H, SQ-R.

**Sweep:**
- as P-W1, plus the two-tenant and move suites;
- one QMSum-tenant **move** on CPU TEI and on GPU TEI (an idle card), reporting the cost model;
- the move-equals-fresh-build quality check (§10.8);
- the SQ-R arms on fresh stacks (each a separate fresh project; run sequentially, never in
  parallel, per the global wave rule);
- `--gate-against search-surface-p1`;
- commit `search-surface-p2`. Green → tag.

### P-W3: coding
SQ-P, SM-E, and SQ-R's winning defaults (a one-commit lane run by SQ-R's worktree again, or folded
into SQ-P).

**Merge order:** SQ-R defaults, SQ-P, SM-E.

**Sweep:**
- full, plus **the SLO mode becomes blocking**;
- e2e for search (`./scripts/e2e/run-e2e.sh`, including the new show-all and syntax smoke);
- browser checks of every new UI in light, dark and `ar`;
- Tier A results published in the PR and `docs/rag-results/rag-evaluation-record.md`.

Then the phase-exit **opus review of the whole test and CI pipeline**, per the global rule:
duplicate runs, rebuilds and waits.

**Results publication:** Tier A rows only (QMSum, MIRACL, Mr. TyDi, CIRAL, MLDR). Tier B
(MeetingBank, ELITR, xlsum) stays in `.claude/work/`.

**Docs at merge:**
- `services/search/CLAUDE.md`: spaces, routing, the rewrite alias, the did-you-mean side channel,
  facets semantics;
- `notes/reindex-and-model-switch.md`: tenant moves and copy mode;
- `notes/embedding-models.md`: the M-SM0 table;
- `chat/CLAUDE.md`: per-tenant languages and the cache key;
- `docs-site` configuration and operations pages.

---

## 14. Lane summary

| Lane | Wave | Model / effort | Size |
|---|---|---|---|
| SQ-E eval and gate extensions | P-W1 | sonnet / medium | M |
| SQ-M mapping bundle and copy rebuild | P-W1 | sonnet / high | M |
| SQ-Q query syntax | P-W1 | sonnet / medium | M |
| SQ-F facets | P-W1 | sonnet / medium | M |
| SM-A registry, spaces, DB | P-W1 | sonnet / high | L |
| SM-D serving topology | P-W1 | sonnet / medium | M |
| SQ-H highlights, grouping, in-file parity | P-W2 | sonnet / high | M |
| SQ-S assistance | P-W2 | sonnet / medium | M |
| SQ-L multilingual and synonyms | P-W2 | sonnet / high | M |
| SQ-R relevance arms | P-W2 (+ defaults in P-W3) | sonnet / high | M |
| SM-B tenant routing | P-W2 | sonnet / high | L |
| SM-C tenant move | P-W2 | sonnet / high | L |
| SQ-P speed, limits, SLOs | P-W3 | opus / high | M |
| SM-E admin UI | P-W3 | sonnet / medium | M |

**Lane rules** (as in phase 1 and the global rules):
- One worktree per lane under `<repo>/.claude/worktrees/<name>`.
- Commit per concern with hooks on. Never `--no-verify`, never push or merge.
- Run only `scripts/lane-check.sh`, `scripts/safe-precommit.sh run --files <touched>` and the
  targeted unit tests.
- **No stack, no OpenSearch, no GPU in a lane.** Integration tests are listed as "pending wave run".
- Each brief cites the §0 pages for its packages.
- Each lane writes its tests first and states in its report how each one failed before the fix.

---

## 15. Owner questions (each with a recommendation)

| # | Question | Recommendation |
|---|---|---|
| Q1 | Per-user model selection? | **No separate per-user axis.** A user gets the model of their active tenant (the organization, or the personal scope). Per-user breaks search over files shared in the personal scope (§10.1) |
| Q2 | Who may change an organization's model? | The platform admin publishes an allow-list. Org admins choose from it, with the `search.model_choice` capability. One move runs at a time per instance (queued), because moves are expensive |
| Q3 | Build Tier 3 (per-language fan-out within a tenant)? | **No.** Record the gate (§10.9). The issue itself says not to build it speculatively |
| Q4 | Multi-model only with the `remote` (TEI/engine) provider? | **Yes.** The `opensearch` provider stays single-space. D21 removes the in-process adapter |
| Q5 | Change the default model after M-SM0? | Only if the multilingual candidate's QMSum (English) nDCG@10 delta has a CI containing 0 **and** its CPU docs/s keeps indexing ahead of the steady-state upload rate. Otherwise the default stays `all-MiniLM-L6-v2` and multilingual organizations opt in |
| Q6 | Absolute SLOs | Adopt the §9.3 table after P-W0 measures it; report-only in P-W1 and P-W2, blocking in P-W3 |
| Q7 | Recent and popular searches | Recent: `localStorage` only, opt-out. Popular: **not built** (tenant leak, personal data in query text) |
| Q8 | Synonyms | Instance-wide admin list, off by default, gated on a synthetic synonym class and no QMSum regression. No per-tenant synonyms (an analyzer cannot do it) |
| Q9 | Syntax-path default operator and `OR` | AND by default; only uppercase `OR` is an operator |
| Q10 | Facet count semantics | Keyword matches only, labelled as such (unchanged from phase-1 D10) |
| Q11 | Recency boost | Built and measured, **off by default**. Turn it on only with a measured synthetic win and no QMSum regression |
| Q12 | Reachable-files cap | Raise `SEARCH_MAX_OVERFETCH` to the largest value within SLO, and **state** the cap in the UI instead of hiding it. Web engines cap too |
| Q13 | Rollback retention and disk for tenant moves | Same as Lane A's D7: 168 h, refused below the disk watermark, automatic flip after verify, rollback in the UI |
| Q14 | GPU for embedding serving | CPU TEI for steady state on 12 GB. GPU TEI only for moves and rebuilds on an idle GPU 2 or idle GPU 1, declared in `reserved_external_mb`. Never GPU 0. Revisit engine-hosted models after the optimization plan's G-gates |
| Q15 | `ot-engine` contract additions (`/v1/models` extension fields, `X-OT-Priority`, `reserved_external_mb` in `/healthz`) | Add them to L1-K's and the embed lane's briefs now (cheap), even though engine-hosted text models come later |

---

## 16. Standards checklist (which apply, and how each is checked)

| Standard | Where it applies | How it is checked |
|---|---|---|
| SQL only in the repository layer | SM-A `space_queries.py`; SQ-F collection names via `collection_queries.py` | Review question, plus an `rg` check in the lane report that no `select(`/`text(` appears outside `*_queries.py` in touched files |
| Integer keys inside, UUIDs outside | `search_embedding_space`, `search_tenant_space`, the run table; endpoints take `uuid` | Schema review; API tests address runs by `uuid` |
| Index plus query-plan test per query | every repository query, including `language_mix` | `EXPLAIN` tests in the `test_gallery_held_query_shape.py` pattern |
| Cursor paging, never `OFFSET` | `space-runs` list; in-file show-all (PIT + `search_after`) | Unit tests on cursor encode and decode; a tampered cursor gives 400; review |
| Thin handlers, long work to a queue | moves, rebuilds, `_reindex` and polling all run in Celery; handlers start them and report | Review; tests call the service functions directly |
| Timeouts and bounds | provider timeouts (phase 1), semantic-highlight budget, PIT `keep_alive`, at most 3 spaces, at most 2,000 synonym rules, did-you-mean only below the threshold, 200 sentences per page | Unit tests assert the configured values |
| Contract generated from code; frontend types from the contract | every new endpoint | `generate-openapi.py --check` and the `api-types-current` hook in the route commit |
| Tests that can fail | every test listed | Red-first evidence in each lane report; `python3 scripts/audit-tests.py backend/tests` and `npm run test:audit` with no new offenders |
| One implementation | `_parse_query_operators` deleted; `get_available_filters` deleted or kept with a reason; the derived fields live only in the ingest pipeline; `text-embeddings-next` becomes slot `b`; the old model-switch flow and `settings_service.get_search_embedding_model` deleted; the D21 local adapter deleted | `dead-code-audit` skill at each lane's end; review |
| No hand-rolling | `simple_query_string`, `search_as_you_type`, phrase suggester + `collate`, language analyzers, `synonym_graph`, `final_pipeline`, `_reindex`, PIT, `pagination_depth`, TEI, urllib3 `Retry`, `pytrec_eval` | Each PR cites its §0 pages; custom code is justified where no documented feature fits (routing, moves, the semantic highlighter) |
| Cosine trap | semantic highlighting computes cosine in the app from vectors, never from `_score`; no `min_score` writes | `test_cosine_conversion_discipline.py` stays green; review |
| Tenant isolation | facets, suggestions, did-you-mean, spaces, moves | The two-tenant integration tests (§4.5, §6.5, §10.8), each watched red by removing the tenant clause |
| Unredacted text egress | the provider egress guard (phase 1) covers semantic highlighting and tenant moves | Phase-1 `test_embedding_egress_guard.py`, plus a unit test that the highlighter uses the tenant's provider |
| i18n, light and dark, browser check | SQ-Q, SQ-F, SQ-S, SQ-H, SQ-L, SM-E | `npm run check:i18n`, `npm run check`, `npm run build`, vitest; browser screenshots in light, dark and `ar` in each UI lane report |
| Shell and Docker | SM-D `opentr.sh` and compose | shellcheck hook, `test_opentr_fresh_aux_isolation.py`, digests pinned, non-root TEI (as SE-C), Trivy in the wave |
| Code size and cohesion | new modules are small and single-purpose; `hybrid_search_service.py` (542 lines) gains no new concern, since routing lives in `space_routing.py` | The file-size and complexity guards (`scripts/guards/`) |
| Measured, not assumed | every slice | The E-S1 gate on Tier A corpora, the SLO mode, M-SM0, and the move-equals-fresh check |
