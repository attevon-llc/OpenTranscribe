---
---

# Speaker Management

OpenTranscribe provides powerful speaker diarization and management features to identify and organize speakers across all your media files.

## Speaker Diarization

**Automatic speaker detection** identifies different speakers and segments audio by "who spoke when". It is on by default.

### Choosing who detects speakers

Speaker detection is chosen separately from transcription, under **Settings > Speaker Identification >
Speaker Detection**: **Automatic (recommended)**, **Always on this server's GPU**, **pyannote.ai cloud
service**, **Another provider's speaker detection** or **Off (one speaker for the whole recording)**.
What each option does, the timing rules and the lite limits are on
[Speaker Diarization](../features/speaker-diarization.md#where-speakers-are-detected). Detecting on
this server needs the engine's speaker models (`./scripts/ops/download-models.sh`, no account or token
needed); see [Engine](../operations/engine-preview.md).

### Turning Speaker Detection Off

Choose **Off (one speaker for the whole recording)** for dictation, voicemail or single-speaker audio.
Every segment gets one speaker, and profiles and cross-file matching do not run for those files. The
upload dialog has no per-file switch.

### Re-detecting Speakers

To detect speakers again without re-transcribing, open the file's reprocess dialog and choose **Re-diarize Only (v4)**. It uses your **current** Speaker Detection choice: pyannote.ai if you chose it, otherwise this server's engine (a cloud transcription provider's own speakers cannot be fetched again without transcribing again). On a lite deployment, a re-run that would use this server's engine is refused before anything is changed. The dialog currently offers this stage only while your active transcription provider is the built-in model.

## Speaker Profiles

### Creating Speaker Profiles

Speakers are automatically identified as "Speaker 1", "Speaker 2", etc. You can create persistent profiles:

1. Click on speaker label
2. Enter speaker name
3. Save profile

**Auto-profile creation**: When you label a speaker, OpenTranscribe automatically creates a global profile that can be matched across videos.

### Speaker Profile Avatars

Speaker profiles support profile avatars for easy visual identification. Avatars appear throughout the UI wherever speakers are displayed.

### Cross-Video Speaker Recognition

OpenTranscribe compares voice embeddings across files. Matches of 75% similarity or more are linked
automatically, labels carry across files, and a profile lists all its appearances. Profiles are shared
when collections are shared.

### LLM-Powered Identification

An AI suggestion is only ever a suggestion. A speaker's name in search, chat, summaries and
exports comes from a name you typed or verified, or from a voice match to a profile of at least
75% similarity. An AI-suggested name never replaces the speaker label on its own, however
confident it is: it appears in the speaker editor with its confidence, and the speaker takes the
name only when you accept it.

If an LLM is configured, it suggests names from conversation context, topics and roles.

## Global Speakers Page

The dedicated **Speakers** page (the **Speakers** link in the top navigation bar) provides a centralized view of all speaker profiles and clusters. It has three tabs: **Clusters**, **Profiles** and **Review**.

### Profiles Tab
- Browse all named speaker profiles
- View appearance count across files
- Edit names, avatars, and details
- Delete or merge speakers

### Clusters Tab
- **Pre-clustering** (computed by the engine) groups unnamed speakers by voice similarity
- Review suggested clusters and **Promote to Profile**, **Merge**, **Split** or **Delete** them
- **Play/pause audio** directly from cluster cards to verify speaker identity
- **Unassign and blacklist** -- remove a mis-clustered segment and prevent it from being re-assigned
- **Outlier analysis** -- identify segments that don't match the cluster well
- Trigger manual re-clustering with **Re-cluster All** when needed. Its similarity threshold
  is a raw cosine between 0.5 and 0.95 (default 0.75); a value outside that range is refused.
  A speaker on a file under legal hold keeps its name and profile link during a re-cluster.

### Review Tab
Speakers waiting for a decision, each with a suggestion from a profile match, a voice match or an AI suggestion, and a voice sample you can play. Use **Accept** (A), **Skip** (S) or **Assign to profile…**; a suggestion changes the speaker only when you accept it.

![/speakers > Review: Voice review queue with a needs-sample chip](/img/screenshots/speakers/speakers-review-tab.png)
![Review tab listing speakers waiting for a decision with a Skip button and keyboard shortcuts](/img/screenshots/speakers/speakers-review-tab.png)

### What removing a speaker removes

A cluster and a profile each store an average of their members' voices. When a speaker is
deleted, merged into another, unassigned or split out of a cluster, or moved to a different
profile, every cluster and profile it belonged to is rebuilt from the members that remain, so
the removed voice is not kept inside the average. A cluster left with nobody in it is deleted.
Deleting a profile removes its name from the speakers and cluster it was applied to, unless you
had given a speaker a different name yourself. If the search service is unavailable and the
cleanup cannot finish, the app reports an error (the change itself is saved) and logs it for
repair.

### What unassigning a speaker means

Unassigning a speaker from a cluster tells OpenTranscribe this section is **not that person**. The
speaker leaves the cluster (and its profile, losing the name that came from the profile; a name you
typed is kept), and the cluster's voice average is rebuilt from the rest. With **Prevent from rejoining
this cluster** ticked (the default) the correction is remembered, and nothing automatic puts the
speaker back: upload-time matching, **Re-cluster All**, voice matching, profile and AI suggestions,
merges and reprocessing all honour it. Bulk actions skip a corrected speaker and say so. With it
unticked, later matching may put the speaker back. Automatic matching also never renames a speaker
that already has a name.

To undo a correction, name that one speaker yourself: type the profile's name on it in the
transcript, or use **Accept** or **Assign to profile…** on it in the **Review** tab (an unassigned
speaker appears there). That clears the "not this profile" mark, and the "not the same person"
marks against that profile's speakers, for that one speaker. Bulk actions never clear it.

![/speakers > Clusters: Two clusters with members](/img/screenshots/speakers/speakers-clusters.png)
![Speaker management clusters view with identified speakers across all files](/img/screenshots/speakers/speakers-clusters.png)

Cluster quality and the gender estimate are covered in
[Speaker Diarization](../features/speaker-diarization.md). In short: a cluster almost never holds two
different people (B-cubed precision 0.997 on AMI and ICSI), the usual mistake is one person split across
clusters (fix with **Merge**), and gender badges are labelled AI estimates that can be hidden or switched
off under **Settings > Speaker Identification > Voice Attributes**. Treat clusters as suggestions to review.

## Speaker Analytics

A speaker's statistics include talk time, word count, turns, interruptions, question frequency and, on the Profiles tab, cross-media appearances.

## Managing Speakers

### Edit Speaker Labels

1. Click speaker name in transcript
2. Type the real name in the field at the top of the menu and press Enter (or the check button)
3. Changes apply to all segments

As you type, matching [speaker profiles](#speaker-profiles) are listed under the field; pick one to use that name. A name like `SPEAKER_01` is rejected, because those are reserved for the automatic labels.

The menu's **New speaker for this segment…** option is a different action: it creates an additional speaker and assigns only the segment you clicked to it. Use it when a segment was attributed to the wrong person, not to name the speaker you already have.

![/files/file > Edit Speakers: One name being typed](/img/screenshots/speakers/speakers-editor-panel.png)
![Transcript > speaker menu: Matching speaker profiles listed as a name is typed](/img/screenshots/speakers/speakers-voice-match-suggestions.png)
![Speaker editor showing identified speakers with voice match confidence](/img/screenshots/speakers/speakers-editor-panel.png)

### Jump-to-Timestamp in Speaker Editor

The speaker editor includes jump-to-timestamp links next to each segment ([#147](https://github.com/attevon-llc/OpenTranscribe/issues/147)):

- Click the timestamp badge next to any segment in the speaker editor to jump the media player to that moment
- Useful for quickly verifying speaker assignments by listening to the actual audio
- Works for both named profiles and unnamed clusters

![Speaker editor > Merge Speakers: Target speaker choice and the confirm button](/img/screenshots/speakers/speakers-merge-dialog.png)
### Merge Speakers

If diarization split one speaker into several, open **Merge Speakers** in the speaker editor, select two or more speakers, choose **Merge Selected (N)**, pick the **Target Speaker** to keep and choose **Confirm Merge into \<name>**. All their segments move to that speaker. On the Speakers page, a cluster card also has a **Merge** button.

## Troubleshooting

### All Speakers Shown as "Speaker 1"

**Causes**:
- Speaker Detection is set to **Off** (every segment gets one speaker)
- Single speaker in audio
- Poor audio quality
- For detection on this server: the engine's models are not downloaded (run `./scripts/ops/download-models.sh`)

**Solutions**:
- Check **Settings → Speaker Identification → Speaker Detection**, then re-detect speakers (see [Re-detecting Speakers](#re-detecting-speakers))
- Check audio has multiple speakers
- Check that the engine's models are downloaded ([Docker Compose installation](../installation/docker-compose.md#step-4-download-ai-models-optional-but-recommended))

### Too Many/Few Speakers Detected

**Solutions**:
- Improve the audio; the number of speakers is detected automatically and cannot be set.
- Merge duplicate speakers manually.

## Next Steps

- [First Transcription](../getting-started/first-transcription.md)
- [AI Summarization](./ai-summarization.md)
- [Search & Filters](./search-and-filters.md)
