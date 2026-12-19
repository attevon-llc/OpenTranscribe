---
title: "Chat settings for administrators"
description: "Chat settings for administrators"
---

![/settings > Chat: Chat settings and reranking](/img/screenshots/settings/admin-chat-settings.png)

Part of [AI Chat (RAG)](./rag-chat.md).

## Administration

**Settings, Chat, Advanced features** is administrator-only (enforced server-side) and applies to the
next message with no restart:

| Setting | Effect |
|---|---|
| Candidate excerpts | How many passages are retrieved before reranking |
| Excerpts per answer | How many reach the model |
| Max excerpts per recording | Stops one long recording dominating a multi-file conversation |
| Rerank excerpts | A CPU cross-encoder that re-scores passages; adds latency and about 350 to 500 MB of memory on first use |
| Rewrite follow-up questions | Expands pronouns and references before searching |
| Retrieval cache | Short-lived reuse of identical searches |
| Messages per hour / concurrent replies | Per-user abuse controls |
| Delete conversations after | Optional retention window (0 keeps them indefinitely) |

Users can lower **Excerpts per answer** and turn **Rerank excerpts** off for their own chats in
Settings, Chat; both are ceilings, never overrides of what you allow. Query trace availability is a
setting in the same tab.

**Reranking.** Rerank excerpts is off by default (a value an administrator saved is kept), and uses `cross-encoder/ms-marco-MiniLM-L6-v2`,
scored by the engine (`Text.Rerank`, the engine's `rerank-en` model set). When the engine cannot
rerank, chat keeps retrieval order, logs a warning per turn, and the API logs an error at startup
while reranking is on. The project's retrieval evaluation is mixed: giving the reranker more
candidates to promote made ranking quality (nDCG@10) steadily worse, while the larger -20.6% / -32.7%
drop against a no-rerank run also includes diversity sampling, which trades rank for per-recording
coverage. Answer quality was not measured. Details are in
[RAG evaluation](../developer-guide/rag-evaluation.md); judge the setting against your own corpus.
