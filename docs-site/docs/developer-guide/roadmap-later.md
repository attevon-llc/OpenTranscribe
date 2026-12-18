---
title: "Release themes: v0.10.0 to v1.0.0"
description: Theme, goal and exit criteria for the bring-your-own-model, document ingestion, knowledge, workflow and 1.0 releases.
---

Part of [Release themes](./roadmap.md). The live issue view is the generated [Roadmap](/roadmap).

## v0.10.0: Bring your own model, and your own format

*Shipped as part of v0.7.0.*

**Theme:** provider and output breadth.

**Goal:** let an operator use the LLM they already pay for, and get transcripts and summaries out
in the shape their workflow wants, and bring existing transcripts in.

**Exit criteria, and where they stand**

- Each provider goes through the same connection test, model discovery, streaming and usage
  recording path as the existing ones. No provider-special-cased code in the chat service. *Met:* one
  provider registry holds every provider fact, and a test fails on provider branches outside it.
  Groq, Gemini, Vertex AI and Tinfoil are verified against a mock server; opt-in tests against the real
  services exist and need credentials.
- The **local versus remote redaction keying holds for every new provider**: a remote provider
  receives masked text, and the classification fails closed. *Met:* text sent to a remote provider is
  masked for personal information even when the user's redaction is off (a setting an administrator can
  change), and one classifier decides local or remote. A new provider that defaults to "local" is a data
  egress bug, not a config nit.
- A note template is selectable per file and round-trips through export. *Met:* four seeded templates, a
  picker on the summary, the template recorded with each summary, and a JSON v2 export that carries it.
- Existing transcripts can be imported. *Met:* SRT, WebVTT, SBV and OpenTranscribe JSON import as a file with
  no media, and the JSON export reads back in.

---

## v0.11.0: Document ingestion

**Theme:** transcripts are not the only thing worth searching and chatting with.

**Goal:** re-land the document ingestion vertical and make documents first-class in the gallery,
search and chat.

**This gets its own release number on purpose.** The vertical was removed from the main line so an
earlier release could ship, and re-landing it restores a long chain of commits and migrations. That is a
migration-bearing change to the data model, so it gets its own rehearsal, its own upgrade test and
its own blast radius, rather than a slot in a release that is also doing five other things.

**And it comes late on purpose.** Documents are the feature that ties everything else together:
they land in the gallery, search, chat and the watch-source plane at once. That makes them the
wrong thing to build on a core that has not been proven yet. The order is deliberate — get
transcription and diarization right, get search and chat measurably right, then widen the library
to a second content type. Adding documents while the core is still being reworked means debugging
two moving things at once, and every document defect becomes ambiguous: core, or plane?

**Exit criteria**

- A document can be uploaded, watch-imported, deduplicated, searched, cited in chat and taken
  down, through the same surfaces a media file uses.
- The upgrade rehearsal passes across the full migration chain from the December release.
- No document-path code sits behind a flag that was never turned on.

---

## v0.12.0: The library knows things

**Theme:** intelligence across the corpus rather than within a single file.

**Goal:** answer questions about the library as a whole. Who speaks, about what, how much, and
what changed.

**Exit criteria**

- Persona profiles are derived from **deterministic metrics first**. Any LLM-derived claim is
  surfaced with a confidence score and is never auto-applied.
- Speaker matching has a measured latency curve at realistic corpus size, and a fixture that fails
  if a refactor changes a *decision*, not just a score.
- A transcript edit is reversible, attributable, and **reindexes search**. That last one is the
  defect class that has recurred most often in this codebase.

---

## v0.13.0: OpenTranscribe in your workflow

**Theme:** reach out of the app and into the tools around it.

**Goal:** meetings arrive on their own, and other software can ask OpenTranscribe questions.

**Exit criteria**

- A calendar meeting produces a transcript in the library with no manual upload step.
- The agent-facing surface is a **logic-free adapter** over existing endpoints, capped at the
  `user` tier, rate limited, and it honours quarantine and legal hold. Those are three planes
  current backend code does not check uniformly.
- A third-party hook can run after transcription without forking the pipeline.

---

## v1.0.0: Commit to it

**Theme:** interfaces, platform support and performance become promises.

**Goal:** run natively on the hardware people own, and stand behind a stable API.

:::note Why Apple Silicon transcription needs a published host binary
Native Mac transcription is **blocked on publishing the macOS host binary** — a native process
(`diar-server --features coreml` exists today and is 99%+ correct against CUDA) plus a
body-upload transport for Whisper — **not on the standalone desktop application**. Docker on
Apple Silicon cannot reach the GPU: there is no Metal passthrough to a Linux container, so a
containerised deployment is CPU-only on a Mac no matter which engine it runs. Reaching the Neural
Engine and the GPU at all requires a process running natively on macOS, and that process does
not require a desktop app to exist — publishing it as a release asset and pointing
`OT_ENGINE_URL` at the host already gives every Docker-on-Mac stack GPU diarization with no
app at all. The desktop app depends on that same host binary, but is a separate track, not the
gate on native Mac transcription. That is why the two ship together in this milestone rather
than because one blocks the other.
:::

**Exit criteria**

- The public API surface is documented and versioned, and breaking it requires a major bump.
- OpenTranscribe runs natively on Apple Silicon, using the GPU and Neural Engine, without Docker
  in the inference path.
