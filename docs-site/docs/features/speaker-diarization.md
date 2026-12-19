# Speaker Diarization

OpenTranscribe identifies different speakers and segments audio by "who spoke when". Speakers can be detected on this server, by the cloud provider that transcribes the file, or by a separate cloud service; you choose which.

## Where speakers are detected

Transcription and speaker detection are two separate choices. Which model transcribes a file is set under **Settings → Transcription**; who detects its speakers is set under **Settings → Speaker Identification → Speaker Detection**. Any pairing works on a full deployment, with the limits listed below.

### The Speaker Detection options

| Option (as shown in Settings) | What happens |
|---|---|
| **Automatic (recommended)** | The default. See the rules below. |
| **Always on this server's GPU** | Speakers are detected on this server, whichever model transcribes. Not available on a lite deployment. |
| **pyannote.ai cloud service** | The audio is sent to the hosted pyannote.ai service, with the built-in model or a cloud provider. Needs your own pyannote.ai API key, and pyannote.ai bills that key for every file. This is not the PyAnnote engine that can run on this server. |
| **Off (one speaker for the whole recording)** | No speaker detection. Every segment is assigned to one speaker, and speaker profiles and cross-file matching do not run. |

The fifth choice is **Another provider's speaker detection**: a saved cloud transcription provider used only for its speakers (it needs the capability that lets users save their own providers, and only providers that return speakers are listed). That provider transcribes the whole file again with speaker detection on; OpenTranscribe keeps only its speaker turns and throws its text away. **The provider still bills a full transcription of every recording and receives the audio**, so the card and the pipeline summary warn about this before you save. If you pick the same provider and model that already transcribes the file, its own speakers are used and nothing is billed twice.

### Automatic rules

- **Built-in model** (including the lightweight CPU models): speakers are detected on this server.
- **Cloud model that returns speakers**: that provider's own speaker labels are used. Nothing else runs.
- **Cloud model that returns text only**: on a full deployment, this server detects the speakers after the transcript is saved. On a lite deployment this is refused with a message asking you to choose pyannote.ai or another provider for speaker detection.

Which cloud models return speakers, and which combinations are valid on each deployment, are listed on [Deployment variants](../installation/deployment-variants.md#which-cloud-providers-return-speakers) (see also [which combinations are valid](../installation/deployment-variants.md#which-combinations-are-valid)).

### When detection runs

- **Inside transcription.** With the built-in GPU model and this server's engine, speakers are detected in the same task, right after the words. With a cloud provider that detects speakers itself, its labels arrive with the transcript. With a cloud transcription provider and a cloud speaker detector (pyannote.ai or another saved provider), both requests run side by side.
- **After the transcript is saved.** In every other pairing (for example a cloud transcript with this server's engine, or the built-in model with pyannote.ai), speaker detection runs as a separate step once the transcript is stored. If a cloud speaker detector fails at that point, the transcript is kept without speakers and the reason is recorded; nothing silently falls back to another detector.

### How speakers are matched to the words

The speaker turns are merged onto the transcript in one place, by timing:

- If the transcription model returns **word timestamps**, each word gets the speaker who was talking at that moment.
- If it returns **segment timestamps only**, each segment gets one speaker. A speaker change inside a segment is then not detected, and the pipeline summary shows a warning.
- If it returns **no timestamps at all**, speakers cannot be placed. Choosing speaker detection with such a model is refused with a clear message; pick a model with word or segment timing, or turn speaker detection off.

Word timestamps come from the transcription model itself (for the built-in models, Whisper's alignment heads or Parakeet's token times), and cloud timestamps are used as the provider returns them. An optional forced-alignment pass can re-time words for the languages an administrator lists; see [Transcription](./transcription.md#where-word-times-come-from).

### Voiceprints are always computed on this server

Whoever detects the speakers, the voiceprints used for cross-file matching and speaker profiles are computed on this server, never taken from a vendor. They come from one interface: computed by the engine's `Embed` call.

### Lite deployments

A lite deployment has no local speaker detection. Use a cloud model that returns speakers (with **Automatic**), the **pyannote.ai cloud service**, another saved provider used only for speakers, or **Off**. **Always on this server's GPU** is refused there. Voiceprints are still computed on the lite server's CPU.

### Which engine runs on this server

Speaker detection on this server is done by the Rust engine (`ot-engine`), the only local engine. It runs in every stack with no flag to turn it on or off; if it is missing or not ready, a diarization task fails with a clear error and is retried. Setup, GPU assignment and model provisioning (`./scripts/ops/download-models.sh`, `./opentr.sh engine healthcheck --ready`) are in [Engine](../operations/engine-preview.md). How it works internally (VAD, segmentation, embeddings, clustering, gender model) is in [Diarization internals](../developer-guide/diarization-internals.md).

### Seeing the plan before you upload

**Settings → Processing pipeline** is a read-only view of how your next file will be processed: transcription, speaker detection, speaker identification and AI features, where each runs (this server or a named cloud vendor), whether audio leaves the server, and every problem with a link to the tab that fixes it. A choice that cannot run is refused when you save it, and a file whose plan cannot run fails before any work starts, with the same message. The Speaker Detection card uses the same labels as the model pickers (*Speakers included* or *Text only*; *Word timing*, *Segment timing* or *No timing*; *Speakers via adapter (extra billing)*); see [What the labels mean](./cloud-asr-providers.md#what-the-model-labels-mean).

![/settings > Speaker Identification > Speaker Detection: Automatic selected and the option list](/img/screenshots/settings/settings-speaker-detection.png)

## Speakers, profiles and matching

Each speaker gets a 256-dimension voiceprint, always computed on this server, which drives cross-file matching: a speaker whose voiceprint matches an existing profile at 75% or more gets that profile's name; below 75% no name is applied. Naming, merging, splitting, verification status and analytics are in the [Speaker Management Guide](../user-guide/speaker-management.md). Speaker names suggested by an LLM are never applied automatically. Voiceprints live in versioned OpenSearch indices behind the `speakers` alias; see [Speaker index aliases](../developer-guide/speaker-index-aliases.md).

### Speaker count

There is no speaker-count setting. Diarization detects any number of speakers itself, from voice embeddings and a similarity threshold.

### Overlapping speech

When several people talk at once, overlapping segments are highlighted in the transcript, the dominant speaker is shown first and the others with reduced emphasis, and each overlap carries an `overlap_confidence` (0-100) and its duration in milliseconds.

### Speaker attributes

![/settings > Speaker Identification > Voice Attributes: Both switches](/img/screenshots/settings/settings-speaker-voice-attributes.png)

Under **Settings → Speaker Identification → Voice Attributes** you can switch on or off **Enable speaker attribute detection**, **Predict gender from voice** and **Show predictions on speaker cards**. Gender is an estimate from voice, always labelled as one, and is never used to name a speaker. A switch-off at the deployment or organization level takes precedence over a user's own setting.

The same tab has **Suggest speaker names automatically with AI**. When it is on (the default) and an AI provider is configured, the transcript text is sent to that provider after transcription to suggest names. It works independently of attribute detection and does not affect the manual suggest button.

### Turning speaker detection off

Choose **Off (one speaker for the whole recording)** under **Settings → Speaker Identification → Speaker Detection**. The transcript is still produced; use it for dictation, voicemail or single-speaker recordings. The upload API also accepts a per-file `disable_diarization` flag; the upload dialog has no per-file switch. There is no server-wide variable for this: the setting decides.

### pyannote.ai cloud diarization

Each user saves their own pyannote.ai API key under Settings → Speaker Identification → Speaker Detection (shown when users may bring their own provider keys), then chooses *pyannote.ai cloud service*. The key is stored encrypted and is never shown again. With the built-in model it runs right after the transcript is saved; with a cloud provider it runs beside transcription. Choosing it without a saved key is refused. If the cloud service fails, the transcript is kept without speakers and the reason is recorded on the file's speaker-detection task; there is no silent fallback to this server, so re-run speaker detection once the service is back.

### Re-running speaker detection

The reprocess dialog's **Re-diarize Only (v4)** stage re-runs speaker detection on the existing transcript without transcribing again. It uses your **current** speaker-detection choice, not the one the file was first processed with:

- **pyannote.ai cloud service** or another saved provider: that service detects the speakers again.
- **Automatic**, **Always on this server's GPU** or **Off**: this server's engine runs, because a transcription provider's own speakers cannot be fetched again without transcribing again.
- On a lite deployment, a choice that would run this server's engine is refused before anything is cleared.

It needs a completed transcript with word-level timestamps.

### Stored setting values

For API clients: the choice is stored per user as `diarization_source` on `GET/PUT /api/user-settings/transcription`: `provider` (Automatic), `local` (this server), `pyannote` (pyannote.ai), `asr_config` (another saved provider, named by `diarization_asr_config_uuid`) and `off`. Unrecognized values and combinations that cannot run are refused with a message. The plan is readable at `GET /api/user-settings/pipeline`.

## Troubleshooting

- **Too many speakers:** improve audio quality, then merge the duplicates in the speaker editor.
- **Too few speakers or poor separation:** similar voices, noise or a single microphone for several people limit separation; use better microphones and correct labels by hand.
- **Speaker detection fails on this server:** check the engine is ready (`./opentr.sh engine healthcheck --ready`); see [Troubleshooting](../installation/troubleshooting.md).

Boundary errors where a word lands on the wrong speaker are handled by [Boundary correction](./boundary-correction.md).

## Next steps

- [Speaker Management Guide](../user-guide/speaker-management.md)
- [First Transcription](../getting-started/first-transcription.md)
- [LLM Integration](./llm-integration.md)
