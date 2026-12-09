---
title: Release Themes
sidebar_label: Release Themes
description: What each OpenTranscribe release is for, and how we know when it is done.
---

# Release themes

**For what is in each release right now, see the [Roadmap](/roadmap).** That page is generated
from the issue tracker, so its issue lists and progress counts are always current.

This page is the part the generated roadmap has no field for: what each release is **for**, and
**how we know it is done**. It deliberately contains no issue lists, no counts and no dates, so
there is nothing on it that can go stale when an issue moves.

Every release has one **theme**, a **goal** in a sentence, and **exit criteria** you can check by
looking at the product and saying yes or no. A release that cannot state its exit criteria is not
a release. It is a pile of issues with a version number on it.

---

## How the version numbers work

OpenTranscribe is pre-1.0 and follows [Semantic Versioning](https://semver.org/). Until 1.0 the
minor number is the unit of release, and each one carries a single theme.

| | Meaning |
|---|---|
| `0.x.0` | A themed release. One goal, stated below. |
| `0.x.y` | A patch on a shipped `0.x.0`. Defects and security fixes only, no new capability. |
| `1.0.0` | The commitment point: a stable API surface, a formal compliance posture, and enough platform breadth to run outside a Linux and CUDA box. |

Three rules keep the numbers honest.

**A release gets one theme, not a date's worth of work.** When a milestone picks up a second
unrelated theme it splits into a new number instead of growing. Version numbers are cheap and
coherence is not, which is why the ladder runs past `0.9.0`. To be clear, `0.10.0` sorts *after*
`0.9.0`. That is correct SemVer, not a typo.

**Themes that land together ship together.** When several themed milestones finish on the same branch,
they are released as one version. Their milestones stay as the record of each theme and are marked
as shipped with that version. The December release is the current example, described below.

**The cadence is fixed. The scope floats.** Releases ship on a regular cadence. A release goes out
with whatever is finished on its date; unfinished work rolls to the next one, instead of the date
floating until the scope is done.

Every issue on the board carries a **Size** (XS to XL), and summed against one maintainer's month
the backlog is far larger than any single release, so each milestone is split in two on the
project board:

- **Ready**: the slice that fits the month, chosen by priority then size. This is the commitment.
- **Backlog**: in the milestone, but expected to roll. Not a promise.

A release is "on time" when its **Ready** slice ships, not when the milestone empties. If you want
more in a release, something else has to come out of the Ready slice.

**Dates come from dependencies, not from ambition.** A release is never dated before one it
depends on. Where a date looks aggressive, argue with the scope rather than the date.

## Between the themed releases: patch releases

A themed `0.x.0` is weeks apart. Dependency updates, security fixes and one-line corrections do
not keep that schedule, and holding them until the next minor is how they rot and pile up into
bundles that are far harder to review and to revert than small frequent ones.

So `0.x.y` patch releases run **between** the minors, on their own rhythm.

**What goes in a patch**

- Dependency bumps, especially security ones. Small and frequent beats large and quarterly: a
  big bundle is not reviewable, and when it breaks something you cannot tell which line did it.
- Security fixes that should not wait for a theme.
- Defect fixes with no schema change and no new capability.
- Documentation and packaging corrections.

**What does not**

- New capability. That belongs to a theme, or the version numbers stop meaning anything.
- Alembic migrations. A patch must be safe to skip and safe to roll back; a migration is neither.
- Anything that changes an interface a user or integration depends on.

**The rule that keeps it honest:** a patch release must be **revertible by pulling the previous
image**. If reverting needs a migration, a data fix, or a config change, it was never a patch and
should not have been numbered as one.

Cutting one uses the same `scripts/release.sh` pipeline as a minor. Nothing is hand-run.

## Requirements every release carries

These are not one release's work. They apply to all of them, and a release is not done until they
hold.

- **Translation.** Any user-facing copy added or changed ships in all **12** locales, with `ar`
  checked in RTL. `npm run check:i18n` enforces key *parity* only: a key present in all 12 files
  with English text passes and ships untranslated. It runs in CI and inside the `frontend-check`
  pre-commit hook, but a commit that touches only locale JSON files does not trigger that hook,
  so run it locally before pushing.
- **Light and dark parity.** Every UI change is looked at in both themes, in a browser. A
  type-check is not a look.
- **The tests could fail.** New tests are watched failing before the fix. `audit-tests.py` and its
  frontend sibling stay at zero unallowlisted findings.
- **Docs move with the code.** A feature that ships without its docs page is not done.

---

## v0.7.0: the December release, three themes in one version

The December release is **v0.7.0**. It carries three themed milestones that were built on one
branch and are tested and published as one version: the **v0.7.0** theme (run it in public), the
**v0.8.0** theme (native inference) and the **v0.10.0** theme (bring your own model, and your own
format). There is no separate v0.8.0 or v0.10.0 release: those two milestones are marked as
shipped with v0.7.0, and the next release after it is v0.9.0. The sections below keep each theme
and its exit criteria, and say for each criterion whether the product meets it today.

What the combined release contains, in one place:

- **Inference.** One native engine (`ot-engine`) is the only model runtime. Transcription (Whisper and
  Parakeet), speaker detection, voiceprints, alignment and redaction detectors all run in it, on the
  GPU or on the CPU. PyTorch, PyAnnote, faster-whisper, CTranslate2, PyAV, NLTK and ExifTool are gone from
  the images.
- **Live and playback.** Live transcription with speaker identification, and on-demand playback of
  formats browsers cannot play (HLS, GPU encoding first, CPU fallback), both served by the engine.
- **Operating it in public.** Inert demo mode, LLM spend limits, alert rules, signed images and update
  downloads, organization trash, per-user hide, delayed erase and content transfer, service tokens.
- **Bring your own model and format.** One registry of LLM providers (Groq, Google Gemini, Google Vertex AI
  and Tinfoil join the existing ones), per-task connections, note templates, transcript import and a
  round-trippable JSON v2 export.

An upgrade from an earlier release is one-way for voiceprints. Read
[Upgrading to 0.7.0](../operations/upgrading-to-0-7-0.md) before you upgrade; it names every change
that can stop an existing install until a setting is adjusted.

---

## v0.5.0, v0.5.1 and v0.6.0: shipped

These releases are out; see the [changelog](https://github.com/attevon-llc/OpenTranscribe/blob/master/CHANGELOG.md)
for what each contained. What they were for:

- **v0.5.0, ship what is already built.** Publish the largest body of finished work (native
  diarization, corpus-scale chat, content redaction, the full identity plane) without adding a
  feature. Its release gates stay the standing bar: both lite image architecture legs published,
  every published image scanned on every architecture leg, and upgrade and fresh-install
  rehearsals passing against the published images.
- **v0.5.1, security and dependency maintenance.** Take the accumulated dependency updates on
  their own, because every dependency change after a rehearsal invalidates the evidence the
  rehearsal produced. "The group is merged" is not the same claim as "the alert is closed": name
  the critical alerts and show each closed by a specific change.
- **v0.6.0, interface polish, and chat measured.** Close the gap between "the capability exists"
  and "a person can find it and use it", and give each default-off retrieval flag a recorded
  measurement and an explicit on-or-off decision.

---

## v0.7.0: Run it in public

**Theme:** operating OpenTranscribe as a service someone else can touch.

**Goal:** with the interface polished, publish an inert public demo so people can see the app and
watch it upgrade, and put in place the things you only miss once strangers are using it.

Going public is what turns several latent gaps into live ones, so they belong here rather than
scattered: **LLM spend is measured but unbounded** (a demo pointed at a metered provider with no
ceiling is how you get a surprise bill), **monitoring is instrumented but inert** (no alert rules
at all, so the disk filling overnight tells nobody), **dependabot does not watch the images
holding the data**, **shell and compose changes skip the tests written to guard them**, and there
is **no frontend performance budget** on the page that is now a first impression.

The demo comes straight after the UI pass on purpose. A demo of an unpolished interface argues
against the project. This release also does the configuration and governance cleanup that makes
hosting one safe.

**Exit criteria, and where they stand**

- The demo cannot be used to exfiltrate data, run up inference cost, or mutate anything that
  persists between visitors. *Met in the software:* demo mode refuses writes and every task
  publish, and an in-process check proves it or reports "not measured".
- Every setting a non-developer needs is reachable from the admin UI, and `.env.example` no longer
  advertises settings nothing reads. *Partly met:* the YouTube policy, voice-activity defaults,
  organization redaction floor, fair-sharing limit and private MediaCMS hosts moved to the admin
  UI, and a test fails on settings nothing reads. A longer list of search and retrieval tuning keys
  is still environment-only and moved to the next patch milestone.
- Published container images are signed and verifiable, and update downloads are checked against a
  signed manifest before anything is installed. *Built; proven when the release is published,* because
  signing happens at publish and the smoke stage verifies the signed digest.
- An upgrade from the previous release has a written guide that names every change that can stop
  an existing install until a setting is adjusted. *Met:* one guide, [Upgrading to 0.7.0](../operations/upgrading-to-0-7-0.md), covers all three themes.
- Privacy and compliance controls (FIPS mode, audit integrity, erasure, legal hold) are documented
  for operators and covered by the release gates. *Met.* Delayed organization erase, trash, hide and
  content transfer ship in this release.
- A published release visibly upgrades the demo instance. *Moved later:* the demo software ships with
  runbooks for hosting it; standing up and operating the public instance is an operations step that
  follows the release and is not part of its artifacts.

---

## v0.8.0: Native inference, and small GPUs

*Shipped as part of v0.7.0.*

**Theme:** get the Python/PyTorch stack out of the inference path.

**Goal:** replace local inference end to end, and prove the result on the cards people actually
have.

These belong in one release because they are one problem. Diarization and transcription both ran
through a resident PyTorch process, and that single fact drove image size, cold start,
CUDA-version coupling and VRAM headroom. Replacing diarization alone leaves the larger half in
place, so this release replaces both with one native engine, then demonstrates the win rather than
asserting it: tuning constants chosen on one card get replaced with measurements.

It also carries the verification backlog of things that can build successfully and test green
while still being wrong, because they could not be exercised on real hardware.

**Exit criteria, and where they stand**

- A 4 GB card completes a full transcribe and diarize run, and the tier is documented on the
  hardware requirements page. *Restated from measurement:* a card with an 8 GB budget runs the whole
  engine at full speed; smaller Whisper lanes bring the floor down to about 6.2 GB at a cost of 1.5 to
  1.8 times the time; a 6 GB card refuses transcription; diarization alone fits a 4 GB budget. A 4 GB
  tier with transcription needs a smaller or quantised Whisper model and is not in this release.
- No PyAnnote code path remains reachable in any deployment shape, including `gpu-scale`,
  `gpu-split` and `lite`. *Met:* the images have no PyTorch, a test fails on any import or
  requirements pin of a removed package, and the `gpu-split` and Blackwell PyTorch images are retired.
- Any replacement transcription engine reports **WER and word-timing accuracy** against the
  current one, not just a speed number. *Met:* the parity scorers report WER, speaker-attributed WER, word
  timing, DER and JER against the previous engine on the same files.
- Language coverage does not regress. *Met by routing:* Parakeet serves the languages it supports and
  Whisper serves the rest, so the 100+ language claim stays with Whisper.
- The speaker-index migration can be **rolled back** on a live install. *Restated:* the voiceprint
  upgrade is one-way, so the requirement becomes a mandatory backup and search snapshot, a clear
  statement that there is no rollback, and an upgrade rehearsal in the release gate. The search chunk
  index does keep versioned indices with an atomic alias swap and rollback.
- Eviction and concurrency defaults cite a **measurement**, not a chosen number. *Partly met:* the
  profile for the tested card is measured; the profiles for the other card classes list values that
  still wait for a measurement row, and the engine's config check reports them.
- Image size and cold-start time are measured before and after, and published. *Image size
  published, cold start not measured yet.* The release-candidate images, built on 2026-12-07 for
  `linux/amd64` and read with `docker image ls` (uncompressed size on disk), were: backend 1.03 GB,
  backend-lite 734 MB, engine 1.01 GB, docs 111 MB. The frontend production image is not in this
  table because its production build failed the bundle-size budget in that run. A re-read of all five
  images at the tagged release, with the frontend, is still to come. The "before" sizes of the
  PyTorch-based images are not recorded.
- **Live transcription holds up under a real meeting, not a file replay**, and live speaker
  identification resolves against existing profiles rather than inventing new ones. *Built, not yet
  proven:* live sessions run in the engine with windowed re-decode for Parakeet and Whisper, a
  dedicated streaming backend for NVIDIA streaming models, online diarization and matching against a
  synced voiceprint index. Session capacity is measured for the re-decode slots of the RTX A6000 only;
  the streaming slots and every other card profile still carry derived, provisional values (see
  [Live capacity](../operations/live-capacity.md)). Live latency beside a running batch job is not yet
  re-measured after the scheduling fixes.
- Every row of the architecture-blocked verification matrix is either verified on real hardware or
  restated with the specific hardware still missing. *Met:* rows were run on the available card and the
  rest are restated with the missing hardware named (other card classes, Blackwell, arm64, multi-card).

Also in this release, beyond the original scope: on-demand playback of formats browsers cannot play
with GPU-first encoding, redaction applied to audio and to burned-in subtitles, scoped revocable service
tokens, search embeddings computed outside OpenSearch behind a parity gate, and a per-file stage timing
waterfall.

---

## v0.9.0: Federal government and FIPS

**Theme:** the compliance posture public-sector deployment requires.

**Goal:** be deployable by an organization whose procurement asks for evidence, not assurances.

**Exit criteria**

- The compliance posture is **evidenced**. An auditor can be handed artifacts, not assertions.
- The standing accepted-risk CVE position is **re-measured** rather than quoted, and the
  accept-or-remove decision is restated against current numbers.

:::warning FIPS module validation currently carries a NO-GO recommendation
Real FIPS *module* validation was investigated and found to be blocked by an architectural problem
rather than an effort problem: three OpenSSL instances end up in one process, and the
`cryptography` wheel embeds its own, so host FIPS mode can never reach it. Read the issue before
planning work against it.
:::

---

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

---

## How to change this page

Do not add issue numbers, counts or dates here. Those live in the tracker and are rendered by
[/roadmap](/roadmap), which is generated.

1. Change the **issue's milestone** on GitHub, and its `Target` on the
   [Roadmap project board](https://github.com/orgs/attevon-llc/projects/1).
2. Run `python3 scripts/generate-roadmap.py` to refresh the committed snapshot. The published site
   regenerates `/roadmap` itself on every docs deploy (`deploy-docs.yml`), and `release.sh bump`
   refreshes the snapshot the docs image ships.
3. Update the theme, goal or exit criteria **here** only if the *meaning* of the release changed.
4. If a milestone has picked up a second theme, **split it into a new number** rather than
   widening its goal statement. New numbers are free.

A release whose exit criteria you cannot write is a release that is not scoped yet.
