---
---

# Chatting with Your Transcripts

Ask questions across your recordings and get answers grounded in what was
actually said, with citations that jump to the exact moment in the player.

**AI Chat** is a page in the main navigation, alongside Transcript Search and Speakers.

![/chat: Empty state with suggested questions](/img/screenshots/chat/chat-empty-state.png)
![Chat empty state with suggested questions and conversation history](/img/screenshots/chat/chat-empty-state.png)

## Your first conversation

1. Open **AI Chat** and type a question.
2. The assistant searches your transcripts, then streams an answer with numbered
   citations like `[1]`.
3. Click any source card to open that recording **at that timestamp**.

{/*shot: chat-conversation-citations*/}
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

![/chat > Add context: Scope picker with its four tabs](/img/screenshots/chat/chat-scope-picker.png)
![Chat scope picker with recordings, collections, tags, and speakers tabs](/img/screenshots/chat/03-chat-scope-picker.png)

Collections and tags are resolved **when you ask**, not when you select them — so
a recording added to a collection later is automatically in scope for
conversations you already started.

Conversations can be grouped under a project. A project shows its conversations beneath it in the sidebar.

{/*shot: chat-projects-sidebar*/}
![Chat with a project in the sidebar holding two conversations, and a cited answer open](/img/screenshots/chat/04-projects-sidebar.png)

You can also start from the gallery: click **Select Files**, tick recordings, then
choose **AI chat with N** from the **Process** menu.

### Asking about one person

The **Speakers** tab is exact: transcripts are indexed as *speaker turns*, so selecting a speaker
retrieves only that person's own words. *"What did Dana commit to?"* is never answered from a sentence
in which someone else mentions Dana. Speakers are a separate axis from the other three (recordings,
collections and tags choose *which* recordings; speakers choose *who* to listen to), so you can
combine them (*"what did Dana say in the Q3 calls?"*) or use speakers alone.

## Organising chats into projects

If you keep coming back to the same subject — a client, a weekly meeting, an
investigation — make it a **project**. Click **+** beside *Projects* in the
sidebar.

A project remembers which recordings to search (pin a collection, tags or files) and standing
instructions such as *"this client calls their product Atlas"*.

Click a project to expand its chats; the **+** on its row starts a new one
already scoped to it. Chats outside any project stay in the list below, grouped
by date as before.

Deleting a project **keeps its conversations** — they simply become ungrouped.

## Getting better answers

- **Use the words that were spoken.** *"What did we decide about the renewal?"* beats *"what was the outcome"*.
- **Ask one thing at a time**, then follow up; follow-ups are rewritten into standalone questions.
- **Narrow the scope before you rephrase.** Four relevant recordings help more than any rewording.
- **Quote rare literal strings** (product codes, ticket numbers, names) with **Retrieval mode** set to *Exact words*.
- **If an answer looks thin, read the source cards.** They show what the assistant was given; off-target cards mean the search missed, so re-scope or rephrase.

## Reading the sources panel

Under every grounded answer is a **"N sources"** toggle (expanded while streaming, collapsed under
long answers). Each card shows the number the answer cites (`[1]`), the recording title, the speaker
(an excerpt is one person's turn), the timestamp and two lines of the passage. Clicking a card opens
the recording at that second. The panel lists only what actually reached the model, and its links come
from the search results, not the model's text.

{/*shot: chat-sources-panel*/}

If the cards are off-topic, the search missed: re-scope or re-word. If they are on-topic and the answer
is not, try regenerating or switching model.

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

How instructions stack (built-in rules, your default, the project, this chat) is explained in
[AI Chat (RAG)](../features/rag-chat.md#how-instructions-stack).

## Keeping an eye on cost

Every message sends the retrieved excerpts plus recent history, so cost tracks the context in play, not
what you typed. Scope tightly, start a new chat when the topic changes, and turn off *Use my
transcripts* for questions that are not about your recordings. **Settings > AI & Chat > AI usage**
shows what you have used; limits are in [AI Summarization](./ai-summarization.md#limits-and-usage).

## When a recording is deleted

Answers that used a deleted recording stay with a note; erased or taken-down recordings hide the
answer. If every recording a conversation was limited to is gone, a banner asks you to choose
(**Choose recordings** or **Search all my recordings**) before sending. Details:
[AI Chat (RAG)](../features/rag-chat.md#when-a-recording-is-deleted).

## Requirements

Chat needs a language model under **Settings > LLM Provider Configuration** and finished transcripts.
Until one is set, the chat page shows a setup prompt; everything else works without it, see
[Working Without an AI Model](./without-an-ai-model.md). What the model receives and how redaction
applies: [AI Chat (RAG)](../features/rag-chat.md#privacy-and-safety).
