---
title: Usage Tracking
---

See how many tokens your AI features are consuming, broken down by model, with an
estimated cost.

This is available in **every** edition. If you run OpenTranscribe yourself and pay
an OpenAI, Anthropic or AWS bill, you have exactly the same question a hosted
customer does: where did it go?

## What is recorded

![/settings > AI usage: Usage cards and Spend per user](/img/screenshots/settings/settings-ai-usage.png)

Every LLM-backed run records its token usage, not only chat. Chat writes one event per assistant
message (`chat.tokens`); the background features write one event per task run:

| Feature | Event type |
|---|---|
| Chat | `chat.tokens` |
| Summarization | `summary.tokens` |
| Topic and tag suggestions | `topics.tokens` |
| Speaker identification suggestions | `speaker_id.tokens` |
| LLM redaction detector | `redaction.tokens` |

Events hold counts and identifiers only, **never message content or transcript text**: the total, the
prompt and completion split, cache read and write tokens (tracked separately, see below), provider and
model, and for chat the number of retrieved excerpts and whether the answer was grounded in your
transcripts. The owner and organization come from the file the run worked on.

Events are written **one row per attempt**. A retry that spends tokens gets its own row, because
those tokens are real cost; a redelivery of the same attempt does not add a second one, and a run
that fails after spending tokens still records what it spent. When a provider reports no usage, the
prompt and reply are estimated at about four characters per token and the event is flagged as
estimated. A failure to record usage is logged and never fails the task.

:::note[Usage history outlives conversations]
Usage records are stored separately from conversations on purpose. If you enable
chat retention, deleting old conversations does **not** erase your usage history —
which would otherwise destroy your own accounting the moment you turned retention
on.
:::

## Reading your usage

```text
GET /api/usage/me?days=30          # totals + per-model breakdown
GET /api/usage/me/daily?days=30    # daily series, for charting
```

`days` accepts 1–365 and defaults to 30.

The summary returns totals plus breakdowns `by_model`, `by_feature` and `by_event_type`, including
how many chat messages were grounded in your transcripts versus answered without context.

## About the cost figures

**Costs are estimates, and they are labelled as such.** They come from a rate
table that a vendor can change at any time, and they ignore any negotiated
discount. The response includes `rates_verified_on` so you can see how fresh the
table is.

Three states are deliberately distinguished, because collapsing them would be
misleading:

| State | Meaning |
|---|---|
| **A cost** | The model has a known rate |
| **Free** | A local runtime (Ollama, vLLM) — you already paid for the hardware |
| **Unpriced** | No known rate; tokens are reported, cost is left blank |

When any model in the window is unpriced, the response sets `cost_incomplete` so a
total is never presented as complete when it isn't. A confident `$0.00` is a worse
answer than an honest blank.

:::note[Amazon Bedrock reports tokens only]
Bedrock is operated by AWS with its own rate card, separate from Anthropic's
first-party pricing. Estimating Bedrock spend from Anthropic's published rates
would produce a confidently wrong number, so OpenTranscribe reports Bedrock usage
in tokens and leaves the cost blank. See
[AWS Bedrock pricing](https://aws.amazon.com/bedrock/pricing/).
:::

### Prompt-cache tokens

Cache reads and writes are tracked and priced **separately** from ordinary input
tokens, because they don't cost the same: a cache read bills far below the
uncached input rate, and a cache write bills above it. Folding either into the
input count would misprice every cache-enabled deployment — in opposite
directions.

## What drives chat cost

The number that surprises people is the **retrieved context**, not the question: a chat message
sends the retrieved excerpts plus recent history, so a five-word question can still carry thousands
of input tokens. Scoping a chat tightly, starting a new chat when the topic changes and lowering
**Excerpts per answer** in **Settings, Chat** all reduce it. See
[Chatting with transcripts](../user-guide/chatting-with-transcripts.md) and
[AI Chat](./chat-settings.md#administration).

## Limits

Administrators can cap per-user messages per hour and concurrent replies in
**Settings → Chat → Advanced features**. These bound request *volume*. Daily (per user) and monthly
(per instance) token limits are described in
[AI summarization](../user-guide/ai-summarization.md).

## Spend per user (administrators)

**Settings → AI usage** has a **Spend per user** table for administrators: each person's tokens
today and this month (both UTC) and an estimated cost, heaviest first. Tokens come from the same
counters the token limits are enforced against. The cost is an estimate from the rate table and
is marked with `*` when some of that person's models have no known price. The table shows
counts and money only, never conversation content. The same data is at
`GET /api/admin/llm-budget/users`, which answers `403` to anyone who is not an administrator.
