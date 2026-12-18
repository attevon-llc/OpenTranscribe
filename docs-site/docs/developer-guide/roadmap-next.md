---
title: "Release themes: v0.8.0 and v0.9.0"
description: Theme, goal and exit criteria of the native-inference release and the federal government and FIPS release.
---

Part of [Release themes](./roadmap.md). The live issue view is the generated [Roadmap](/roadmap).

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
