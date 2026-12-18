# Chat: code and math rendering, reasoning frame, trace panel

Moved intact from `CLAUDE.md` in the parent folder.

### Code, math and the reading face

- Fences are highlighted by highlight.js (`$lib/utils/chatMarkdownExtensions.ts`, a curated
  language set, **named languages only**: auto-detection re-guesses every streaming tick and
  flips colours). Token classes survive only via `chatMarkdown.ts`'s per-token `CLASS_TOKEN`
  allowlist. `ChatMarkdown` injects each block's header (language label + copy button)
  **inside** the `<pre>`: `{@html}` owns its top-level nodes, so re-parenting them would orphan
  a wrapper per streaming tick.
- Math (`$..$`, `$$..$$`, `\(..\)`, `\[..\]`) is KaTeX with `output: 'mathml'`, so no KaTeX
  CSS, fonts or `style` attributes. KaTeX is lazy-loaded; until it lands the TeX source shows
  in `<code>` and `mathPending()` tells `ChatMarkdown` to render once more. Two sanitizer traps:
  DOMPurify validates unknown attribute VALUES against our http(s)-only `ALLOWED_URI_REGEXP`,
  so MathML attributes must also be `ADD_URI_SAFE_ATTR` or `display="block"` silently vanishes;
  and `<semantics>`/`<annotation>` are dropped as unsafe MathML but their TEXT is kept, so
  `renderMath` unwraps them and moves the source to `alttext`.
- Prose is set in `--font-family` (system text face), not the app's Poppins: Poppins regular
  reads like medium, which is why answers looked bold.
- "Answer length" (`ChatControlsPanel`) shows the real default and ceiling from
  `GET /chat/answer-budget`, computed by the stream's own `resolve_answer_tokens`; an override
  above the ceiling is shown as clamped, never clamped silently.

### `reasoning` frame (collapsible reasoning display)

Shaped identically to `delta` (`{"text": ...}`) but accumulated onto
`message.reasoning_content` — a field kept **strictly separate** from `content`
so reasoning text can never get mixed into the rendered answer. `chat.ts`'s
`applyEvent` also tracks three client-only fields for the live UI —
`reasoningStreaming`, `reasoningStartedAt`, `reasoningDurationMs` — deliberately
none of them named anything with "thinking" in it: `StreamStatus` already has a
value literally called `'thinking'` (see below) that means something unrelated,
and reusing the word here would be read as the same concept. The reasoning phase
ends (freezing `reasoningDurationMs`) on the first `delta` frame, or on
`done`/`error`/an aborted stream if no answer content ever arrived.

### The `trace` frame and its panel (GH #514)

One frame per stage: `{seq, stage, outcome, parent, node_id, detail}`. `detail`
stays a NESTED object rather than spread flat, so a future allowlist key can
never collide with a frame-level one.

Four rules live in `$lib/chat/traceTree.ts`, each because the naive version is
wrong:

- **A leg reports itself TWICE under one `node_id`** — `legs.py` emits a
  `fanned_*` when it starts and a `found` when it finishes. Those collapse into
  ONE node that advances, never two rows; that is also what gives every node a
  pending → resolved transition to animate.
- **Never regress a node's stage** on a late frame, but always merge `detail`,
  so the `plane` from the start frame survives the finish frame's counts.
- **Orphans are parked and re-parented**, never dropped — a fan-out completes
  out of order by design.
- **Never mutate a node in place.** Svelte reactivity keys off object identity,
  and the fold's own tests would pass while the DOM never repainted.

⚠️ **`empty` and `skipped` must never render alike.** They differ by marker
FAMILY (a hollow ring versus a dash), not by fill — a fill difference is exactly
what low-vision and colourblind readers miss, and that pair is the whole reason
the panel exists.

⚠️ **The reveal pacer is what stops a flicker.** On a cached turn all ~16 frames
land inside ~5ms (measured), so revealing each on arrival is a flash, not a
sequence. `$lib/chat/revealPacer.ts` decouples arrival from reveal. Reduced
motion needs THREE fixes: `animations.css` collapses CSS durations, but it
reaches neither a Svelte transition (Web Animations API) nor the pacer (plain
JS).

Escape uses `$lib/actions/escapeKey`, whose `stopPropagation` is load-bearing —
the page listens on `svelte:window` and uses Escape to CANCEL generation, so
without it closing the panel would abort the answer.

Traces are **live only**, so a reloaded conversation legitimately has none. The
panel says "not stored" rather than rendering blank, because a blank panel gets
reported as a bug.
