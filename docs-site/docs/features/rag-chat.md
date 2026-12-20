---
title: AI Chat (RAG)
---

Ask questions across your recordings and get answers grounded in what was actually said, with
citations that link straight to the moment in the transcript.

Chat uses **Retrieval Augmented Generation (RAG)**: rather than sending whole transcripts to a
language model, OpenTranscribe searches your library for the passages most relevant to your question
and gives the model only those, along with instructions to cite them. For how to use it step by step,
see [Chatting with transcripts](../user-guide/chatting-with-transcripts.md). For the retrieval
pipeline and the query trace, see the [developer guide](../developer-guide/rag-chat.md).

![/chat: Empty state with suggested questions](/img/screenshots/chat/chat-empty-state.png)
![Chat empty state with suggested questions and conversation history](/img/screenshots/chat/chat-empty-state.png)

## What you can scope a conversation to

By default a chat searches everything you can access; the **Add context** tabs (**Recordings**,
**Collections**, **Tags**, **Speakers**) narrow it, as described in
[Chatting with transcripts](../user-guide/chatting-with-transcripts.md#choosing-what-to-chat-about).
The **Speakers** filter is exact: transcripts are indexed as speaker turns, so it retrieves only that
person's own words, and the assistant is told about an active speaker filter so it says a person is
out of scope rather than claiming they were never discussed.

![/chat > Add context: Scope picker with its four tabs](/img/screenshots/chat/chat-scope-picker.png)
![Chat scope picker with recordings, collections, tags, and speakers tabs](/img/screenshots/chat/03-chat-scope-picker.png)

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
sources underneath (see [Chatting with transcripts](../user-guide/chatting-with-transcripts.md#reading-the-sources-panel)).
Citations are built from the retrieval results, never parsed from the model's prose, so a citation
always points where it claims to. If the excerpts do not contain the answer, the assistant says so.

{/*shot: chat-conversation-citations*/}
![Chat conversation with numbered citations, source list, and expandable Details](/img/screenshots/chat/02-chat-conversation-with-citations.png)

Models that stream their reasoning show it in a collapsed panel above the answer. A per-conversation
**query trace** (branch icon in the chat header) shows what retrieval did for one question; it is
diagnostic only.

## How instructions stack

Instructions add up, broadest first: built-in rules, your default, the project, this chat. The
built-in rules always win, so a recording cannot talk the assistant into ignoring them.

## When a recording is deleted

| What happened | What you see in chat |
|---|---|
| You deleted the recording (or trash or retention removed it) | The answer stays with the note *This answer was based on a recording that has since been deleted.* Links to it are gone. |
| The recording was erased under GDPR | The answer text is replaced with *This answer was removed because a recording it used was erased or is under review.* Your question stays. The speaker names it resolved, its rewritten query and its plan are removed too, and so is any later answer that only built on it. For chats that existed before this release the rule is broader: a one-time repair treats every later answer in the same conversation as built on the earlier ones, so erasing a recording withdraws all the later answers of those chats, and it withdraws every later answer in a conversation where an erasure already happened. The recording is also taken out of the recordings any chat or project was limited to, and the cached search results that could quote it are dropped. |
| The recording was removed after its takedown was upheld | The same as an erasure: the answer text is replaced, the recording is taken out of any limit that named it, and the cached results are dropped. |
| The recording is under a takedown review | The answer is hidden behind the same placeholder, is not sent back to the model as history and is left out of exports; it comes back if the review clears. |

If every recording a conversation was limited to is gone, or was erased, chat never quietly
searches everything instead: a banner blocks sending until you choose **Choose recordings** or
**Search all my recordings**. A chat limited to a recording and a collection keeps working over the
collection. An ordinary delete never changes what a chat was limited to or what it said.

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

Administration: see [Chat settings for administrators](./chat-settings.md).
