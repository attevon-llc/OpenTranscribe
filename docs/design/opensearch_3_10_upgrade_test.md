# OpenSearch 3.4.0 to 3.10.1: wave test plan

Run once, on the merged tree, in the wave sweep. No lane ran any stack. Everything runs on
`--fresh` stacks; the live dev data is never touched.

## What changed (and what each leg proves)

Sources read: OpenSearch breaking-changes page (only 3.10.0 ML Commons connector address
validation is listed after 3.0), release notes 3.5.0 to 3.10.0 and 3.10.1, rolling-upgrade page
(nodes cannot be downgraded), opensearch-py `COMPATIBILITY.md` (3.x client supports 3.x servers;
the pinned `opensearch-py==3.2.0` is the latest release, so no client bump).

Release-note items that touch what this app calls, and the leg that proves each:

| Item | Version | Leg |
|---|---|---|
| Hybrid + collapse fixes (RRF score, `array_index_out_of_bound_exception`, collapse ranking) | 3.5, 3.6 | B3 |
| Hybrid nested in `function_score`/`constant_score`/`script_score` blocked | 3.6 | B3 (we nest none) |
| Hybrid with `dfs_query_then_fetch` blocked | 3.8 | B3 (we never set `search_type`) |
| `score-ranker-processor` rejects unsupported combination techniques at pipeline creation | 3.9 | B2 (RRF pipeline creates; the `arithmetic_mean` default belongs to `normalization-processor`) |
| Hybrid sort by `_score` ascending or twice is rejected | 3.10 | B3 (we sort `_score` desc once) |
| Fusion mode for hybrid on by default (`plugins.neural_search.hybrid.fusion.enabled`); pipeline mode unchanged | 3.10 | B3 |
| Cosine radial exact-search score conversion fixed (filtered `min_score`) | 3.6 | B4 |
| Lucene 10.3 to 10.6, new k-NN codecs | 3.5 to 3.10 | C |
| ML Commons: link-local/metadata connector addresses always refused | 3.10 | none (no connectors registered) |
| Security plugin default role-mapping removal | 3.8 | none (`DISABLE_SECURITY_PLUGIN=true`) |

The existing rule "do NOT add `aggs` to the collapsed hybrid body" stays. 3.5 fixed one
`array_index_out_of_bound_exception` path, but nothing in the notes says the cardinality
aggs + hybrid + collapse + RRF combination is fixed. Treat it as a measurement for a later
change, not part of this upgrade.

## Leg A: fresh stack on 3.10.1

```bash
./opentr.sh start dev --fresh os310 --port-offset 200
docker exec otfresh-os310-opensearch curl -s localhost:9200 | rg '"number"'   # expect 3.10.1
```

Seed with `--seed-benchmark` (or the e2e seed corpus), then check:

1. A1 Cluster health green; `_cat/plugins` lists `opensearch-knn`, `opensearch-ml`,
   `opensearch-neural-search`.
2. A2 Startup bootstrap: backend log shows the model registered and deployed, ingest and search
   pipelines present (`_ingest/pipeline`, `_search/pipeline`).
3. A3 `python scripts/guards/verify-embedding-models.py` against the stack: default model registers,
   deploys and returns 384 dimensions from a real prediction at the shipped heap. Compare with
   the 3.4.0 floors recorded in `docker-compose.yml`; a changed floor is a finding.
4. A4 Offline registration path (`file://` from `/ml-models`) still works with
   `allow_registering_model_via_local_file=true`.

## Leg B: behavior on 3.10.1 (same stack)

- B1 Keyword search: `pytest backend/tests/integration/test_keyword_search_latency_opensearch.py -m integration`
  (against a throwaway cluster, see its docstring) and
  `test_search_completeness_opensearch.py`.
- B2 Pipelines: recreating the RRF search pipeline (`SEARCH_FUSION_STRATEGY=rrf`) and the
  `normalization` strategy both succeed; the drift check in `ensure_search_pipeline_exists` reports
  no mismatch on a second boot.
- B3 Neural and hybrid search through the API: a query that matches by meaning only returns the
  file (neural leg works), a hybrid page returns the expected collapsed groups with highlights, a
  non-relevance sort uses the two-phase path, and deep pages neither repeat nor drop files
  (`test_search_completeness_opensearch.py`).
- B4 Speaker kNN: `test_knn_probe_live.py`, `test_voiceprint_erasure_opensearch.py`,
  `test_privacy_real_opensearch.py`; and the conversion trap: a speaker match for a known pair
  returns `raw_cosine = 2 * _score - 1` equal (within 1e-3) to the cosine computed in numpy, and
  the one `min_score` write (`similarity_service`) still admits only matches at or above the
  requested raw cosine, with and without an availability filter.
- B5 Reindex: Settings > Data & Storage > Search & Indexing > Reindex, or
  `POST /api/search/reindex`. Chunk counts per file match Postgres afterwards; digest and summary
  planes are present (`test_digest_plane_opensearch.py`, `test_summary_plane_opensearch.py`).
- B6 Backend integration set that needs OpenSearch (the `*_opensearch.py` files in
  `backend/tests/integration`) runs once here, not per leg.

## Leg C: in-place upgrade of a copy of 3.4.0 data

Never the live data volume or bind path. Build the 3.4.0 data from a throwaway 3.4.0 stack.

1. Create a worktree at the commit before the image bump (`git worktree add
   .claude/worktrees/os34 <integration commit before this change>`) and start
   `./opentr.sh start dev --fresh os34 --port-offset 300 --seed-benchmark`. Wait for transcripts
   to index; record: `GET _cat/indices?v`, doc counts of `transcript_chunks` and `speakers_v4`
   (or `speakers_v3`), the active model id (`search.opensearch_model_id`), and the response of
   three fixed search queries and one speaker match (keep the JSON).
2. Take the voiceprint export (`./opentr.sh backup --fresh os34`) and, optionally, an OpenSearch
   snapshot; these are the rollback.
3. `./opentr.sh stop --fresh os34` (volumes are kept).
4. From the branch that contains this change, start the same name:
   `./opentr.sh start dev --fresh os34 --port-offset 300`. The named volumes carry the 3.4.0 data
   into the 3.10.1 container.
5. Verify, in order, and stop at the first failure (capture `docker logs` and `_cluster/health`,
   `_cat/shards`, `_cat/plugins`, `GET _ml/models/_search` first):
   - node starts, version 3.10.1, health green, no red or unassigned shards;
   - doc counts equal the step 1 numbers;
   - the model is still deployed and the ingest/search pipelines exist (bootstrap does not
     recreate them unless drifted); a new transcript embeds (neural leg of leg B3);
   - the three recorded searches return the same files in the same order (RRF ranks may differ in
     score values, not in set membership; investigate any set difference);
   - speaker match for the recorded pair returns the same raw cosine within 1e-3;
   - a reindex (leg B5) completes and counts still match.
6. Rollback proof (optional, once): confirm a 3.4.0 container refuses the upgraded volume, which
   is the documented no-downgrade behavior the upgrade note warns about.
7. `./opentr.sh fresh-destroy os34 --yes` and `fresh-destroy os310 --yes` when done; remove the
   `os34` worktree.

## Pass criteria

Legs A and B green; leg C steps 5 all hold on the copied volume. Any difference in the
recorded searches or the speaker cosine blocks the bump and goes back to this lane as code.
