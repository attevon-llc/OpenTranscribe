---
description: Transcribe a microphone while you speak, see who is speaking, and what happens when you stop or lose the connection
---

# Live transcription

![/live: Start screen with microphone and model](/img/screenshots/workflow/live-start.png)

**Live transcription** turns what a microphone hears into text while it is spoken, with a label
for each speaker. When you stop, the recording is saved as a normal file and gets a full
transcript, which replaces the live draft. The speech recognition runs on this server's engine
(see [Engine](../operations/engine-preview.md)); nothing is sent to a cloud provider.

:::note
Everyone you record should know they are being recorded and transcribed. The setup page says so
before you start.
:::

![/live: Start screen with microphone and model](/img/screenshots/workflow/live-start.png)

## Start a session

1. Open **Live transcription** in the navigation (or choose **Transcribe live instead** in the
   recorder).
2. Optionally set a **Title**, the **Language** (**Detect automatically** is the default) and the
   **Microphone** (the default microphone unless you choose another).
3. Choose the **Engine** if you want to. **Automatic** picks the best engine that is installed,
   licensed, has a free slot and covers the language. An engine that cannot be used says why:
   **Not installed**, **Licence not accepted yet**, **No free slot right now** or **Does not cover
   this language**. **Manage models** opens the model list.
4. Choose **Allow microphone access** when your browser asks, then **Start live transcription**.

Which languages each engine covers:

- **NVIDIA streaming** (the shortest delay) is offered only when an administrator has installed
  one of its two model sets: an English-only set, or a multilingual set that covers the 32
  language-locales its publisher calls ready to transcribe (or detects the language itself). The
  8 locales its model card lists as needing fine-tuning first (Greek, Lithuanian, Latvian, Maltese,
  Slovenian, Hebrew, Thai and Norwegian Nynorsk) are not offered on it. Each set has its own
  licence, which a super admin reviews and accepts under **Settings → Transcription → Model library →
  Live streaming models** before installing it on the server; see
  [NVIDIA models and their licences](../features/local-transcription-models.md#nvidia-models-and-their-licences).
- **Parakeet** covers 25 European languages.
- **Whisper** covers the rest, with a longer delay.

A language one engine does not cover goes to the next one under **Automatic**.

If live text is not available for your language, speakers are still tracked and the transcript is
ready after you stop.

{/*shot: live-session*/}

## While you speak

- The text appears in **turn blocks**, one per speaker, and a **Speakers** rail (chips on a narrow
  screen) lists who has spoken. A speaker whose voice is not yet identified shows **Identifying…**.
- If the server is slow, the status changes to **Recording only**: it keeps recording and the
  transcript is completed after you stop. Gaps in the live text are filled in after the session.
- Scrolling up pauses auto-scroll; **Jump to live** brings you back. **Read new lines aloud** turns
  on screen-reader announcements of new lines.
- **Captions view** shows large live captions for presenting to a room, with **Smaller text** and
  **Larger text**.
- A banner warns when five minutes are left of the session's limit.

### Naming speakers

When a voice matches a speaker profile, the speaker chip shows a suggestion, **Might be Dana**, with
a confidence. Nothing is named for you: choose **Confirm**, **Dismiss** or **Not Dana**. To name a
speaker that has no suggestion, use **Name this speaker** and search your speaker profiles. When
you stop, the names you confirmed are saved to the file (**Speaker names saved to the file**); if
some could not be, rename them on the file page.

A label can change while you talk, as more voice has been heard (**Speaker 2 is now Speaker 1**).
The final labels come from the full transcript after you stop.

## Stop and save

Choose **Stop and save**. The page shows the duration, the speakers and the first line, and
**Refining the transcript: speakers, punctuation and timing get a final pass** until the full
transcript replaces the draft. Open the file from **Open the file**. Leaving the page asks you to
confirm; the session is saved and finishes refining in the background.

## If the connection is lost

The browser keeps its own recording of the session. After a lost connection the page offers
**Recover from this browser's recording**, which uploads it and transcribes it as a normal file
(**Download a copy** keeps the recording yourself). If you do nothing, it is recovered
automatically after about a minute. If the session no longer exists on the server, the recording
is uploaded as a new file. A recording under a legal hold cannot be recovered this way.

## When it will not start

| Message | What to do |
|---|---|
| **Microphone access was denied** | Allow the microphone for this site in your browser, then try again |
| **No microphone was found** | Connect or enable one |
| **All live transcription slots are busy** | Wait the shown seconds and **Try again**, or **Record now, transcribe after** (record, then upload for a normal transcript) |
| **The server has no free capacity for another live session** | The card's memory is full; try later or record now |
| **The live transcription model is still loading** | Usually under a minute; try again |
| **You already have the maximum number of live sessions open** | End one first |
| **Live transcription isn't available for your account** | An administrator has switched live sessions off, or your account is not allowed |
| **This address is not allowed to start live sessions** | The page's address is not in the server's allowed origins; ask the administrator |

## For administrators

Live transcription is on by default. The system settings `live.enabled`, `live.max_sessions_per_user`
(default 1) and `live.default_engine` (default `auto`) control it, with no restart. A voice-match
name is shown only as a suggestion by default (`live.identity_display = suggestion_only`). How many
sessions the engine runs at once per model, the token key pair and the allowed origins are engine
settings; see [Engine, live sessions](../operations/live-engine.md#live-sessions). A session
that opens and is never used, or whose browser vanishes, is closed by a sweeper after
`live.abandon_after_s` (120 seconds).
