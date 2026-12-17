---
title: "Speaker voiceprint upgrade"
description: The 0.7.0 voiceprint upgrade replaced the manual v3 to v4 migration; where to find it and what to do about an install still holding v3 voiceprints
sidebar_label: "Speaker voiceprint upgrade (replaces the v3 to v4 migration)"
---

This page is about the stored **speaker voiceprints**, not the semantic-search embedding model
(that one is in [Neural search setup](./neural-search-setup.md)). The UI calls the tab **Speaker
Embedding System**.

**The manual v3 to v4 migration of earlier releases no longer exists.** Extraction is no longer started from
that tab: the engine does it. Every
voiceprint is now computed by the engine (`ot-engine`) with the pyannote community-1 speaker model
into the `speakers_v5` index, and the first 0.7.0 start upgrades whatever an older release left
behind (v3 with 512 dimensions, or v4 with 256) in the background:

- What happens, what keeps working meanwhile, how to pause or throttle it, the review queue and
  the one-way warning are on [Upgrading to 0.7.0](../operations/upgrading-to-0-7-0.md#voiceprint-upgrade).
  **Take the database and OpenSearch backups described there first.**
- Admins follow it on the **Voiceprint upgrade** admin page. The **Speaker Embedding System** tab still reports the stored mode and counts.

For how the alias and the consistency repair work, see
[Speaker index aliases](../developer-guide/speaker-index-aliases.md).
