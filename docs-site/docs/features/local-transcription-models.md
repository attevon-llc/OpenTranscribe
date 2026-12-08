---
---

import ModelLicences from '../installation/_generated/model-licences.md';

# Local Transcription Models

A super admin can download and switch the local Whisper model from **Settings → Transcription → Provider & Model → Local models**, without stopping the stack. The same list of models is used by the Settings screen and by the server's checks, so they cannot disagree.

## The model list

Three models are offered, the ones the transcription engine runs: **Large V3 Turbo** (Whisper, about 99 languages) and two NVIDIA **Parakeet** models (TDT 0.6B v3, 25 European languages, and v2, English only). Each row shows the model family, the download size, an estimated GPU memory need, whether the model is multilingual or English-only, how many languages it covers, how finely it times words (Whisper 20 ms, Parakeet 80 ms steps), whether it can translate to English, and its status (**In use**, **Downloaded**, **Downloading**, **Not downloaded** and so on). Every model downloads at a fixed Hugging Face revision, so two installations get the same files. The memory figures are estimates carried over from earlier documentation, not measurements on your hardware.

Earlier releases also listed the other Whisper sizes (`tiny` to `large-v3`, their English-only builds) and CrisperWhisper, which a Python worker ran. The engine does not run them, so they are not listed, cannot be downloaded or chosen, and a request that names one is refused with `400 local_model_not_served`. A choice saved by an earlier release is read as the default model; see [Upgrading to 0.7.0](../operations/upgrading-to-0-7-0.md).

The default model is `large-v3-turbo`.

## Licences, profiles and recommended models

Every row shows the model's licence (a link to the publisher's text) and a **Recommended** chip where the model is the pick for a task: **fastest** (Parakeet v3) and **many languages** (Large V3 Turbo). The picks for translation, small GPUs and CPU-only servers are models the engine does not run yet, so no listed model carries them; none of the listed models translates to English. The picks are provisional until they are confirmed by measurement.

A model published for non-commercial use only is marked **Non-commercial**. On a self-hosted deployment an administrator may still download one: choosing **Download** first shows the licence and asks for an acknowledgement, and the server refuses the download without it (the audit log records that it was acknowledged). None of the three listed models is non-commercial today. A model whose licence the model manifest pins by hash additionally needs the recorded acceptance described under first-time setup.

The deployment's **model profile** decides which of those models exist at all. `self_hosted` (the default) offers every model the engine runs. `hosted` offers only commercially usable models with word timestamps: a model outside it is not listed, cannot be downloaded or made active, and a per-file choice of it is refused with `403 model_not_offered_in_profile`. The cloud edition is always `hosted`; an administrator of a community deployment can tighten the profile to `hosted` with the `asr.model_catalog_profile` system setting, but nothing loosens a cloud build. The Local models panel shows the active profile, read-only.

<ModelLicences />

Only models on this list can be downloaded or selected. Typing a Hugging Face repository name is refused. A deployment configured with another model (an older saved choice, or `WHISPER_MODEL`) runs the default model instead, and the model card says so.

## Choose the ASR engine

**Settings → Transcription → Provider & Model → ASR engine** picks the model family that transcribes your files:

- **Auto (speed)** uses Parakeet when it supports the file's language, which is much faster, and Whisper otherwise.
- **Parakeet** is the fastest; files in a language it does not cover go to Whisper.
- **Whisper** covers about 99 languages. Whisper is the only family with models that translate to English, but the one Whisper model the engine runs (Large V3 Turbo) does not.

### How a file is routed

Parakeet has no "I do not know this language" answer: given Japanese it writes fluent, wrong text. So whenever Parakeet could transcribe a file, the server first identifies the spoken language with Whisper (the first 30 seconds of speech, then three more samples spread over the recording) and runs Parakeet only for a language it has:

| You chose | The file | Result | Shown as |
|---|---|---|---|
| Whisper | any | Whisper | your choice |
| Auto | translate to English | Whisper | "Translating to English needs Whisper" |
| Auto | a language you set that Parakeet lacks | Whisper, without a language check | "You set a language that Parakeet does not support" |
| Auto | Parakeet's language, identified with confidence | Parakeet | speed |
| Auto or Parakeet | another language, identified with confidence | Whisper | "The language of this file is not supported by Parakeet" |
| Auto or Parakeet | language not identified with confidence | Whisper | "The language could not be identified with confidence" |
| Auto or Parakeet | most of the later samples name a language Parakeet lacks | Whisper | "A later check of the audio found a different language" |

The Whisper fallback is the default. A model you name for one file is the exception: if you pick a Parakeet model for a file and its language is not one the model has, the file fails with a message that says so instead of being transcribed by a model you did not pick. The result is the same shape either way: words with start and end times, assigned to speakers by the same step, so transcripts, search and exports do not depend on which family ran. The file's **Processing** section names the family and, when Whisper ran where Parakeet could have, why. A language identification counts as confident from a probability of 0.5 (`[lid] min_confidence` in the engine configuration); this value has not yet been tuned on non-European speech. A language change after the first minutes is only caught by the three samples, not per passage.

The Parakeet models and their languages, as NVIDIA's model cards list them:

- **Parakeet TDT 0.6B v3** ([model card](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3)): 25 European languages: Bulgarian, Croatian, Czech, Danish, Dutch, English, Estonian, Finnish, French, German, Greek, Hungarian, Italian, Latvian, Lithuanian, Maltese, Polish, Portuguese, Romanian, Slovak, Slovenian, Spanish, Swedish, Russian and Ukrainian. It is the model used when you choose Parakeet or Auto.
- **Parakeet TDT 0.6B v2** ([model card](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2)): English only. Choose it for one file from the model list on upload or reprocess.

- **Parakeet TDT-CTC 110M** ([model card](https://huggingface.co/nvidia/parakeet-tdt_ctc-110m)): English only, the light Parakeet model (about 460 MB, about 1 GB of GPU memory). Choose it for one file from the model list on upload or reprocess. Its encoder matches NVIDIA's NeMo reference layer by layer (batch sizes 1 and 8, LibriSpeech test-clean, worst relative L2 error below 1e-4, RTX 3080 Ti, 2026-12-08). On the AMI meeting corpus (dev set, 18 meetings, 9.67 h) its word error rate is 28.34 %, against 27.19 % for v2 and 30.20 % for Whisper small; its word times are shifted 100 ms earlier to correct a measured lag.

All three are CC-BY-4.0. The 110M model's card says that downloading it accepts the licence, so it needs the licence accepted first (see [NVIDIA models and their licences](#nvidia-models-and-their-licences)).

An administrator can set the deployment default under the transcription defaults; your own choice wins.

## Choose a model for one file

The model choice on upload and reprocess lists every downloaded model, grouped by family (Whisper, Parakeet). Choosing a model that is not downloaded is refused with a message to download it first.

## Download a model

1. Open **Settings → Transcription → Provider & Model**, find **Local models**, as a super admin. Other users see the section locked.
2. Choose **Download** on a model. The panel shows free disk space and checks it before starting.
3. Watch the progress bar. You can leave the page; progress also arrives as a live update to the admin who started the download.
4. **Cancel download** stops the download and removes only that model's unfinished files; a partly downloaded model offers **Resume download**.

Only one download runs at a time across the whole deployment. A download interrupted by a restart is reported as failed, and you can start it again. All listed models are public, so no Hugging Face token is needed or used.

Errors are shown as fixed messages: authentication failed, repository not found, Hugging Face unreachable, disk full, cache not writable, downloads disabled (offline deployment), timed out, or failed.

## Switch the active model

A model must be fully downloaded before it can be made active. Only Whisper models can be the active model; Parakeet models have no **Set active** button and are chosen with the ASR engine setting.

Choose **Set active** on a downloaded model. The server stores the choice and the engine loads the model on demand: no restart is involved, jobs already running finish on the old model, and the new one is used from the next file.

## Cloud transcription providers

Below the model list, **Cloud providers for users** controls which cloud transcription providers plain users may pick and whether they may add their own keys. Shared credentials are the administrator's ASR configurations; the panel shows only a "key set" indicator, never a key. Admins and the server's own default provider are never blocked.

## First-time setup from the command line

`scripts/download-models.sh` pre-populates the engine's pinned model sets before the first start, for example on an offline host. It does not read `WHISPER_MODEL`. It installs every default set of `engine/models/manifest.toml`: Whisper Large V3 Turbo (exported to the engine's own format), both Parakeet models, the speaker models, the voice-activity model and the text, search and redaction models. It leaves out two kinds of set unless you name them in `OT_ENGINE_OPTIONAL_SETS` (a comma list, or `all`): the light Whisper exports below, and the sets under their own licence (the NVIDIA streaming models for live sessions and Parakeet TDT-CTC 110M), which ask for the licence to be accepted. A set whose licence an administrator already accepted in the model settings is installed without asking again. `./opentr.sh engine models status` shows what is installed.

## NVIDIA models and their licences

Some NVIDIA models are published under a licence that asks for acceptance. You choose which of them to install, and none is installed by default:

| Model | Used for | Licence | Engine model set |
|---|---|---|---|
| Parakeet TDT-CTC 110M | Batch transcription, English | [CC-BY-4.0](https://creativecommons.org/licenses/by/4.0/) (the model card says that downloading it accepts the licence) | `parakeet-tdt-ctc-110m` |
| Nemotron Speech Streaming EN 0.6B | Live sessions, English | [NVIDIA Open Model License](https://www.nvidia.com/en-us/agreements/enterprise-software/nvidia-open-model-license/) | `nemotron-speech-streaming-en-0_6b` |
| Nemotron 3.5 ASR Streaming 0.6B | Live sessions, 32 language-locales | [OpenMDW-1.1](https://openmdw.ai/license/1-1/) | `nemotron-3_5-asr-streaming-0_6b` |

1. In **Settings → Transcription → Provider & Model → Local models**, a super admin chooses **Review licence** on the model, reads the licence (the link opens the publisher's text), ticks the confirmation and chooses **Accept**. The acceptance is recorded with the administrator's account, the date and the licence version (the hash of the model card the engine pins); a changed card asks again. The live models are listed under **Live streaming models** in the same panel.
2. Install the engine's model set on the host: `./scripts/download-models.sh`. It installs every set whose licence is accepted (or name it: `OT_ENGINE_OPTIONAL_SETS=<set> ./scripts/download-models.sh`), downloads the model at its pinned revision, converts it to the engine's format and verifies every file.
3. Restart the engine: `./opentr.sh restart-backend --only ot-engine` in a source checkout.

The 110M model is then served for files that name it. For live sessions, the engine serves whichever streaming model is installed (the English one when both are), and the live view's engine list offers **NVIDIA streaming** for its languages; the panel shows the streaming model the engine is serving. The default model and the default live engine (**Auto**) do not change.

## The light Whisper models

The engine can also run smaller Whisper models natively, meant for small cards and CPU-only servers. **Tiny**, **base** and **small** (multilingual) are offered in the model list. Their English-only `.en` builds and **distil-large-v3** are not offered. Each is a pinned optional set (`whisper-tiny-native`, `whisper-base-native`, `whisper-small-native`, and the unoffered `whisper-tiny.en-native`, `whisper-base.en-native`, `whisper-small.en-native`, `whisper-distil-large-v3-native`) that the engine downloads and converts on your machine:

```bash
OT_ENGINE_OPTIONAL_SETS=whisper-small-native ./scripts/download-models.sh
```

Measured on 2026-12-08 on an RTX 3080 Ti: AMI dev (18 meetings, 9.67 h, 94,430 reference words, Mix-Headset, beam 5, English, no speaker detection):

| Model | Word error rate | Difference from turbo | Speed, whole job | Engine VRAM peak |
|---|---|---|---|---|
| large-v3-turbo (default, FP16) | 27.84 % | none | 224x real time | 4612 MiB |
| small | 30.20 % | +2.36 points | 234x | 4088 MiB |
| base | 31.56 % | +3.72 points | 360x | 2798 MiB |
| tiny | 34.55 % | +6.71 points | 434x | 2436 MiB |
| small.en (not offered) | 30.68 % | +2.84 points | 223x | 4514 MiB |
| base.en (not offered) | 31.61 % | +3.77 points | 328x | 2670 MiB |
| tiny.en (not offered) | 33.41 % | +5.57 points | 401x | 2532 MiB |

The `.en` builds are not offered: small.en and base.en are less accurate than the multilingual build of the same size, and tiny.en gains 1.14 points but its word starts are looser (50.1 % within 100 ms against 57.3 %). distil-large-v3 is not offered yet because its measurement has not finished. The whole-job speed includes audio decoding and voice-activity detection, so it understates the smaller models.

A model the catalog offers runs when the engine's Whisper slot points at it with a configuration class (`gpu.classes`, for example `light-small`). The engine then names the model it runs by its id (`whisper-small`) in each file's recorded model, its health report and its metrics. The class presets, including `vram-4g` for a 4 GB card (recognition only, no speaker detection on the same card), are described on the [Engine](../operations/engine-preview.md#classes-a-4-gb-budget-and-the-light-whisper-models) page; their lane and memory numbers are derived, not measured, and the engine logs a warning at start that names them.
