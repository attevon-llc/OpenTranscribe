---
title: "Neural search troubleshooting"
description: "Fix neural search problems in OpenTranscribe: models not discovered, embedding errors, slow search, memory pressure, stuck reindexing and files left text-only after an outage."
---

![/settings > Data & Storage > Search & Indexing: Health, model chips, re-index and repair](/img/screenshots/settings/admin-search-indexing.png)

Part of [OpenSearch neural search setup](./neural-search-setup.md).


## Models Not Discovered

**Symptoms**: The model list on the Search & Indexing tab is empty, or **Served models** shows "No embedding model is served"

**Causes**:
- OpenSearch not running
- The engine not ready (default provider), or no model deployed in ML Commons (legacy `opensearch` provider)
- Network connectivity issue

**Solutions**:
1. Verify OpenSearch is running:
   ```bash
   ./opentr.sh status | grep opensearch
   ```

2. Check the engine, then (legacy `opensearch` provider only) ML Commons:
   ```bash
   ./opentr.sh engine healthcheck --ready
   ```

   ```bash
   curl -s http://localhost:5180/_plugins/_ml/models | jq .
   ```

3. Check backend logs:
   ```bash
   ./opentr.sh logs backend | grep -i "neural\|embedding"
   ```

4. Restart backend:
   ```bash
   ./opentr.sh restart-backend
   ```

## Embedding Generation Errors

**Symptoms**: Status shows "Error generating embeddings" or "Model failed to load"

**Error Messages & Solutions:**

| Error | Cause | Solution |
|-------|-------|----------|
| "Out of memory" / "Allocation failure" | Too little OpenSearch JVM heap for the model | Raise `OPENSEARCH_JAVA_OPTS` (Xms = Xmx) or pick a smaller model |
| "Model not found" / "not downloaded" | Model registration failed | Register and deploy it again (`POST /api/search/models/neural/{model}/register`, then `/deploy`) |
| "Timeout exceeded" | Model too slow | Use a faster model or lower `SEARCH_NEURAL_BATCH_SIZE` |

**Debugging Steps**:
1. Check OpenSearch logs:
   ```bash
   ./opentr.sh logs opensearch | grep -i error
   ```

2. Monitor CPU and memory (the embedding model does not use the GPU):
   ```bash
   docker stats opentranscribe-opensearch
   ```

3. Check the model status on Settings, Data & Storage, Search & Indexing: a banner explains a degraded model and its last error.

## Search Performance Problems

**Symptoms**: Search queries are slow or timing out

**Possible Causes & Solutions:**

| Symptom | Cause | Solution |
|---------|-------|----------|
| Slow hybrid search | Large index + heavy load | Check OpenSearch CPU and heap |
| Slow semantic search | Model too large | Move to a smaller model (all-MiniLM) |
| Timeout errors | Long request queue | Check OpenSearch load and the backend logs |
| High memory usage | Index too large | Raise the OpenSearch heap, consider archiving |

**Optimization Steps**:
1. Check index size:
   ```bash
   curl -s http://localhost:5180/_cat/indices?v | grep transcript
   ```

2. Compare **Exact** (keyword) and **Smart** (hybrid) mode on the same query to see which leg is slow.

## Memory Issues

**Symptoms**: "Out of memory", "Allocation failure", or crashes

**Quick Fixes**:
1. Reduce the embedding batch size in `.env`:
   ```bash
   SEARCH_NEURAL_BATCH_SIZE=2   # default 5
   ```

2. Move to a smaller model such as `all-MiniLM-L6-v2` (see [Choose an embedding model](./neural-search-setup.md#step-3-choose-an-embedding-model))

3. Give OpenSearch more heap (Xms must equal Xmx) in `.env`:
   ```bash
   OPENSEARCH_JAVA_OPTS=-Xms4g -Xmx4g
   ```

## Reindexing Stuck

**Symptoms**: Reindex status shows "In Progress" for hours

**Solutions**:
1. Check background task queue: open `http://localhost:5175/flower`

2. Check container resources:
   ```bash
   docker stats opentranscribe-opensearch
   ```

3. Cancel (if needed): click **Stop** on the Search & Indexing tab (`POST /api/search/reindex/stop`)

4. Restart OpenSearch (`opentr.sh` has no single-service restart for OpenSearch, so this
   restarts everything):
   ```bash
   ./opentr.sh restart-all
   ```

## Recovering text-only files from a neural search outage

If the neural search backend is briefly unavailable (a slow or cold OpenSearch ML boot), files
transcribed during that window are indexed as full-text only — they have no embedding vector and
are excluded from neural/hybrid search until re-embedded.

**The bootstrap itself self-heals automatically.** A background task retries neural search
availability on a backoff, so new uploads resume getting embeddings again without any admin
action once the backend recovers.

**Files already indexed during the outage need one manual step.** They don't get an embedding
added later on their own. To recover them:

1. Go to **Settings** → **Data & Storage** → **Search & Indexing**
2. If any files were left text-only, a banner reports the affected file count (separate from the
   "neural search degraded" bootstrap banner — a file can be stuck here even after the backend
   itself has fully recovered)
3. Click **Re-embed Degraded Files**
4. Confirm in the dialog, which shows the file and user counts affected
5. Progress reports through the same reindex notification as **Re-index All Transcripts**

:::note[Several organizations]
The re-embed covers every tenant's files, so on a deployment that hosts several organizations it
needs a super admin, and any other administrator's preview counts only the files listed to them.
A single-tenant deployment lets every administrator run it.
:::

:::note[Large Backlogs]
The preview can be truncated on very large backlogs. If the banner says so after a re-embed
completes, run **Re-embed Degraded Files** again to catch the remaining files.
