---
---

# Content Redaction (PII, Profanity & Toxicity)

OpenTranscribe can automatically detect and mask **personally identifiable information
(PII)**, **profanity**, and **toxic language** in your transcripts — similar to the
moderation features in commercial services like Amazon Transcribe.

A core principle: **the full original transcript is always kept in the database.**
Redaction is a *read-time* transform — masking is applied when the transcript is viewed
or exported, never by destroying data. An authorized owner can always toggle back to the
original (unless an administrator has forced a category for compliance).

Redaction is **opt-in (off by default)** — it adds a moderation scan after transcription
and delays the transcript display until the scan completes, so each user enables it
explicitly in **Settings → Privacy & Redaction → Content Redaction** (administrators can force it for everyone).
Detection only runs for users who have it enabled.

## How it works

1. **Detect once, cache forever.** When redaction is enabled and a transcription
   completes, a background job on a dedicated CPU service scans every segment once and
   stores *redaction spans* (which characters to mask, and why) on the transcript. Once
   cached, changing categories or switching the mask style is **instant and never
   re-scans**. (If you enable redaction later, the scan runs the first time you open the
   file.)
2. **Mask at read time.** Whenever the transcript is shown (UI), exported (TXT, JSON, CSV, SRT, VTT, Markdown, Word, PDF)
   or surfaced in search snippets, the cached spans are applied
   with your chosen style. This is microsecond-fast and requires no models.
3. **Owner reveal.** The file owner (and admins) can flip **"Show original"** to view the
   un-redacted transcript. Categories an administrator has *forced* stay masked even then.

**Display while scanning.** When redaction is enabled, the transcript is **withheld until
the scan finishes** so there is never an un-redacted display window. The file page shows a
live **"Redacting…" status chip** and, the moment detection completes, a WebSocket event
**auto-loads the redacted transcript** — no refresh needed (same pattern as speaker/gender
enrichment). Detection is fast (see Performance), so this is typically seconds.

## The detectors & models

Redaction combines **rule-based** detection (instant, deterministic) with **lightweight
ML** (for things rules can't catch, like names). You can enable/disable each detector in
**Settings → Privacy & Redaction → Content Redaction**.

| Detector | Method | Model / technique | Speed (CPU) | Notes |
|---|---|---|---|---|
| **Profanity** | Wordlist + regex | Curated English list, word-boundary matched | ~0.06 ms/seg | Custom words & allowlist are per-user, applied at read time |
| **Structured PII** | Regex | [Microsoft Presidio](https://github.com/microsoft/presidio) pattern recognizers (email, phone, SSN, credit-card, IBAN, IP) | sub-ms | Deterministic; credit cards validated with the Luhn check |
| **Names / orgs / locations** | NER | [spaCy](https://spacy.io) `en_core_web_sm` (default) | ~8 ms/seg | Fast, light, bundled with Presidio |
| **Names (enhanced, opt-in)** | Zero-shot NER | [GLiNER](https://github.com/urchade/GLiNER) — [`knowledgator/gliner-pii-base-v1.0`](https://huggingface.co/knowledgator/gliner-pii-base-v1.0) | ~130 ms/seg (CPU) / ~5–15 ms (GPU), versus ~8 ms for spaCy | Higher accuracy on diverse/non-Western names; off by default for speed |
| **Toxicity** | Text classification | [`unitary/toxic-bert`](https://huggingface.co/unitary/toxic-bert) (English), [`unitary/multilingual-toxic-xlm-roberta`](https://huggingface.co/unitary/multilingual-toxic-xlm-roberta) (multilingual) | ~8 ms/seg (batched) | Segment-level flag (toxic / obscene / threat / insult / identity-hate) |
| **LLM (optional)** | Generative | Your configured LLM provider | provider-dependent | Catches context-dependent cases; off by default |

**Where the models run (v0.8.0).** Every model in this table except the LLM runs in the
engine, OpenTranscribe's Rust inference service: the Presidio recognizers and the spaCy
`en_core_web_sm` pipeline are ported to Rust and return the same spans v0.7.0's Python
analyzer did (measured span-for-span on the parity sets), GLiNER is the engine's span model,
and the toxicity classifiers are engine encoders. The backend sends text and caches the spans;
nothing is loaded in the API or the `celery-redaction` worker. If the engine does not serve a
detector (for example GLiNER enabled but its model not installed), the scan finishes and
reports that detector as **skipped**, and every masker that relies on it withholds text rather
than sending it on unexamined. It never falls back to a weaker detector silently.

## Performance

Measured **CPU-only** on v0.7.0's in-process Python detectors, ~12-word segments
(representative of diarized speech); the engine's own numbers are being measured for v0.8.0.
Redaction runs in the background on a dedicated, horizontally-scalable service, so it never
blocks transcription.

| Configuration | Per segment | Realtime factor | 4.7-hour file |
|---|---|---|---|
| **Fast default** (regex PII + spaCy NER + batched toxicity) | **16 ms** | **259×** | **~65 s** |
| Enhanced (GLiNER names enabled, CPU) | 145 ms (about 9× the default) | 29× | ~10 min |

So a nearly **5-hour** recording is fully scanned in about **a minute** with the default
configuration. Enabling GLiNER trades speed for higher name-recall; on an engine with a GPU
it runs at a few milliseconds per segment.

You can reproduce these numbers:

```bash
docker exec opentranscribe-celery-redaction \
    python -m app.scripts.benchmark_redaction --segments 500 --hours 0.58
```

### Tuning

Redaction scans run on their own `celery-redaction` worker at low OS priority and a concurrency
of 2; the worker sends each scan's segments to the engine at its **bulk** admission class, so
interactive work (a segment edit, a search page, a chat answer) is served first. The worker's
knobs are `REDACTION_CONCURRENCY`, `REDACTION_NICE` and `REDACTION_PII_USE_GLINER` (the
default of the admin GLiNER toggle); see
[Environment variables](../configuration/environment-variables.md). The models' device, threads
and batching are the engine's configuration (`[text]` in the engine config), not the worker's.

- **No GPU for the worker.** The `REDACTION_DEVICE`, `REDACTION_GPU_DEVICE_ID`,
  `REDACTION_MIN_FREE_VRAM_GB`, `REDACTION_TORCH_THREADS` and `REDACTION_PII_WORKERS` variables
  were removed in v0.8.0; remove them from an existing `.env` (they are ignored).
- **Fast versus enhanced names.** Structured PII is always exact regex. GLiNER (admin opt-in, Settings,
  Privacy & Redaction, Redaction Policy) improves recall on diverse and uncommon names and also
  detects addresses; it affects new transcripts, and **Re-scan all files** applies it to existing ones.
- **Distributed deployments** can run `celery-redaction` on its own node and add replicas; scaling is
  an infrastructure change only.

## Language support

Detection runs in the transcript's language. Coverage today:

- **Profanity & PII (names):** English.
- **Structured PII (email/phone/SSN/credit-card/…):** language-independent (regex).
- **Toxicity:** English (`toxic-bert`) plus `es, fr, it, pt, tr, ru` via the multilingual model.

If a transcript's language **isn't supported** by a detector, that detector is **skipped**
for the file and you're **notified** — nothing is silently mis-scanned. The supported
languages are shown in **Settings → Privacy & Redaction → Content Redaction**.

## Settings

### Per-user (Settings → Privacy & Redaction → Content Redaction)

Off by default (opt-in). Each user controls, for their **own** uploads:

- Enable/disable redaction and individual detectors
- Which categories to redact (profanity, PII, toxicity, custom)
- Which PII entity types to mask
- **Mask style:** `[CATEGORY]` label (default), asterisks `****`, first-letter `f***`, or blurred text (hover to reveal)
- Custom words to redact + an allowlist (never redact)
- Toxicity sensitivity threshold
- Whether to mask before sending to AI/LLM features. A model running on your own infrastructure receives unmasked text unless an administrator mandates masking; remote providers receive masked text even when you have redaction off, unless an administrator has switched that floor off (see [LLM integration](./llm-integration.md#what-reaches-the-provider))
- Whether exports are censored by default

### Admin governance (Settings → Privacy & Redaction → Redaction Policy)

Administrators can **force** redaction for everyone (compliance floor). Forced categories
cannot be disabled by individual users — they may only add *more* redaction. Admins can:

- Force PII / toxicity / profanity redaction org-wide (individually)
- Mandate censored exports (no user can export the original)
- Switch the remote-provider masking floor (**Mask personal information before remote LLM providers**, on by default) off, which lets a remote provider receive text a user has not redacted
- Mandate masking before every LLM provider, including self-hosted ones. Without it, remote providers receive masked text through the floor above, and a model that runs on your own infrastructure receives the transcript unmasked
- Re-scan all existing files (e.g., after a model upgrade)

Word and PDF exports follow the same rules as every other format, with one difference in
timing: they are built by a background job, so the policy is read **when the job runs**, for the
person who asked for the export, not when the button was pressed. If the mandate is switched on
in between, the document is masked. If your policy masks text and the file's redaction scan has
not finished, the export is refused with a message to try again (it never falls back to the
original text), and if the policy cannot be read at all the export is withheld. A document
header says **Redacted** whenever any text in it is masked. An administrator's non-owner reveal
is not offered for Word and PDF, because it applies to a live request that a background job does
not have.

## Masking the audio

Redaction applies to the **transcript text** (the transcript view, summaries, search snippets,
chat context and text exports). It changes the **recording** only when audio masking is on.

Turn on **Mask the audio too** in Settings → Privacy & Redaction → Content Redaction (an administrator can require it
for everyone in Redaction Policy). The passages your policy redacts are then **muted**, or
replaced by a **1 kHz tone**, in the audio you play and download:

- Each redacted passage is silenced from 150 ms before its first word to 150 ms after its last,
  and passages closer than 300 ms are joined, because word timings are estimates. Toxicity is
  scored per segment, so a toxic segment is silenced whole. A segment you edited, or whose word
  timings are missing, is silenced whole as well rather than guessed at.
- A redacted copy is prepared the first time you open a file with redacted passages (AAC in an
  M4A, or an MP4 whose picture is copied untouched). While it renders, an administrator's mask
  blocks playback ("Preparing redacted media"); your own opt-in offers the original instead.
- Only the audio track that was transcribed is kept. Other audio tracks, subtitle streams,
  chapters and container metadata are left out of the copy, because they were not transcribed
  and cannot be masked.
- The owner can reveal the categories that are not admin-forced (audited); with **Mandate
  censored exports** on, downloads are never revealed. Downloading a masked recording always
  gives the masked copy, in M4A or MP4, whichever format you asked for; the burned-in subtitle
  video is refused while the audio is masked.
- The speaker preview plays the masked copy; until it is ready there is no preview.

What audio masking does **not** cover:

- **Video:** the picture is unchanged, including any text or face visible in it.
- **A reader who did not opt in:** without the setting (or an administrator's requirement) the
  original audio is played and downloaded, and the player says "Audio is not redacted" under
  the redacted transcript.
- **Detection misses:** only what the detectors found is silenced.

If a recording must not be heard or seen in full, restrict who can access the file.

## Privacy & security

- The original transcript is **never modified** — masking is read-time only.
- Redaction is **server-enforced**: the API returns masked text by default; revealing the
  original requires being the file owner (or an admin) and is **written to the audit log**.
- Non-owners with shared access can never reveal originals; admin-forced categories are
  non-overridable.
- Local models keep data on your infrastructure. Whether text is masked before an LLM sees it depends
  on where the model runs; see [LLM integration](./llm-integration.md#what-reaches-the-provider).
- **Disclaimer:** like all automated detection, redaction is not guaranteed to catch every
  instance of sensitive data. Review redacted output before sharing externally. It does
  not by itself satisfy de-identification requirements under laws such as HIPAA.

## References

- [Microsoft Presidio — PII detection & anonymization](https://github.com/microsoft/presidio)
- [GLiNER (zero-shot NER)](https://github.com/urchade/GLiNER) · [paper](https://arxiv.org/abs/2311.08526) · [model](https://huggingface.co/knowledgator/gliner-pii-base-v1.0)
- [spaCy NER](https://spacy.io/usage/linguistic-features#named-entities)
- [Detoxify](https://github.com/unitaryai/detoxify) · [toxic-bert](https://huggingface.co/unitary/toxic-bert)
- Amazon Transcribe: [toxicity](https://docs.aws.amazon.com/transcribe/latest/dg/toxicity.html) · [PII redaction](https://docs.aws.amazon.com/transcribe/latest/dg/pii-redaction.html)
