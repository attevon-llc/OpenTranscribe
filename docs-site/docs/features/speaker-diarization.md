---
---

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

There is no forced-alignment step. Word timestamps come from the transcription model itself (for the built-in model, from faster-whisper), and cloud timestamps are used as the provider returns them.

### Voiceprints are always computed on this server

Whoever detects the speakers, the voiceprints used for cross-file matching and speaker profiles are computed on this server, never taken from a vendor. They come from one interface: computed by the engine's `Embed` call.

### Lite deployments

A lite deployment has no local speaker detection. Use a cloud model that returns speakers (with **Automatic**), the **pyannote.ai cloud service**, another saved provider used only for speakers, or **Off**. **Always on this server's GPU** is refused there. Voiceprints are still computed on the lite server's CPU.

### Which engine runs on this server

When speakers are detected on this server, the engine is the Rust engine (`ot-engine`), the only local engine. Users choose *where* speakers are detected, not which local engine does it. See [Native Diarization Engine](#native-diarization-engine-new-in-v050).

### Speaker-count hints

Your minimum, maximum or exact speaker count is passed to the detector when it can use it:

- **pyannote.ai** honours all three.
- **This server's engine** does not use them: the engine counts speakers automatically and ignores them.
- **A cloud transcription provider's own speakers** honour whatever that provider supports (listed on [Deployment variants](../installation/deployment-variants.md#which-cloud-providers-return-speakers)).

When the detector ignores the hints, the pipeline summary says so.

### Seeing the plan before you upload

The processing pipeline summary in Settings is a read-only view of how your next file will be processed: the transcription step, speaker detection, voiceprints and AI features, where each one runs, and any problem with the combination you chose. It reads `GET /api/user-settings/pipeline`, which API clients can call directly. Saving a speaker-detection choice that cannot run is refused, and a file whose plan cannot run fails before any work starts, with the same message.

## This server's engine

This section describes the engine that runs when speakers are detected **on this server**. The engine runs a reimplementation of the `pyannote/speaker-diarization-community-1` pipeline.

## How It Works

The diagram shows the path when speakers are detected on this server. When a cloud service detects them instead, the speaker turns come from that service and everything from embedding extraction onward still runs here.

```mermaid
flowchart LR
    Audio([Audio Input]) --> VAD[Silero VAD\nVoice Activity Detection]
    VAD --> Seg[PyAnnote\nSegmentation]
    Seg --> Embed[WeSpeaker\nEmbedding Extraction\n256-dim]
    Embed --> AHC[Agglomerative\nHierarchical Clustering]
    AHC --> Gender[Gender\nClassification]
    Gender --> Validate[Cluster\nValidation]
    Validate --> CrossMatch[Cross-Video\nSpeaker Matching]
    CrossMatch --> Profiles[(Speaker\nProfiles)]
    Profiles -.->|optional| LLM[LLM Speaker\nIdentification]
```

### Processing Steps

1. **Voice Activity Detection**: Identify speech vs silence
2. **Speaker Embedding**: Extract voice fingerprints
3. **Overlap Detection**: Find overlapping speakers
4. **Clustering**: Group similar voices
5. **Speaker Assignment**: Label each segment

### Speaker Fingerprinting

Each speaker gets a unique voice embedding:
- 256-dimensional vector
- Always computed on this server, whichever detector found the speakers
- Captures voice characteristics with high precision
- Used for cross-video matching
- Enables speaker recognition across videos

## Speaker Management

### Automatic Detection

- Speakers are counted automatically by default; you can set a range (see [Detection Range](#detection-range))
- Your range accepts 1 to 50 speakers; the system default is 1 to 20

### Speaker Profiles

**Create persistent speaker profiles**:

1. Label "Speaker 1" as "John Doe"
2. System creates global profile
3. Profile matches across all videos
4. Voice fingerprint stored for matching

### Cross-Video Recognition

**Intelligent speaker matching**:

- Voice embedding comparison
- Similarity scoring (0-100%)
- High-confidence auto-linking (75% or more): the matching profile's name is applied
- Below 75%, no name is applied automatically
- Speaker appears in multiple recordings

**Example**:
```
Video 1: John Doe speaks
Video 2: Unknown speaker detected
System: 92% match → Links the speaker to "John Doe"
```

## Speaker Analytics

### Talk Time Analysis

- Total speaking duration per speaker
- Percentage of conversation
- Speaking turns count
- Average turn length

### Interaction Patterns

- Interruption detection
- Turn-taking analysis
- Overlap frequency
- Silence ratio

### Speaking Metrics

- **Words per minute (WPM)**: Speaking pace
- **Question frequency**: Questions asked
- **Longest monologue**: Continuous speaking time
- **Participation balance**: Equal participation score

## AI-Powered Identification

With LLM configured, get smart suggestions:

### Context-Based Identification

- Analyzes conversation content
- Identifies speakers by role/expertise
- Detects names mentioned in conversation
- Provides confidence scores

**Example**:
```
Context: "As the CEO mentioned earlier..."
AI Suggestion: "John Smith (CEO)" - 85% confidence
```

### Verification Workflow

1. AI suggests speaker name
2. Review suggestion + confidence
3. Accept or manually correct

## Configuration

### Detection Range

Speaker count expectations are set at three levels:

- **System default range**: `MIN_SPEAKERS` / `MAX_SPEAKERS` in `.env` (defaults 1 and 20).
- **Your own range**: **Settings → Speaker Identification → Speaker Detection → Number of speakers** (1 to 50; the system default range is 1 to 20).
- **Per file**: the upload wizard's **Speakers** step, or the reprocess dialog.

```bash
# .env configuration (system default range)
MIN_SPEAKERS=1   # Minimum speakers
MAX_SPEAKERS=20  # Maximum speakers
```

**Use Cases**:
- 1-1 interview: MIN=2, MAX=2
- Team meeting: MIN=3, MAX=10
- Conference panel: MIN=5, MAX=15

**Note**: the range is a hint, and not every detector uses it. The engine counts speakers automatically and ignores it; see [Speaker-count hints](#speaker-count-hints).

## Advanced Features

### Overlap Detection

Identifies when multiple speakers talk simultaneously:

**Visual Highlighting**:
- Overlapping segments are highlighted in the transcript interface
- Primary speaker (dominant voice) is identified first
- Secondary speakers shown with reduced emphasis
- Duration of overlap clearly marked

**Technical Details**:
- **Confidence Scoring**: Each overlap includes `overlap_confidence` (0-100) indicating detection certainty
- **Primary/Secondary Classification**: PyAnnote v4 automatically ranks speakers by acoustic dominance during overlap
- **Overlap Duration**: Precise timing of when speakers overlap, measured in milliseconds

**Use Cases**:
- **Interruption Analysis**: Track when speakers interrupt each other
- **Dialogue Dynamics**: Understand conversation flow and turn-taking patterns
- **Quality Control**: Identify audio issues or multiple speakers in a single recording
- **Meeting Insights**: Analyze discussion intensity and participation intensity

### Speaker Attribute Detection

OpenTranscribe can automatically detect speaker attributes to improve identification and cluster quality:

**Gender Classification**:
- Neural network-based gender prediction from voice characteristics. It is an estimate, always labeled as one in the UI, and is never used to name a speaker
- Runs automatically after transcription (configurable per-user, and can be switched off)
- Confidence scoring for each prediction
- Results stored on speaker profiles for cross-video consistency

**Gender-Informed Cluster Validation**:
- Speaker clusters use predicted gender to validate membership
- Cross-gender cluster assignment requires higher similarity threshold
- Minority-gender members in a cluster are flagged for review
- Gender outlier analysis available per cluster

**Configuration**: Enable/disable speaker attribute detection (**Enable speaker attribute detection**, **Predict gender from voice**) and the badges on speaker cards (**Show predictions on speaker cards**) in Settings → Speaker Identification → Voice Attributes. A switch-off at the deployment or organization level takes precedence over a user's own setting, because the privacy policy only ever restricts.

The same tab has a separate switch, **Suggest speaker names automatically with AI**. When it is on (the default) and an AI provider is configured, the transcript text is sent to that provider after transcription to suggest speaker names; suggestions are never applied automatically. It works independently of attribute detection, and it does not affect the manual suggest button.

### Speaker Pre-Clustering

GPU-accelerated speaker clustering runs automatically after transcription:

- Groups speakers across files into clusters based on voice similarity
- Uses embedding comparison for accurate cross-video speaker matching
- Supports batch re-clustering for global speaker management
- Cluster assignments update automatically as new files are processed

### Alias-Based Speaker Indices

```mermaid
flowchart TD
    subgraph Migration["Embedding Migration Flow"]
        direction LR
        V3["speakers_v3\n512-dim pyannote"] -->|Extract original audio| Extract[Re-extract with\nWeSpeaker model]
        Extract --> V4["speakers_v4\n256-dim WeSpeaker"]
        V4 --> Validate[Validate clusters]
        Validate --> Swap["Atomic alias swap\nspeakers → speakers_v4"]
    end

    style V3 fill:#9E9E9E,color:#fff
    style V4 fill:#4CAF50,color:#fff
    style Swap fill:#2196F3,color:#fff
```

Speaker embeddings are stored in versioned OpenSearch indices with an alias system for zero-downtime migrations:

- **speakers_v3**: 512-dimensional embeddings (PyAnnote v3 / embedding model)
- **speakers_v4**: 256-dimensional embeddings (WeSpeaker / PyAnnote v4)
- **speakers** alias: Points to the active versioned index
- Atomic alias swap enables seamless migration between embedding versions

### Speaker Embedding Consistency Self-Healing

Automatic detection and repair of inconsistent speaker embeddings:

- Identifies speakers with missing or mismatched embeddings across indices
- GPU-accelerated batch repair re-extracts embeddings from original audio
- Admin-triggered via Settings → Data & Storage → Speaker Embedding System
- Progress tracking with WebSocket notifications
- Distributed locking prevents concurrent repairs

### Turning Speaker Detection Off

Choose **Off (one speaker for the whole recording)** under **Settings → Speaker Identification → Speaker Detection** to skip speaker detection on your uploads. The transcript is still produced; every segment is assigned to one speaker, and speaker profiles and cross-file matching do not run for those files. Use it for dictation, voicemail or single-speaker recordings.

The upload API also accepts a per-file `disable_diarization` flag; the upload dialog does not offer a per-file switch. There is no server-wide variable for this (the old `ENABLE_DIARIZATION` is gone): the choice in Settings decides.

### pyannote.ai Cloud Diarization

OpenTranscribe's independent diarization provider architecture allows routing diarization to an external cloud service rather than running locally:

- **pyannote.ai**: The cloud service from the creators of PyAnnote, offering the same algorithms without requiring a local GPU for diarization
- Each user saves their own pyannote.ai API key in Settings → Speaker Identification → Speaker Detection (shown when users may bring their own provider keys), then chooses *pyannote.ai cloud service* as the speaker-detection source. The key is stored encrypted and is never shown again
- When pyannote.ai is selected, speaker diarization is sent to the cloud API, whichever model transcribes. With the built-in (local) model it runs right after the transcript is saved; with a cloud provider it runs beside transcription. pyannote.ai bills your key for every file it processes
- Choosing pyannote.ai without a saved key is refused, rather than falling back to this server
- If the cloud service fails, the transcript is kept without speakers and the reason is recorded on the file's speaker-detection task. There is no silent fallback to local diarization; re-run speaker detection (see below) once the service is back

### Re-running Speaker Detection

The reprocess dialog's **Re-diarize Only (v4)** stage re-runs speaker detection on the existing transcript text without transcribing again. It uses your **current** speaker-detection choice, not the one the file was first processed with:

- **pyannote.ai cloud service** or another saved provider: that service detects the speakers again.
- **Automatic**, **Always on this server's GPU** or **Off**: this server's engine runs, because a transcription provider's own speakers cannot be fetched again without transcribing the file again.
- On a lite deployment, a choice that would run this server's engine is refused before anything is cleared.

The dialog offers this stage whichever transcription provider is active, because the choice above (not the provider that transcribed the file) decides what runs. It needs a completed transcript with word-level timestamps; the dialog also shows your saved speaker range for it.

**Settings → Processing pipeline** shows that same plan as a read-only page: the four steps (transcription,
speaker detection, speaker identification, AI features), where each runs (this server or a named cloud
vendor), whether audio leaves the server, and every problem with a link to the tab that fixes it. The
Speaker Detection card and the provider list use the same vocabulary: *Speakers included* or *Text only*,
*Word timing*, *Segment timing* or *No timing* (speakers cannot be added to text with no timestamps), and
*Speakers via adapter (extra billing)* for a provider used only for its speaker labels. Every place that
picks a transcription model shows the same labels, so you can see what a model returns before you choose it
(see [What the labels mean](./transcription.md#what-the-model-labels-mean)).

In the Speaker Detection card, **Another provider's speaker detection** lists all your saved providers with
their labels and says which ones qualify (only models that return speakers do). It also says, before you
save, what the choice costs: a provider chosen only for its speakers still transcribes every recording in
full, bills you for that transcription and receives the audio. When the provider you pick is the one that
already transcribes, the card says its own speakers are used and nothing is billed twice. With **Automatic**
and a cloud model that returns speakers, the card says nothing extra is billed.

### Stored setting values

For API clients: the Speaker Detection choice is stored per user as `diarization_source` on `GET/PUT /api/user-settings/transcription`. The values are `provider` (Automatic), `local` (this server), `pyannote` (pyannote.ai), `asr_config` (another saved provider, named by `diarization_asr_config_uuid`) and `off`. An unrecognized value is refused, and a combination that cannot run (for example `pyannote` with no API key) is refused with its message instead of falling back to another detector. The same holds for transcription: a file planned for a cloud provider that cannot be started (for example a saved key that no longer works) fails with a clear message instead of being transcribed on this server.

### Native Diarization Engine (New in v0.5.0)

Speaker detection on this server (the `local` path) is done by the Rust engine (`ot-engine`),
the only processing path in v0.8.0 (the out-of-process `diar-native` sidecar of v0.5.0 to v0.7.x
is gone). It stays independent of ASR engine selection: you can run cloud ASR with local
diarization, local ASR with cloud diarization, or any other combination (a lite deployment has no
local diarization at all; see [Lite deployments](#lite-deployments)).

- **No fallback.** The engine is a service in `docker-compose.yml`, in every stack, with no flag to
  turn it on or off (`--with-diar-native`, `--no-diar-native`, `--diar-native-gpu` and
  `DIAR_NATIVE_GPU` are removed). If it is missing or not ready, a diarization task fails with a
  clear error and is retried; nothing else runs the job. The system status shows whether it is
  serving, and a file's processing details record the engine and model revision that ran.
- **Running it**: see [Engine](../operations/engine-preview.md). It reserves one GPU
  (`ENGINE_GPU_DEVICE_ID`, default `GPU_DEVICE_ID`, else 1; never GPU 0) through
  `docker-compose.engine-gpu.yml` whenever an NVIDIA runtime is present and the stack is not lite
  or `--cpu`, and runs on CPU otherwise. Every launcher creates its internal secret file
  (`./secrets/ot_engine_internal_secret`) before `docker compose up`.
- **Provisioning the models**: the engine models live in `${MODEL_CACHE_DIR}/engine` (mounted at
  `/models/engine`). Provision them once with `./scripts/download-models.sh`, or by hand with
  `./opentr.sh engine models pull --set <s>` then `./opentr.sh engine models verify --set <s>`;
  `verify` writes `engine-provision.json`. `./opentr.sh start` warns loudly when it is missing,
  and `./opentr.sh engine healthcheck --ready` exits 0 only once the models are verified and loaded.
- **Where the weights come from**: the pinned model sets listed in `engine/models/manifest.toml`;
  the diarization models are a Rust/ONNX reimplementation of the
  `pyannote/speaker-diarization-community-1` pipeline. Nothing about this engine is redistributed
  by OpenTranscribe.
- **Gender classification**: the engine classifies each speaker's gender (wav2vec2, FP32 or
  FP16 on the engine's device) in the same diarization pass, and for files that were never
  classified (an opt-in after the fact, the bulk attribute migration, a re-run) through its
  `Embed` call with `request_gender`. Python holds no gender model; it checks the privacy gates
  first and stores the engine's verdict (label and confidence) on the speaker.

### Speaker Verification Status

Track identification confidence:

- ✅ **Verified**: Manually confirmed
- **AI Suggested**: LLM identification
- **Auto-Matched**: Voice fingerprint match (75% or more)
- **Unverified**: Default detection

### Merge & Split

**Merge speakers** (New UI):
- Visual speaker merge interface with segment preview
- Select primary speaker and merge others into it
- Automatic segment reassignment
- Consolidate speaker profiles across files
- Update all segments automatically

**Split speakers**:
- Separate incorrectly merged speakers
- Re-assign segments
- Create new profiles

### Per-File Speaker Settings

Configure speaker detection for each upload or reprocess:

- **Upload dialog**: Set min/max (or an exact count) in the **Speakers** step
- **Reprocess dialog**: Adjust speaker range for re-transcription or re-diarization
- **User preferences**: **Speaker count when uploading**, under Settings → Speaker Identification → Speaker Detection → Number of speakers
  - **Use my range, but let me change it per file**: the Speakers step is pre-filled with your range
  - **Leave the range empty on upload**: the system default range applies
  - **Always use my range**: your saved range is used on every upload

Whether the range is used depends on the detector; see [Speaker-count hints](#speaker-count-hints).

## Performance

### Processing time

Matching speaker turns to words is fast; see [Pipeline Optimization](./pipeline-optimization.md) for
the measured timings and the benchmark conditions. With the built-in GPU model, diarization runs in
the same task right after transcription, and the transcription model's GPU memory is released first.

### Resource Usage

- **VRAM**: Additional 2GB for diarization (256-dimensional embeddings)
- **CPU mode**: Slower but functional

## Technical background

The clustering algorithm choice, cosine thresholds, embedding dimension and gender-model selection are
in [Diarization internals](../developer-guide/diarization-internals.md). The measured speedups for
matching speaker turns to words are in [Pipeline Optimization](./pipeline-optimization.md).

## Troubleshooting

### Too Many Speakers Detected

**Solutions**:
- Lower the maximum in your speaker range (Settings, the upload wizard's Speakers step, or the reprocess dialog). The engine ignores the range, so this helps only with pyannote.ai, a provider that supports count hints, or the in-process PyAnnote engine
- Improve audio quality
- Merge duplicate speakers manually

### Too Few Speakers Detected

**Solutions**:
- Raise the minimum, or set an exact count, in your speaker range (same caveat as above)
- Check audio has multiple distinct voices
- Verify speakers have different vocal characteristics

### Poor Speaker Separation

**Causes**:
- Similar-sounding voices
- Poor audio quality
- Heavy background noise

**Solutions**:
- Use better microphones
- Separate speakers physically
- Post-process manually

## Next Steps

- [Speaker Management Guide](../user-guide/speaker-management.md) - How to use
- [First Transcription](../getting-started/first-transcription.md) - Try it
- [LLM Integration](./llm-integration.md) - Enable AI suggestions
