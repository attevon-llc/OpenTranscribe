---
---

# Chatting with Your Transcripts

Ask questions across your recordings and get answers grounded in what was
actually said, with citations that jump to the exact moment in the player.

**AI Chat** is a page in the main navigation, alongside Transcript Search and Speakers.

![Chat empty state with suggested questions and conversation history](/img/screenshots/chat/01-chat-empty-state-suggestions.png)

## Your first conversation

1. Open **AI Chat** and type a question.
2. The assistant searches your transcripts, then streams an answer with numbered
   citations like `[1]`.
3. Click any source card to open that recording **at that timestamp**.

![Chat conversation with numbered citations and a source list](/img/screenshots/chat/02-chat-conversation-with-citations.png)

By default it searches **everything you can access**. That works, but narrowing
the scope makes answers noticeably more specific.

## Choosing what to chat about

Use **Add context** above the composer. Four ways to narrow:

| Tab | Use when |
|---|---|
| **Recordings** | You know the specific files |
| **Collections** | You want a whole project or client |
| **Tags** | You organise by topic or status |
| **Speakers** | You care about what specific people said |

![Chat scope picker with recordings, collections, tags, and speakers tabs](/img/screenshots/chat/03-chat-scope-picker.png)

Collections and tags are resolved **when you ask**, not when you select them — so
a recording added to a collection later is automatically in scope for
conversations you already started.

Conversations can be grouped under a project. A project shows its conversations beneath it in the sidebar.

![Chat with a project in the sidebar holding two conversations, and a cited answer open](/img/screenshots/chat/04-projects-sidebar.png)

You can also start from the gallery: click **Select Files**, tick recordings, then
choose **AI chat with N** from the **Process** menu.

### Asking about one person

The **Speakers** tab is the one with no equivalent in a general-purpose document
chat, and it is exact rather than approximate.

Transcripts are indexed as *speaker turns* — one passage is one person talking —
so selecting a speaker retrieves only their own words. Without that, *"what did
Dana commit to?"* can be answered from a sentence in which someone **else**
mentions Dana. With it, the answer can only come from Dana's own turns.

Speakers are a separate axis from the other three: recordings, collections and
tags choose *which* recordings to search; speakers choose *who* to listen to
within them. Combine them (*"what did Dana say in the Q3 calls?"*) or use
speakers alone (*"everything Dana said, anywhere"*).

## Organising chats into projects

If you keep coming back to the same subject — a client, a weekly meeting, an
investigation — make it a **project**. Click **+** beside *Projects* in the
sidebar.

A project remembers two things so you stop repeating yourself:

- **Which recordings to search.** Pin a collection, some tags or specific files,
  and every chat you start inside the project already searches them. No more
  re-picking context each time.
- **Standing instructions.** Background that is always true for this subject —
  *"this client calls their product Atlas"*, *"always name the account
  manager"*.

Click a project to expand its chats; the **+** on its row starts a new one
already scoped to it. Chats outside any project stay in the list below, grouped
by date as before.

Deleting a project **keeps its conversations** — they simply become ungrouped.

## Getting better answers

**Use the words that were spoken.** Retrieval matches your question against the
transcript. *"What did we decide about the renewal?"* beats *"what was the
outcome"* — the first shares vocabulary with the passage you want.

**Ask one thing at a time.** A three-part question retrieves a blend that serves
none of them well. Ask, then follow up — follow-ups are automatically rewritten
into standalone questions, so *"and what did she say about the timeline?"* works.

**Narrow the scope before you rephrase.** Selecting the four relevant recordings
helps more than any rewording.

**Quote a distinctive phrase when you know it.** Switch **Retrieval mode** to
*Exact words* for product codes, ticket numbers, or names — vector search is good
at meaning and weak at rare literal strings.

**If an answer looks thin, read the source cards.** They show exactly what the
assistant was given. Thin or off-target cards mean the search missed, not that
the model was lazy — re-scope or rephrase.

## Reading the sources panel

Under every grounded answer is a **"N sources"** toggle. It is collapsed by
default under long answers and expanded while the answer is still streaming.
Open it and each source is one card:

| On the card | What it tells you |
|---|---|
| `[1]` | The number the answer cites. Claim `[1]` was supported by *this* passage |
| Recording title | Which file it came from |
| Speaker | Who said it — the excerpt is one person's turn, not a mixed passage |
| Timestamp | Where in the recording |
| Two lines of the passage | The actual words the assistant was shown |

Clicking a card opens that recording **at that second**.

Links on the cards come from the search results, not from the model's text, and the panel lists only what actually reached the model (a passage that did not fit the context window is not listed).

The panel is the fastest way to diagnose a disappointing answer. Read the cards
first: if they are off-topic, the search missed and you should re-scope or
re-word. If they are on-topic and the answer still isn't, that is the model, and
regenerating or switching model is the thing to try.

## When it says it doesn't know

The assistant is instructed to say plainly when the retrieved passages do not
contain the answer, and to suggest what to search or select instead, rather than
producing something plausible. **That is the system working**, and it is worth
reading as information: it usually means the passages it was given genuinely did
not cover the question.

What to do: widen the scope (the most common cause), use the words that were spoken, try *Exact words* retrieval mode, split the question, and check the recording finished transcribing (only completed transcripts are searchable).

Two related messages mean something more specific:

- **"This answer was not grounded in your recordings"** — passages *were* found,
  but none fit the model's context window. Shorten the conversation, lower
  *Excerpts per answer*, or use a model with a larger window. Do not read that
  answer as sourced.
- **A *Context off* chip** in the context bar means you turned transcripts off
  for this conversation. The model is answering from general knowledge with no
  access to your recordings at all.

If an answer ends with a short **"Next:"** line, that is the assistant proposing
the follow-up it thinks the passages point at — an unresolved decision, a
promised action with no outcome. Ignore it freely; it is a suggestion, not part
of the answer.

:::tip["Summarise this recording" is the wrong question for chat]
Chat retrieves a handful of relevant passages; it does not read the whole
recording. For a whole-transcript summary, use the **summary** feature on the
file itself. Use chat for questions that point at specific moments.
:::

## Working with a conversation

| Action | Where |
|---|---|
| **Edit a question** | Hover it → pencil. The answer is regenerated from that point. |
| **Regenerate** | Hover the latest answer → circular arrow. |
| **Stop generating** | The send button becomes Stop while streaming, or press `Escape`. |
| **Copy** | Hover any message → copy. Code blocks get their own button. |
| **Export** | Download icon in the header — downloads the conversation as Markdown, with sources as links. (The API also offers a JSON export.) |
| **Rename / archive / delete** | Hover a conversation in the sidebar. |

Shortcuts: `Cmd/Ctrl+Shift+O` for a new chat, `Cmd/Ctrl+/` to focus the composer,
`Escape` to stop.

## Chat settings

The gear icon in the chat header opens **Chat controls**, the settings for this conversation:

- **Use my transcripts** — turn context off to use the model as a plain
  assistant. A *Context off* chip makes it unmistakable, so an ungrounded answer
  never looks like a grounded one.
- **Instructions for this chat** — extra guidance for this conversation only.
- **Creativity** — lower values stay closer to what was actually said.
- **Retrieval mode** — *Hybrid* (default), *Meaning* (vector only), or *Exact
  words* (keyword only).
- **Model** — pin a different provider or model for this conversation.

Under **Advanced** there are more, collapsed because most people never need
them: **Answer length** (the reply's ceiling — longer costs more), **Focus**
(how narrowly the model picks its words; lower is more predictable) and, for
models that support it, **Model reasoning**.

Account-wide defaults for new conversations live in **Settings → Chat** (under
the **AI & Chat** heading): **Use my transcripts by default**, **Default
retrieval mode**, **Default instructions**, **Excerpts per answer** and
**Rerank excerpts**. Individual chats can override them. The last two only ever
make your chats *leaner* than the server default — you cannot ask for more than
your administrator allows. Administrators also see an **Advanced features** tab
there with the platform-wide retrieval tuning (candidate excerpts, rerank limits,
rate limits, conversation retention and the query trace switch); it applies to
everyone on the server.

### How instructions stack

Instructions add up rather than replace each other, broadest first:

```text
built-in rules  →  your default  →  the project  →  this chat
```

So *"answer concisely"* in your settings and *"their product is called Atlas"*
on the project both apply. The built-in rules always win, which is what stops a
recording from talking the assistant into ignoring them.

## Keeping an eye on cost

Chat sends the retrieved excerpts plus recent history with every message, so cost
tracks how much context is in play — not how much you typed. A five-word question
can still carry a few thousand tokens.

To keep it lean: scope tightly, start a new chat when the topic changes, and turn
off *Use my transcripts* for questions that aren't about your recordings.

**Settings → AI & Chat → AI usage** shows what you have used, by feature, with an estimated cost. If an administrator has set a token limit and you reach it, chat is refused before the request is sent until the limit resets; see [AI usage and token limits](./admin-panel.md#ai-usage-and-token-limits) and [Usage Tracking](../features/usage-tracking.md).

## When a recording is deleted

An answer is a summary of the recordings it drew on, so what happens to it depends on why the recording went away.

| What happened | What you see in chat |
|---|---|
| You deleted the recording (or it was removed by trash or retention) | The answer stays, with the note *This answer was based on a recording that has since been deleted.* The links to that recording are gone. |
| The recording was erased under GDPR | The answer text is removed and replaced with *This answer was removed because a recording it used was erased or is under review.* Your own question stays. |
| The recording is under a takedown review | The answer is hidden and shows the same placeholder. Nothing is destroyed, so if the review clears the recording the answer comes back. |

If every recording a conversation was limited to has been deleted, chat does not quietly search everything instead. A banner appears above the message box and sending is refused until you choose: **Choose recordings** opens the recording picker, and **Search all my recordings** removes the limit on purpose. The conversation is never archived or changed for you.

Older answers created before this behaviour shipped are linked to a deleted recording only through the sources they cited, so an answer that used an excerpt without citing it may not carry the note.

## Requirements

Chat needs a language model configured in **Settings → LLM Provider Configuration** (OpenAI, Anthropic,
OpenRouter, Amazon Bedrock, or a self-hosted vLLM/Ollama endpoint). Until one is
set, the chat page shows a setup prompt.

Recordings must have finished transcribing to be searchable.

Chat is the **only** feature that stops without a provider. Search — including
semantic search — transcription, diarization and everything else run on local
models and need nothing configured. See
[Working Without an AI Model](./without-an-ai-model.md).

## Privacy

Conversations are private to you and are removed by GDPR erasure. What a remote or local model receives, and how redaction applies, is in [AI Chat (RAG)](../features/rag-chat.md) and [LLM Integration](../features/llm-integration.md).

For the full feature reference, see [AI Chat (RAG)](../features/rag-chat.md).
