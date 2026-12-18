# The chat reranker (RF-R2, v0.8.0)

Read before touching `reranker.py` or `reranker_probe.py`.

**The model runs in the engine.** `reranker.rerank` sends `(query, passage)` pairs to the
engine's `Text.Rerank` through `engine_client.text.rerank`, at the interactive admission class.
The engine serves `rerank-en` (`cross-encoder/ms-marco-MiniLM-L6-v2`) and, opt-in,
`rerank-multi` (`BAAI/bge-reranker-v2-m3`); the model id the backend sends is the repository of
the set (`engine/models/manifest.toml`), which is why `C.CHAT_RERANKER_MODEL` is spelled
`L6`, not the old `L-6` alias.

- **Bounds are the engine's.** At most 64 passages per call (`text.MAX_TEXTS`; a larger head is
  sent in several calls with the same query) and 2,000 code points per text. The engine answers a
  longer text with INVALID_ARGUMENT instead of truncating, so `reranker._cut` cuts the query and
  every passage first. The cross-encoder reads 512 tokens, so the cut never removes text the model
  would have seen.
- **The degrade is "no rerank", never a substitute.** No engine, an engine that does not serve
  `text.rerank` or the model (`TextUnavailableError`), or a failed call (`EngineError`) leaves the
  pool in retrieval order with its retrieval scores, and logs a WARNING per turn. Nothing scores
  in this process.
- **The startup probe replaced the warm-up.** With reranking on, `reranker_probe.start_reranker_probe`
  asks `AdminService.Capacity` once on a daemon thread and logs an ERROR naming what is missing. It never
  blocks startup and never raises.
- **The language rule is unchanged.** A predominantly non-English head is skipped unless
  `multilingual_enabled`, then scored with the multilingual model (#453/ML1).

What went away with the in-process `CrossEncoder`: the cold-load warm-up (#1269, measured
9.9-12.3 s), the torch thread cap `CHAT_RERANKER_TORCH_THREADS` and its scoring pool (#1270), the
`chat.rag.rerank_warmup_enabled` row, the `/system/stats` `chat_reranker_threads` row and the
`reranker` model-download group. Score parity with the Python model is the engine's oracle
(`scripts/bench/model_parity/oracle_rerank.py`); the live check is
`tests/integration/test_reranker_engine_live.py`.
