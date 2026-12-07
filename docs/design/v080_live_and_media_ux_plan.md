# v0.8.0: the live transcription and media viewing experience (UX plan)

Status: plan, 2026-12-06. Author: planning pass `v080/plan-ux`. No code in this commit.

**What this plan is.** The visible design of (1) the live view: live transcript and live
speaker identification, and (2) the file view: watching or listening to a recording with its
transcript and speakers. It **refines the visual and interaction design of
`v080_opt_wave4_plan.md` §14 (L4-F)** and keeps its architecture unchanged: `capture.ts`,
`pcmFramer.worklet.ts`, `wsClient.ts`, the pure `transcriptModel.ts` reducer,
`stores/liveSession.ts` and its states, `api/live.ts`. It uses the §3.4 events as they are:
`partial`/`final`, `turn`, `speaker`, `speaker_relabel`, `speaker_identity`,
`speaker_suggestion`, `speaker_identity_withdrawn`, `busy`, `degraded`, `ended`, and the
`identity_display` and `captions` session fields.

**What it is not.** Playback transport (direct play, remux, on-demand HLS through hls.js) is
`v080_media_playback_plan.md` (branch `v080/plan-playback`). This plan only defines what the user
sees in each transport state (§5.7).

**Owner brief (2026-12-06).** Live transcription, speaker ID and video in the UI must work
correctly and show information correctly and professionally. The design should be novel, but it
should also feel natural and easy. Where other apps or design standards already settle a
question, follow them.

---

## 0. Sources, and what each one decided

The links were fetched on 2026-12-06. A source marked "not verified" could not be fetched, and
nothing in this plan depends on it alone.

| Source | What we take from it |
|---|---|
| BBC Subtitle Guidelines v1.2.5 (Mar 2026): s3.1, s3.3, s4.1, s7, s8.1–8.5, s21.4–21.5 | Live captions appear **word by word, left-justified, as two lines of scrolling text**. "A change of speaker should always be indicated by a change of colour." Once a speaker has a colour, they keep it, and no two speakers share one. Reading speed is 160–180 wpm. The online line width is 68% of a 16:9 frame. Live corrections should be rare, because "too many corrections … make the subtitles harder to follow". **Caveat:** the BBC site returned 404 to our fetcher, so these come from a third-party copy of the PDF. A lane re-checks the section numbers on bbc.github.io before citing them in code. |
| Netflix Timed Text Style Guide, English: I.2, I.10, I.14 | 42 characters per line, at most 2 lines, a reading speed of 20 characters per second for adults. A new speaker starts on a new line. The batch caption builder already follows these rules (`backend/app/services/captions/rules.py`). |
| FCC 47 CFR 79.1(j) | The four quality axes are accuracy, synchronicity, completeness and placement. For live captions, synchronicity means delay minimised "consistent with accurate captions". That rule is why committed words never change in place (§1 P1). |
| WCAG 2.2: 1.2.2, 1.2.4, 1.4.1, 1.4.11, 2.1.4, 2.2.2, 2.3.3, 4.1.3 | Captions are required, both prerecorded and live. Colour is never the only cue. UI graphics need 3:1 contrast. **2.1.4:** single-key shortcuts must be possible to turn off or remap, or work only on focus. **2.2.2:** auto-updating content needs pause, stop or hide controls, with no 5-second exception. **4.1.3:** status messages use `role=status`, and using `alert` or `assertive` for non-urgent content counts as a failure. |
| W3C WebVTT §4 (voice span `<v>`, class span `<c>`, `::cue(v[voice=…])`) | Already implemented by `services/captions/render.py`, with `<v Name>` plus `<c.speaker>`. **Kept as it is.** |
| MDN: ARIA live regions; the `log` role | `role=log` is implicitly polite and non-atomic, needs an accessible name, and adds content only at the end. `polite` is the default choice. `assertive` is "extremely annoying". `aria-live=off` still announces when focus is inside the region. |
| MDN: `prefers-reduced-motion` | Replace pulses and scrolls with dissolves or instant changes. |
| MDN: `timeupdate` (4–66 Hz), `requestVideoFrameCallback` (Baseline 2024, video only), Picture-in-Picture (video only), Document Picture-in-Picture (Chromium, secure context) | Frame-accurate word highlighting uses rVFC for video and rAF for audio, never `timeupdate`. Arbitrary HTML can only be popped out with Document PiP, so it is progressive enhancement. |
| virtua 0.56 README (`virtua/svelte`, Svelte ≥ 5, ~3 kB, measured heights, `shift` for reverse); @tanstack/svelte-virtual 3.13 (store API) | Considered for long transcripts and **rejected** (§7). |
| Descript help "Playback and navigation" | Playback highlights the current word in the script. We copy this. |
| Otter help (tag "Speaker N" once and every paragraph follows), Microsoft Teams live captions (attribution by name, "Speaker N" when the person opts out, user caption size and colour), Google Meet captions (user font size, colour and background; scroll back) | Generic numbered speakers that become a name in one action. User-controlled caption size. Scrolling back must work during live. **Not verified** on the vendors' own pages: Otter's "jump to live", Zoom's transcript panel, Apple Live Captions, Riverside, YouTube's "sync to video time". Their designs are cited here only as common patterns. |

---

## 1. Principles (each one decides several screens)

- **P1. Committed text never moves.** A `final` word is immutable (§3.4), and so is its pixel
  position. Only the unstable tail of the current utterance can reflow. The tail differs from
  committed text **only in colour** (`--text-secondary` against `--text-primary`): same weight,
  same style, no italics. So when a word commits, only its colour changes and nothing reflows.
  Sources: BBC s21.4 (corrections are disruptive) and FCC synchronicity.
- **P2. A speaker keeps one colour and one number, and the colour is never the only cue.** The
  colour comes from the speaker's **ordinal**, the order of first appearance, which is also how
  live generic numbers are assigned (§3.4 `speaker.first_heard`). It never comes from a hash of
  the name. Today `getSpeakerColor(name)` hashes the name, so renaming a speaker changes its
  colour, and two names can collide on one colour. Every coloured mark is paired with a text
  label, "Speaker 2" or a name. Sources: BBC s8.4, WCAG 1.4.1.
- **P3. Machines suggest and people confirm.** Nothing from a voiceprint or an LLM becomes a
  confirmed name without a click. This is the repo rule and owner decision D17. The two live
  display policies differ only in where a HIGH match appears (§3.5).
- **P4. One quiet voice for assistive technology.** Partials are never announced. Committed
  sentences are announced only when the user opts in. Status messages are polite and
  throttled. `alert` is only for an error that is ending the session (WCAG 4.1.3, MDN live
  regions).
- **P5. The view follows the media until the user takes over, and gets back with one click.**
  The same controller does this for the live edge and for the playback position (§2.5).
- **P6. Live and recorded transcripts share one vocabulary.** They use the same speaker badge,
  palette, word index, highlight mechanism, announcer and follow controller (§2). A user who
  watched a live session recognises the file page they land on afterwards.
- **P7. Motion is information, not decoration.** The only animations are the recording dot,
  the speaking-now indicator and the ring after a relabel. Each one is replaced by a static
  state under `prefers-reduced-motion: reduce` (WCAG 2.3.3, MDN), and so is every smooth
  scroll.

---

## 2. Shared foundation: `transcriptCore` (lane UX-A, must-have)

New folder `frontend/src/lib/transcriptCore/` plus `frontend/src/components/transcriptCore/`,
each with a `CLAUDE.md`. Every file here is pure or presentational and makes no API calls.

### 2.1 Speaker palette tokens: `theme.css`

- Add `--speaker-1` … `--speaker-8`, each with three roles: `-fill` (the badge background),
  `-mark` (the swatch, timeline bar and ring, ≥ 3:1 against the surface per WCAG 1.4.11) and
  `-text` (text on the surface, ≥ 4.5:1). Each role has a light value on `:root` and a dark value
  on `[data-theme='dark']`.
- The hues are the Okabe–Ito colour-blind-safe set (orange, sky blue, bluish green, yellow,
  blue, vermillion, reddish purple, grey), tuned per theme until they meet the contrast floors.
  Reddish purple is allowlisted in `noPurple.test.ts` as data, with a reason, next to the
  existing speaker palette entry.
- Speakers 9 and up cycle through the colours again. The number or name on the label still
  tells them apart, which is the reason P2 never relies on colour alone.
- `speakerPalette.ts`: `speakerTone(ordinal) → 1..8` and
  `speakerVars(ordinal) → {'--sp-fill', '--sp-mark', '--sp-text'}` as `var(--speaker-n-…)`
  references. No colour literal appears in any component.
- The file page's `getSpeakerColor(name)` callers (`SegmentSpeakerDropdown`, `SpeakerStats`,
  `SpeakerMerge`, `SpeakerEditorPanel`, `speakerMenuDom`) move to the ordinal. When the last
  caller has moved, `speakerColors.ts` is deleted, so two palettes never stay in the tree. The
  segment list moves today (UX-B). The other four move in the same lane if time allows,
  otherwise as follow-up F-3, tracked in `v080_tracker.md`.

### 2.2 `SpeakerBadge.svelte` (the one speaker mark in the app's transcript views)

- **Props:**
  - `ordinal: number`
  - `label: string`: already resolved, for example "Speaker 2" through `translateSpeakerLabel`,
    or a confirmed name
  - `state: 'generic' | 'confirmed' | 'unconfirmed' | 'pending'`
  - `size: 'sm' | 'md'`
  - `speaking?: boolean`
  - `ring?: boolean`: the relabel flash
- **Rendering:** a tinted pill (`--sp-fill`), a 3 px inline-start bar (`--sp-mark`) and the label
  in `--sp-text`, at `--font-weight-medium` and `--font-size-sm`, in sentence case. Today's
  uppercase chips are harder to read for long names.
- **`unconfirmed` state:** a dotted underline under the name, followed by a visible text tag
  `live.identity.unconfirmed` ("unconfirmed"). It is never an icon alone.
- **`pending` state:** shows `live.speaker.identifying` ("Identifying…") with a neutral tone, for
  words whose turn has not arrived yet.
- **`speaking` state:** a 3-bar voice glyph that animates. Under reduced motion it is a static
  ring.
- The badge carries no interaction. Its hosts wrap it in a button or menu where needed.

### 2.3 Word index and highlight: `wordIndex.ts`, `wordHighlight.ts`

- **`buildWordIndex(text, words)` → `{starts: Float64Array, ends, c0: Uint32Array, c1}`**
  - `words` is `[start_s, end_s, char_start, char_end, score][]` (`score`: the recogniser's 0-1 confidence, null when none was stored). The server sends it for recorded files
    (§5.3). The live view builds it from `final` and `partial` words.
  - The function checks that the offsets are monotonic and lie inside `text`. If they do not, it
    returns `null`, and the caller falls back to segment-level highlight (fail-safe, never wrong).
- **`wordAt(index, t)`** is a binary search, O(log n). **`wordAtOffset(index, charOffset)`** is
  used for click-to-seek.
- **`wordHighlight.ts`** wraps the **CSS Custom Highlight API** (`CSS.highlights`,
  `new Highlight(range)`, `::highlight(ot-active-word)`). It highlights the active word with a
  `Range` over the existing text node, which means **zero DOM mutations and no per-word
  `<span>`s**, even in a 20,000-word transcript.
  - Feature detection: `'highlights' in CSS`. Without it, the page shows segment-level highlight
    only, as it does today.
  - The lane confirms browser support on MDN (Highlight API, `caretPositionFromPoint` /
    `caretRangeFromPoint`) and cites it in the file header.
  - Styling: `::highlight(ot-active-word)` gets `background-color: var(--highlight-word-bg)`, a
    new token: a low-alpha primary tint, with light and dark values. The text colour, weight and
    size stay unchanged, so nothing reflows. Words already played are not dimmed, because that is
    noise.
- **Click to seek:** `document.caretPositionFromPoint` (falling back to `caretRangeFromPoint`)
  gives a text node and offset. A `TreeWalker` converts that to a segment-text offset, then
  `wordAtOffset` gives the word and the click seeks to `word.start`.
  - A drag that selects text never seeks: the handler checks `getSelection().isCollapsed`.
  - Keyboard users seek per segment, as today. Words are not tab stops, because 20,000 tab stops
    would make the page unusable.

### 2.4 `announcer.ts` (one polite region per view)

- `createAnnouncer({minGapMs})` keeps one visually hidden `role=status` element per view.
- `announce(category, text)` coalesces messages in the same category and spaces announcements at
  least `minGapMs` apart: 2,000 ms for transcript lines and 5,000 ms per category for status
  messages.
- `alert(text)` is reserved for a fatal session error.
- With fake timers, the tests prove that 50 events in 1 s produce at most one announcement.

### 2.5 `followScroll.ts` (the "jump to live" and "resume auto-scroll" controller)

- **State:** `following | detached`. A wheel, touch, PageUp or PageDown, or a scrollbar drag
  that **moves away from the target** sets `detached`. Scrolling caused by the controller itself
  is ignored.
- **Live mode:** the target is the bottom. The view counts as following again when it is within
  48 px of the bottom. While detached, `newCount` counts the committed lines added since.
- **Playback mode:** the target is the active segment at **one third** of the viewport height,
  not centred, so the reader sees what comes next.
  - Clicking a word or segment, or the resume pill, sets `following` again.
  - `scrollIntoView` uses `behavior: 'smooth'`, or `'auto'` under reduced motion. Today's
    `segmentDom.ts` always uses smooth.
- **WCAG 2.2.2:** detaching is the pause mechanism. A visible **Pause scrolling** button does the
  same for keyboard users who cannot scroll the region.

---

## 3. Live view (lane L4-F)

Route `/live` (route-scoped, adding nothing to the root closure). Components live in
`frontend/src/components/live/`. Names from §14 are kept, and the rows marked † are new.

| Component | Role |
|---|---|
| `LiveSessionView.svelte` | The orchestrator. It reads `liveSession`, renders the phase (setup, live or end) and owns the announcer and the follow controller. |
| `LiveSetupCard.svelte` † | The pre-flight card (§3.1). |
| `LiveEngineSelect.svelte` | As in §14.3. |
| `LiveLevelMeter.svelte` † | Input level shown as a 5-segment bar. |
| `LiveStatusBar.svelte` | The session bar (§3.2). |
| `LiveTranscript.svelte` | `role=log`, the turn blocks, the tail, the jump pill (§3.3). |
| `LiveTurnBlock.svelte` † | One speaker turn: badge, start time, text. |
| `LiveSpeakerRail.svelte` † | The speaker list on wide screens, a chip strip on narrow ones (§3.4). |
| `LiveSpeakerCard.svelte` † | One speaker: badge, talk time, speaking state, identity prompt. |
| `LiveSpeakerChip.svelte` | The compact form used in the narrow strip. |
| `LiveNotice.svelte` † | The inline banners for the states in §3.6. |
| `LiveEndCard.svelte` † | Finishing, refining, and the hand-off (§3.7). |
| `LiveRecoverDialog.svelte` † | The lost-connection dialog: upload the backup. |
| `LiveCaptionStage.svelte` † | Large-text caption mode (§4). It is loaded with a dynamic `import()`. |

Pure helpers go in `frontend/src/lib/live/turnBlocks.ts` †. It turns the `transcriptModel`
words and turns into blocks, each with a `settled` flag (§3.3).

### 3.1 Setup (`LiveSetupCard`), modelled on the Teams and Zoom pre-join screens

- **Fields, one column, ≤ 560 px:**
  - **Title** (optional; the default is "Live session, <date time>").
  - **Language** (the existing language select, plus "Detect automatically").
  - **Engine** (`LiveEngineSelect`; Auto is the default and shows a one-line "why" from
    `engine_reason`).
  - **Microphone** (a device picker with a live `LiveLevelMeter`, so the user sees that the
    microphone works *before* starting).
  - **Voiceprint consent** (the existing upload-flow control, unchanged).
- **Recording notice** (`live.setup.notice`), shown above the button: "Everyone you record should
  know they are being recorded and transcribed." It is plain text with no checkbox. That is the
  default; owner question Q2 covers a checkbox.
- **Primary button:** `live.setup.start`, "Start live transcription". It is disabled until the
  microphone is granted.
- **When no engine covers the chosen language,** the card says so before the user starts:
  `live.setup.noEngineForLanguage`, "Live text isn't available for this language. Speakers are
  still tracked live; the transcript is ready after you stop." Nothing is silent.

### 3.2 Session bar (`LiveStatusBar`), sticky at the top of the view

From inline-start to inline-end:

1. **Recording indicator:** a dot in `--danger-color` plus the text `live.status.recording`,
   "Recording". The dot pulses at 1 Hz, and under reduced motion it is solid.
2. **Elapsed time** as `mm:ss` (or `h:mm:ss`) with `font-variant-numeric: tabular-nums`, so the
   digits don't jitter.
3. **`LiveLevelMeter`:** 5 segments, `aria-hidden`. Its accessible equivalent is the "Microphone
   is silent" status message, sent after 10 s of silence.
4. **Connection pill:** "Live · Parakeet", plus a latency hint for Whisper
   (`live.engine.higherLatency`). It turns into the state chips of §3.6 when needed.
5. **Inline end:**
   - **Pause scrolling / Resume** (WCAG 2.2.2).
   - **Captions view** (opens §4).
   - **Read new lines aloud**, a toggle, off by default (P4).
   - **Stop**. It has no confirmation, because the audio is always saved. The label is
     `live.stop`, "Stop and save".

**Time remaining.** At `max_s − 300` the view announces "5 minutes left" (polite) and the
elapsed time turns `--warning-text`.

**Leaving the page.** SvelteKit `beforeNavigate` opens the dialog `live.leave.title`, "Stop
recording and leave?". On unload, `beforeunload` shows the browser's own prompt.

### 3.3 Transcript flow (`LiveTranscript`)

- **Region:** `role="log"`, `aria-label={$t('live.transcript.label')}`, `aria-live="off"`. The
  log role is implicitly polite, so the override is deliberate: it stops the region announcing
  every block. Opt-in reading goes through the announcer instead (P4).
- **Blocks:** a new `LiveTurnBlock` starts when the speaker changes.
  - Header: `SpeakerBadge` plus the start time (`mm:ss`, `--text-secondary`).
  - Body: committed text at `--font-size-body` and `--line-height-body`, at most
    `--measure-prose` wide, with the tail appended in `--text-secondary` (P1).
  - The tail is one `<span class="tail">` whose text is replaced on each `partial`. Committed
    text is appended to the block's committed text node; it is never re-rendered (tested by node
    identity, §8).
- **Speaker not yet known:** words whose `turn` has not arrived sit in a block with the
  `pending` badge. When the turn arrives, the badge resolves **in place**. This takes ≤ 2 s p95
  per the §3.8 speaker-label target.
- **Settled boundary:** a block is `settled` once all its words are final and its `turn` is
  non-provisional, or once it is more than 10 s behind the live edge.
  - A settled block never splits, merges or moves.
  - Provisional re-assignment can re-split only unsettled blocks. Those are always at the live
    edge, so nothing above the user's reading point jumps.
  - Settled blocks render their text as one text node, with no word spans (§7).
- **Relabel** (`speaker_relabel from→to`):
  - Every badge with `from` changes its label and colour to `to` in place, with a 600 ms `ring`
    (none under reduced motion).
  - Adjacent settled blocks that now share a speaker keep their own headers. Merging them would
    move text.
  - The announcer says `live.speaker.relabeled`, "Speaker 3 is now Speaker 2" (rare: ≤ 1 per
    10 min per §3.8).
- **Gaps:** `degraded{asr_skipped, from, to}` inserts a divider, `live.transcript.gap`: "No live
  text 12:31–12:40. It will be filled in after the session." `partials_skipped` is not shown,
  because it has no user value.
- **Auto-scroll:** `followScroll` live mode.
  - When the user is detached, a floating pill sits bottom-centre: `live.transcript.jumpToLive`,
    "Jump to live", with a "{count} new lines" plural. Pressing `End` inside the log does the
    same.
  - The live edge keeps 25% of the viewport empty below the last line. Text appears at a calm
    reading position instead of at the window's bottom edge.
- **Empty state before the first word:** `live.transcript.listening`, "Listening… start
  speaking." This is calmer than a spinner.

### 3.4 Speakers (`LiveSpeakerRail`)

- **≥ 1024 px:** a 280 px rail on the inline-end side. Below that, a horizontally scrollable chip
  strip above the transcript.
- **Order:** by ordinal, which never changes. The speaking speaker is **highlighted, not moved**.
  Reordering by activity, as video-call tiles do, makes targets jump under the pointer.
- **Each card (`LiveSpeakerCard`):**
  - the badge with `speaking`, which is true while the latest turn of that speaker ends within
    0.8 s of `t`
  - talk time (`mm:ss`) and a thin share bar in `--sp-mark`
  - the identity area (§3.5)
- **Speaking indicator:** the card gets a 2 px `--sp-mark` outline. It is **not announced**,
  because announcing it would be chatter.
- **Renaming a generic speaker:** a "Name this speaker" action on each card opens the existing
  speaker-name combobox (the profiles search). The choice is applied as in §14.3: held until the
  draft exists, then `PUT` and `pin`.

### 3.5 Identity display (D17, P3)

| Event | `identity_display` | Card shows | Transcript blocks show |
|---|---|---|---|
| `speaker_identity{unconfirmed}` | `name_unconfirmed` | The name with the unconfirmed tag; **Confirm** and **Not {name}** | The name in the `unconfirmed` badge state |
| `speaker_suggestion{band}` | either | `live.identity.suggestion`, "Might be {name}", with the band in words (`high` → "Strong voice match", `medium` → "Possible match"). The percentage is in the tooltip only. **Confirm** and **Dismiss**. | **"Speaker n" only. A suggestion never appears in the transcript.** |
| Confirm (user) | — | The name, `confirmed` | The name, `confirmed`, everywhere at once |
| Dismiss / Not {name} | — | Back to generic. That profile is not suggested again for this speaker in this session. | Generic |
| `speaker_identity_withdrawn` | — | The shown identity or suggestion disappears at once. A name the **user confirmed** stays, because the user's decision wins, *except* `reason: profile_deleted`, which reverts to "Speaker n". | Same |

- Names come from `GET` on the profile by `profile_uuid` under normal visibility. If a name
  cannot be resolved, the card shows the generic label and no suggestion.
- New suggestions are announced politely once per speaker: "Possible match for Speaker 2".

### 3.6 Session states (every `liveSession` state has one visible treatment)

| State / event | Treatment | Copy key (en) |
|---|---|---|
| `requesting`, `connecting` | The Start button shows a spinner and the label "Connecting…". Capture and the local backup are already running, so no speech is lost. | `live.state.connecting` |
| `busy` (503 or the event) | `LiveNotice` (warning): "All live transcription slots are busy." Actions: **Try again in {n} s**, a countdown from `retry_after_ms`, and **Record now, transcribe after**, which records locally and uploads at stop (the batch path). | `live.busy.title`, `live.busy.retry`, `live.busy.recordOnly` |
| `live` | The normal view. | — |
| `recording_only` | A warning banner: "Connection is slow. Still recording; the transcript will be completed after you stop." The log adds a divider at that time. | `live.recordingOnly` |
| captions `after_session` (DV-9) or no engine for the language | The transcript area becomes an explanatory panel ("Live text is off for this session. Speakers are still tracked, and the full transcript will be ready after you stop."). The rail stays live. The session bar shows the chip "Transcript after session". | `live.afterSession.*` |
| `ending` | The Stop button shows "Saving…". | `live.state.ending` |
| `refining`, `ended` | `LiveEndCard` (§3.7). | `live.end.*` |
| `error` fatal, or the socket lost | `LiveRecoverDialog` (`role=alertdialog`): "Connection lost. Your recording is safe in this browser." **Upload recording** (`/recover`) is the primary action, **Download a copy** the secondary one. | `live.recover.*` |

### 3.7 Ending and the hand-off to the file page

1. **Stop** → `ending` → `ended`. The end card shows the duration, the speaker count, the
   first line of the transcript, and **Open the file** as the primary action.
2. The card's text is "Refining the transcript: speakers, punctuation and timing get a final
   pass." Progress comes from the existing file-status notifications, so there is no new
   channel.
3. The view does **not** navigate automatically, because the user may want to read back. Owner
   question Q3 covers this.
4. **The file page, while batch processing runs, shows the saved live draft transcript** (L4-E's
   checkpoints, already stored as segments), under an info banner: `transcriptView.liveDraft`,
   "Live draft. Refining in progress; this transcript will update when it finishes." When
   refinement completes, the page reloads its segments through the existing notification
   handler. The draft is not editable while the banner shows.

---

## 4. Live caption stage (`LiveCaptionStage`, should-have in L4-F, else follow-up F-1)

This mode is for presenting to a room and for viewers who need large text. It follows BBC
s21.5 and the Netflix line rules.

- **Opening it:** the **Captions view** button opens a full-window overlay (the Fullscreen API
  on request). The background is `--player-scrim-solid` and the text `--player-on-media`, which
  is the black background BBC s8.3 assumes. `Esc` or the **Exit captions** button closes it and
  returns focus to the button.
- **Layout:** 2 lines, bottom-aligned at 10% inset, left-justified (BBC s21.5: live is "justified
  left, not centred"; `text-align: start` for RTL). The line width is ≤ 42 characters for Latin
  scripts and ≤ 68% of the stage width, whichever is smaller. CJK limits come from `rules.py`.
- **Flow:** words appear one by one. Lines **roll up** (BBC: "two lines of scrolling text"); a
  completed line moves up and the oldest disappears. Under reduced motion it is replaced without
  any slide. The tail is shown at 80% opacity, with no style change (P1).
- **Speaker change:** the new speaker starts a new line, prefixed with their label in their
  `--speaker-n-text` tone. This is colour and label together: BBC s21.5 wants colour, and WCAG
  1.4.1 forbids colour alone.
- **Size:** A− and A+ in three steps (`--caption-stage-size-1..3`, new tokens, about 4/5.5/7 vw
  with a clamp), remembered per user. This follows Teams and Meet.
- **Accessibility:** no live region (the main log continues behind it). The stage is
  `aria-hidden` for screen readers and has a visible exit.
- **Follow-up F-2:** a **Pop out** option through Document Picture-in-Picture (Chromium only,
  feature-detected) puts the captions in an always-on-top window over other apps, like Apple's
  floating Live Captions panel.

---

## 5. File view (`/files/[id]`): what exists today and what changes

**Today** (code read 2026-12-06; the docs screenshot is
`docs-site/static/img/screenshots/transcript/file-detail-video.png`. The `v080w2` stack had no
media, so no fresh capture was possible):

- A 1:1 two-column grid that stacks below 1024 px.
- **Left column:** the Video.js 10 player (`components/player/`) with translated controls, the
  speed menu up to 4×, captions from the server WebVTT drawn by `CaptionOverlay` (speaker name
  in `--player-caption-speaker`), PiP, AirPlay, fullscreen and page-wide hotkeys
  (`lib/player/hotkeys.ts`). Below it: the waveform, the actions bar, and the Tags, Collections,
  Analytics and Details panels.
- **Right column:** search, a "Jump to current" button, and the segment list
  (`TranscriptSegmentList`, `content-visibility: auto`, paged): a tinted active segment, click to
  seek per segment, uppercase speaker chips coloured by a name hash, and a low-confidence dot
  below 0.7.

**Keep unchanged** (they are good and tested): the player chrome and its translations, caption
generation and its line rules, `CaptionOverlay`, the hotkey table, segment editing, search,
pagination, overlap groups and the export flows.

### 5.1 Changes, by priority

| # | Change | Why | Lane | v0.8.0 today? |
|---|---|---|---|---|
| F-a | **Active-word highlight** through §2.3: subtle background tint, video by rVFC, audio by rAF, nothing when paused off-screen or the tab is hidden. Off while a search query or an edit is active (the search highlight wins). A **Highlight words** toggle sits in the transcript header and is remembered (default on). | Descript's playback highlight. Reading along with the audio is the core task. | UX-B | must |
| F-b | **Click a word to seek** (§2.3). Segment click stays as it is (timestamp or gutter). | Descript-style transcript navigation | UX-B | must |
| F-c | **Follow playback with an override** (§2.5): the active line sits at one third of the viewport. A user scroll detaches. A **Resume auto-scroll** pill (`transcriptView.resumeFollow`) appears in the same spot as live's "Jump to live". The existing "Jump to current" button becomes that pill's always-visible twin, so no second mechanism is added. | YouTube transcript pattern, WCAG 2.2.2 | UX-B | must |
| F-d | **Speaker colours by ordinal** with `SpeakerBadge` in segment chips (P2). Ordinals come from the speaker-timeline endpoint (§5.3). Until that loads, the order of first appearance among the loaded segments is used. | BBC s8.4, and so a rename never recolours | UX-B | must |
| F-e | **Speaker timeline** under the player (§5.2). | "Who spoke when" as navigation | UX-C | must (compact); expanded lanes should |
| F-f | **Narrow screens (< 1024 px):** the order becomes player → speaker timeline → transcript → panels (CSS grid areas; today the transcript sits below Tags, Collections and Analytics). The player is `position: sticky` at the top with `max-block-size: 40vh`, and the transcript scrolls under it. | YouTube mobile pattern; the transcript is the second thing a user needs, not the sixth | UX-B | must |
| F-g | **Player status overlay** (§5.7). | Coordinate with the playback plan | UX-C | must for "preparing" and "audio only" |
| F-h | **Focus mode** (`t` key, YouTube's theatre key, and a header button): the panels and comments are hidden, and the player plus timeline (60%) and transcript (40%) fill the viewport height. `Esc` exits. | Watching long recordings | UX-B | should |
| F-i | **Caption size** S, M, L, XL (100, 125, 150, 200%) in the player's Captions submenu, remembered. | Teams and Meet; legibility (FCC placement and font size) | UX-B | follow-up F-4 |
| F-j | **Keyboard shortcuts dialog** (`?`), generated from `PLAYER_HOTKEYS`, plus a **Single-key shortcuts** on/off setting. | WCAG 2.1.4. Today's page-wide single-key hotkeys can't be turned off, which is a conformance gap. | UX-B | should (the on/off setting is must: it is an A-level criterion) |
| F-k | **Low-confidence words:** a dotted underline below 0.5, behind a **Show uncertain words** toggle (default off). It reuses the §2.3 Highlight API (`::highlight(ot-low-conf)`), so there are no spans. | Confidence shown subtly and on demand | UX-B | follow-up F-5 |

**Rejected:**
- Dimming words that have already played (noise).
- Bouncing or scaling the active word (vestibular trigger, MDN).
- Reordering speakers by activity.
- An animated "AI" shimmer on partials.
- A colour-coded waveform, which duplicates the timeline and is unreadable with overlapping
  speech.
- Per-speaker caption colours *on the video*: arbitrary video backgrounds break the contrast of
  most of the palette, so the label colour stays the single high-contrast `--player-caption-speaker`
  plus the name. This is how Netflix handles it. BBC colours assume a black box, which the live
  caption stage (§4) has and the video does not.

### 5.2 `SpeakerTimeline.svelte` (`components/fileDetail/`, UX-C)

- **Compact, the default (28 px high):** one track the width of the player, with a bar per turn
  coloured `--sp-mark` and a playhead line in `--text-primary`. Overlapping turns stack as 2 px
  sub-rows.
- **Expanded** (the **Show speakers** toggle, remembered): one lane per speaker, up to 8, with
  the rest grouped under "Others". Each lane is 14 px with a 4 px gap. The lane header is a
  `SpeakerBadge sm`, and talk time sits at the end.
- **Pointer:** hovering a bar shows a tooltip, "Speaker 2 · 03:12–03:40" (the shared tooltip
  primitive, top layer). Clicking a bar seeks to the turn start and resumes following.
- **Keyboard:**
  - Each lane, or the compact track, is one tab stop: a `role="slider"`-free group whose children
    are not tab stops.
  - `←` and `→` jump to the previous or next turn of that lane's speaker (the compact track: any
    speaker) and seek. `Home` and `End` jump to the first and last turn.
  - These keys work only while the timeline has focus, which satisfies WCAG 2.1.4. Each jump is
    announced politely: "Speaker 2, 03:12".
  - **This is the "jump to Dana's next turn" navigation.**
- **Screen readers:** the timeline has an `aria-label`. Talk-time numbers are already in Analytics.
- **RTL:** the time axis stays left-to-right (`direction: ltr`), like the player's sliders (see
  `components/player/CLAUDE.md`), and the labels mirror.
- **Rendering:** one `<canvas>` per view (compact or expanded) at device pixel ratio. A 2-hour
  file has about 2,000 turns, and a canvas keeps the DOM flat. Hit-testing is a binary search on
  the turn starts. The tooltip is DOM.

### 5.3 Backend contract additions (lane UX-W)

1. **`GET /api/files/{file_uuid}/segments?include=words`** adds
   `words: [[start_s, end_s, char_start, char_end], …] | null` to each segment.
   - Offsets are computed server-side against **the text exactly as returned**, after redaction
     for this reader. Words inside a masked span are dropped.
   - `null` when the stored words can't be located in the text in order, for example after a
     user edit.
   - Without `include`, the payload is unchanged.
   - Word text is not repeated, because the client has the text. That makes about 4 numbers per
     word.
2. **`GET /api/files/{file_uuid}/speaker-timeline`** returns
   `{duration_s, speakers: [{uuid, ordinal, first_start_s, talk_s}], turns: [[start_s, end_s, ordinal], …]}`.
   - Turns are segments merged per speaker across gaps < 0.5 s, capped at 20,000 turns.
   - One aggregate query in the repository layer on the existing `(media_file_id, start_time)`
     access path, with a query-plan test.
   - Same access check as `/segments`, plus `ETag` from the transcript's update time.
   - Names are not included; the page already has the speakers list by uuid.
3. Regenerate `backend/openapi.json` and `frontend/src/lib/api/generated/openapi.d.ts` (the
   existing drift hooks).

### 5.4 Keyboard (file view)

The default is **unchanged from today's tested table**:

- Space and `k`: play/pause.
- ←/→: ±10 s.
- ↑/↓: volume.
- `0`–`9`: jump to a percentage.
- `m` mute, `f` fullscreen, `c` captions, `i` PiP, `<` and `>` speed, `L` loop
  (1327 plan, Q2).

New:
- `t` focus mode.
- `?` shortcuts dialog.
- Timeline keys only while the timeline has focus.

All of these go through `PLAYER_HOTKEYS` and the new single-key on/off setting (F-j). Adopting
YouTube's map (←/→ 5 s, J/L 10 s, loop moved to Shift+L) is owner question Q1. It is one table
edit in `hotkeys.ts` and its test.

### 5.5 Playback rate, picture-in-picture

Both are kept as they are: the Video.js speed menu (0.5×–4×) and `i` for PiP. Word highlight
keeps working at any rate because it reads `mediaTime`. In video PiP the transcript highlight
continues on the page.

### 5.6 Captions on the video

Kept: the server WebVTT with `<v Name>` and `<c.speaker>`, line rules per `rules.py`, and
`CaptionOverlay`. The only addition is the caption size setting F-i (follow-up).

### 5.7 Player status overlay (coordination with the playback plan; UX-C)

`PlayerStatusOverlay.svelte` sits inside `PlayerSurface` and covers the media area only. The
transcript, the timeline and click-to-seek stay usable in every state. A seek requested while
playback is "preparing" is queued and applied when the stream is ready.

| Transport state (playback plan) | The user sees | Copy key |
|---|---|---|
| preparing (remux or HLS packaging) | A spinner and "Preparing playback…", then "This can take a moment for long videos" after 5 s. Polite status. | `player.preparing`, `player.preparingLong` |
| audio-only fallback (the video can't be decoded in this browser) | A muted poster frame (or the waveform) and the notice "This browser can't play this video, so you're hearing the audio." Audio controls work. | `player.audioOnly` |
| failed | The existing media error dialog (`PlayerSurface`), unchanged. | existing |

The playback-plan lane owns the state source. This plan owns the visuals and copy. If their
state names differ, the playback plan wins, and UX-C maps them in one `playerStatus.ts`.

---

## 6. What makes it novel, and why each piece is natural

| Idea | The user sees | Justification | Verdict |
|---|---|---|---|
| **Speaker timeline as navigation** | Arrow keys hop between one person's turns; clicking a bar seeks | "What did Dana say?" is the most common question about a meeting. Video editors show tracks, but transcript apps rarely let you navigate by speaker. It uses the plain slider and lane idiom, nothing new to learn. | **Ship** (F-e) |
| **Live → file continuity** | The same badges, colours, numbers, follow pill and highlight on `/live` and on the file page; the live draft is visible until refinement replaces it | P6. Otter-style tools switch to a different view after the meeting; ours does not. | **Ship** (§2, §3.7) |
| **Committed text never moves** | Text you are reading stays still while the tail settles | BBC s21.4 and FCC synchronicity. Many live UIs rewrite whole lines, which is the "jitter" owners complain about. | **Ship** (P1) |
| **Zero-DOM word highlight** (CSS Custom Highlight API) | A smooth karaoke highlight that stays fast on 2-hour files | A standard API instead of 20,000 spans | **Ship** (§2.3) |
| **Calm live edge** (25% empty space, "Listening…") | Text arrives at eye level | Reading comfort | **Ship** |
| **Confidence shown subtly** | A band in words on suggestions; uncertain words underlined on demand | Avoids false precision while staying honest | **Ship** suggestions; words F-5 |
| **Pop-out captions** (Document PiP) | Captions over other apps | Apple Live Captions panel. Chromium only. | Follow-up F-2 |
| Speaker avatars or initials in live | — | No photos exist for generic speakers. Initials of an *unconfirmed* name would make the name look settled. | Rejected |
| Animated waveform per speaker | — | Decoration | Rejected |

---

## 7. Performance budgets (each one is checked in §8)

- **DOM size.**
  - **Live:** settled blocks are one text node each, and only the unsettled blocks (≤ 3) hold
    spans. Blocks use `content-visibility: auto` with `contain-intrinsic-size: auto 96px`. The
    target is **≤ 15 DOM nodes per block**, so a 2-hour session with about 1,200 blocks stays
    under 20,000 nodes.
  - **File page:** keeps the existing `content-visibility` and paging. **No JS virtualisation
    library is added.** virtua (~3 kB) and @tanstack/svelte-virtual were considered and
    rejected. The comment in `TranscriptSegmentList.svelte` explains why: windowing evicts rows
    that search, editing, deep links and the flash all reach by
    `querySelector('[data-segment-id]')`. Live doesn't need it under the node budget above.
    Revisit only if the measured INP on a 4-hour file exceeds 200 ms.
- **Frame budget.**
  - Word highlight updates: **≤ 0.5 ms of script per frame** (binary search plus one `Range`
    swap), no layout reads in the loop, and no work while the media is paused or the tab is
    hidden.
  - Live: every event goes through the reducer (≤ 1 ms per event), and **rendering is coalesced
    to one `requestAnimationFrame` per frame** however many events arrived (partials come at
    about 3–6/s per utterance).
  - No long task over 50 ms during playback or live.
- **Assistive technology:** transcript lines are announced at most once per 2 s, and only when
  the user opts in. Status messages are announced at most once per 5 s per category. Partials:
  never.
- **Bundle:** `/live` and `LiveCaptionStage` are route- and dynamically loaded. `SpeakerTimeline`
  loads with the file route. The root closure is unchanged, and `check-bundle-budget` must stay
  green with no raise.

---

## 8. Tests

**vitest** (red first where marked R; no network; fake `WebSocket` in `$testMocks`):

- `speakerPalette`:
  - The ordinal colour survives a rename (R against `getSpeakerColor`).
  - 9 → tone 1.
  - Every `-text` token is ≥ 4.5:1 and every `-mark` is ≥ 3:1 on `--surface-color` and `--card-bg` in light and dark,
    computed from `theme.css`.
- `wordIndex`:
  - Offsets map correctly for Latin, CJK and RTL text.
  - A non-monotonic or out-of-range input returns `null` (R).
  - `wordAt` is correct at word boundaries.
- `wordHighlight`: falls back to no-op without `CSS.highlights`. A collapsed selection seeks and
  a non-collapsed one does not (R).
- `followScroll`:
  - A user scroll detaches and a programmatic one doesn't (R).
  - Live `newCount` increments only on committed lines.
  - Under reduced motion, `behavior` is `'auto'`.
- `announcer`: 50 calls in 1 s produce 1 announcement; categories coalesce; `alert` is separate.
- `turnBlocks`:
  - Settled blocks never re-split when a provisional turn moves (R).
  - A relabel changes badges and doesn't merge settled blocks.
- `LiveTranscript`:
  - **The committed text node keeps its identity across 20 partials** (R against a re-render).
  - The tail has the `tail` class.
  - The pending badge resolves in place.
- `LiveSpeakerCard`:
  - A suggestion never renders the name in the transcript (R).
  - `withdrawn` removes the suggestion, but a user-confirmed name survives unless the reason is
    `profile_deleted`.
- `LiveStatusBar` / `LiveSessionView`: every state in §3.6 renders its copy key, and `busy` shows
  the countdown.
- `SpeakerTimeline`: turn merging, the arrow keys seek to the next turn of the same speaker, and
  keys do nothing without focus.
- `PlayerStatusOverlay`: each state maps, and a seek while preparing is queued.
- `LiveCaptionStage`: ≤ 2 lines, roll-up order, a speaker change starts a new line.
- The i18n parity check (`npm run check:i18n`), `npm run check`, `npm run test:audit`, and
  `npm run build` (bundle gate).

**Backend** (UX-W): `test_segments_include_words.py` covers:
- offsets index the redacted text
- masked words are dropped
- an edited segment gives `null`
- the default payload is unchanged

`test_speaker_timeline.py` covers merging, the 20k cap, the access-scope 404, the ETag, and the
query-plan test (an index scan on the segments access path).

**Pending wave run** (coordinator, once, on the merged tree; not in lanes):

- **e2e:**
  - `backend/tests/e2e/test_live_view_ui.py`, gated by `RUN_LIVE_E2E=1`, using `--with-mock-asr`
    and Chromium's fake audio capture. It covers start → words appear → scroll up → the jump
    pill shows a count → jump → stop → the end card → open the file → the draft banner.
  - `test_file_view_media.py`: click a word, check `currentTime` against the word start (within
    0.25 s); detach and resume follow; timeline arrow keys; focus mode; the narrow layout order
    at 390×844.
- **Accessibility (axe, through `backend/tests/e2e/a11y_lib.py`):**
  - `/live` in setup, live, `recording_only`, end card and caption stage.
  - `/files/{id}` in default, focus mode and narrow layouts.
  - Zero serious or critical findings. A reduced-motion emulation run checks that no animation
    or transition is longer than 0 s.
- **Visual (Playwright screenshots, light and dark × `en` and `ar`):** the same states, compared
  against the screenshots below.
- **Manual browser check on `DISPLAY=:11`:** a real microphone with two people talking for
  3 minutes. Watch for jitter, relabel behaviour, suggestions, and the hand-off. Also play a
  2-hour file in Chrome DevTools Performance and check the frame budget in §7.

**Documentation screenshots**
(`docs-site/static/img/screenshots/live/` and `…/transcript/`, using the `docs-screenshots`
skill):

1. `live/01-setup.png`
2. `live/02-live-two-speakers.png` (tail visible)
3. `live/03-identity-suggestion.png`
4. `live/04-jump-to-live.png`
5. `live/05-recording-only.png`
6. `live/06-caption-stage.png`
7. `live/07-end-refining.png`
8. `transcript/file-detail-video.png` (refreshed, with the word highlight and the timeline)
9. `transcript/13-speaker-timeline-expanded.png`
10. `transcript/14-focus-mode.png`
11. `transcript/15-mobile-stacked.png`
12. `transcript/16-live-draft-banner.png`

Items 2 and 8 are also captured in dark mode and in `ar`.

---

## 9. Lanes (deadline 18:00 today; the plan was written at 12:15)

Every lane works in its own worktree under `.claude/worktrees/`, shares the main checkout's
`node_modules` and `backend/venv` (no `npm ci` in a lane), and runs only light checks:

- `scripts/safe-precommit.sh run --files <touched>`
- the targeted vitest or pytest unit tests
- `npm run check` and `npm run check:i18n`

Every user-facing string goes into all **12 locales**, translated, with `ar` checked in RTL. Each
lane inserts its namespace at its **alphabetical position** in the locale JSON, to keep merge
hunks apart. Before using a package or API, each lane reads its official docs (MDN for the
Highlight API, caret APIs, rVFC, Fullscreen and Document PiP; the Video.js 10 docs for the
player; FastAPI and SQLAlchemy for UX-W) and cites the pages in its file headers.

| Lane | Model / effort | Owns (files) | Must-have today | Follow-up |
|---|---|---|---|---|
| **UX-A**, transcriptCore | sonnet / high | `src/lib/transcriptCore/*`, `src/components/transcriptCore/*`, the speaker and `--highlight-word-bg` tokens in `src/styles/theme.css`, the `noPurple.test.ts` allowlist line | §2 in full. **Commit 1** (tokens, palette, `SpeakerBadge`) should land by about 13:30, so the coordinator can merge it early and L4-F and UX-B can merge `release/v0.8.0` into their lanes. | Migrating the other `getSpeakerColor` callers and deleting `speakerColors.ts` (F-3), if they are not done today |
| **L4-F**, live (already running) | sonnet / high | as in §14.3, plus the † components of §3 and `src/lib/live/turnBlocks.ts` | §3.1–§3.7 (setup, bar, transcript, rail, identity, states, end card, recover) | `LiveCaptionStage` (§4) if it is not done by 16:00 (F-1); Document PiP (F-2) |
| **UX-W**, backend contract | sonnet / medium | the `segments` endpoint and its service/repository, a new `speaker_timeline` endpoint/service/repository, schemas, `openapi.json`, `openapi.d.ts` | §5.3 in full, merged by about 14:30 | — |
| **UX-B**, file transcript and layout | sonnet / high | `src/routes/files/[id]/+page.svelte`, `components/transcript/TranscriptSegmentList.svelte`, `TranscriptDisplay.svelte`, `lib/fileDetail/segmentSync.ts`, `segmentDom.ts`, `lib/player/hotkeys.ts` (the setting only), the shortcuts dialog | F-a, F-b, F-c, F-d, F-f, the F-j on/off setting. F-c and F-f start at once; F-a and F-b start after UX-A and UX-W merge. | F-h focus mode and the F-j dialog if they are not done by 16:00; F-i (F-4); F-k (F-5) |
| **UX-C**, timeline and player status | sonnet / medium | `components/fileDetail/FilePlayer.svelte`, `SpeakerTimeline.svelte`, `lib/fileDetail/speakerTimeline.ts`, `components/player/PlayerStatusOverlay.svelte`, `lib/player/playerStatus.ts` | F-e compact, F-g ("preparing" and "audio only"). The component is built against §5.3 and wired once UX-W merges. | Expanded per-speaker lanes, if they are not done by 16:00 |

- **Merge order:** UX-A commit 1 → UX-W → UX-A rest → L4-F → UX-C → UX-B. An opus reviewer
  checks each lane against §1 (P1–P7) and the standards in §11 before its `--no-ff` merge.
- **One test wave** at about 16:30 on the merged tree, covering the §8 pending list.
- Reds go back to one lane.

---

## 10. Owner questions (the defaults apply until answered)

- **Q1.** Should the file player switch to YouTube's keys (←/→ 5 s, J/L 10 s, loop on Shift+L),
  replacing the 1327 Q2 default? *Default: today's table is unchanged.*
- **Q2.** Should starting a live session require a recording-consent checkbox, or is the notice
  text enough? *Default: the notice only.*
- **Q3.** After Stop, should the view go to the file page automatically? *Default: no; the end
  card has an **Open the file** button.*
- **Q4.** Under `name_unconfirmed` (D17), should HIGH voiceprint names show in the transcript
  blocks (marked "unconfirmed") or only in the speaker rail? *Default: both, with the marking.*

---

## 11. Standards applied, and how each is checked

| Standard | How it is checked |
|---|---|
| Thin frontend, no API calls in presentational components | Review question; `transcriptCore` is pure, which unit tests enforce |
| Tokens only, light/dark parity, no purple outside the data allowlist, logical properties | `guard-style-literals`, `theme-parity.test.ts`, `noPurple.test.ts`, the contrast test in §8 |
| Type and weight rules (`--font-weight-medium` for badges, body 400, nothing 700) | `typography.test.ts`, review |
| i18n in 12 locales, RTL `ar` | `check:i18n`, the `ar` screenshots in the wave |
| WCAG 2.2 AA (1.4.1, 1.4.11, 2.1.4, 2.2.2, 2.3.3 where practical, 4.1.3) | axe in the wave, plus the unit tests for the announcer, follow controller and focus-only keys |
| Bundle budget | `check-bundle-budget` in `npm run build` |
| Backend: SQL only in the repository, one query, an index-backed plan, contract generated from code | `test_speaker_timeline.py` query-plan test, the OpenAPI drift hook |
| Tests that can fail | Every R test watched red first; `audit-tests` / `test:audit` |
| Never auto-apply speaker identity | The `LiveSpeakerCard` R test; review question |
