---
title: "Release themes: shipped releases"
description: The themes and exit criteria of v0.5.0 through v0.7.0, kept as the record of what each was for.
---

Part of [Release themes](./roadmap.md). The live issue view is the generated [Roadmap](/roadmap).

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
