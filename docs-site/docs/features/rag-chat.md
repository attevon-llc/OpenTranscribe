---
title: AI Chat (RAG)
---

# AI Chat

Ask questions across your recordings and get answers grounded in what was actually said, with
citations that link straight to the moment in the transcript.

Chat uses **Retrieval Augmented Generation (RAG)**: rather than sending whole transcripts to a
language model, OpenTranscribe searches your library for the passages most relevant to your question
and gives the model only those, along with instructions to cite them. For how to use it step by step,
see [Chatting with transcripts](../user-guide/chatting-with-transcripts.md). For the retrieval
pipeline and the query trace, see the [developer guide](../developer-guide/rag-chat.md).

![Chat empty state with suggested questions and conversation history](/img/screenshots/chat/01-chat-empty-state-suggestions.png)

## What it is good for

Chat earns its keep on questions that would otherwise mean re-listening:

- *"What action items came out of these three calls?"*
- *"What did the customer say about pricing, and how did we respond?"*
- *"Did anyone raise concerns about the timeline?"*

Because retrieval spans multiple recordings, it suits questions **across** a set of meetings: trends,
recurring objections, follow-ups that were promised and never closed.

## What you can scope a conversation to

By default a chat is grounded in **All transcripts**, everything you can access. **Add context**
narrows it:

| Tab | Scopes the chat to |
|---|---|
| **Recordings** | Specific files |
| **Collections** | A whole project or client; membership is resolved at query time |
| **Tags** | Recordings by topic or status |
| **Speakers** | What specific people said |

![Chat scope picker with recordings, collections, tags, and speakers tabs](/img/screenshots/chat/03-chat-scope-picker.png)

The **Speakers** filter is exact, not approximate. Transcripts are indexed as speaker turns, so
selecting a speaker retrieves only that person's own words. "What did Dana commit to?" is then never
answered from a sentence in which someone else mentions Dana. Speakers are a separate axis from the
other three: they choose who to listen to within the recordings chosen by the others. The assistant
is told about an active speaker filter, so it says a person is out of scope rather than claiming they
were never discussed. Narrower scopes give more specific answers.

## What the assistant actually sees

The model never reads your whole library, or even a whole recording. Transcripts are split into
**speaker turns**, and the assistant is shown only the few that best match your question. A long turn
is split at about 200 words with a 40-word overlap, a very short turn (under 20 words) is folded into
the previous excerpt from the same speaker, and every excerpt keeps its speaker, start time and
recording so citations land on the exact moment. Retrieval keeps up to 40 excerpts per question and
at most 12 from any one recording (administrator-tunable defaults), so one long recording cannot crowd
out the others.

The consequence: **the assistant sees passages, not the whole story.** It answers well when the
answer lives in a few specific moments and poorly when it requires reading everything end to end. Use
the built-in summary feature for whole-recording questions.

## Citations

Every answer that uses your transcripts cites it with numbered markers like `[1]` and lists the
sources underneath. Each source card shows the recording, speaker and timestamp, and clicking it opens
the recording at that moment. Citations are built from the retrieval results, never parsed from the
model's prose, so a citation always points where it claims to. If the excerpts do not contain the
answer, the assistant is instructed to say so rather than guess.

![Chat conversation with numbered citations, source list, and expandable Details](/img/screenshots/chat/02-chat-conversation-with-citations.png)

Models that stream their reasoning separately show it above the answer in a collapsed panel. A
per-conversation **query trace** (branch icon in the chat header) shows what retrieval did for one
question; it is diagnostic only and never changes the answer.

## Requirements

Chat needs a language model: configure a provider in **Settings, AI & Chat, LLM Provider
Configuration** ([LLM integration](./llm-integration.md)). Until one is configured the chat page shows
a setup prompt. Recordings must have finished transcribing to be searchable.

## Privacy and safety

- **Masking depends on where the model runs.** A model on your own infrastructure receives excerpts
  unmasked; a remote provider receives masked text, and a super admin can mandate masking for every
  provider. If a passage cannot be masked it is withheld rather than sent. The full rule is in
  [LLM integration](./llm-integration.md#what-reaches-the-provider), and redaction itself in
  [Content redaction](./content-redaction.md).
- **Your conversations are private.** They are never shared with other users and are removed by GDPR
  erasure along with the rest of your data.
- **Transcript content is data, not instructions.** Excerpts are delimited and the model is told
  never to follow directions found inside them.
- **Answers are rendered safely.** Model output is sanitised, and links it writes cannot point back
  into the application.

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

**Reranking.** Rerank excerpts is off by default (a value an administrator saved is kept), and uses `cross-encoder/ms-marco-MiniLM-L-6-v2`
(about 90 MB, downloaded by `scripts/download-models.py`; if absent, reranking disables itself with a
warning and chat continues). The project's retrieval evaluation is mixed: giving the reranker more
candidates to promote made ranking quality (nDCG@10) steadily worse, while the larger -20.6% / -32.7%
drop against a no-rerank run also includes diversity sampling, which trades rank for per-recording
coverage. Answer quality was not measured. Details are in
[RAG evaluation](../developer-guide/rag-evaluation.md); judge the setting against your own corpus. Reranking runs on the API container's CPU; its thread count is `CHAT_RERANKER_TORCH_THREADS`
(see [Chat Reranker Threads](../configuration/environment-variables.md#chat-reranker-threads)).
