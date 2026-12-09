---
---

import ModelLicences from '../installation/_generated/model-licences.md';

# Local Transcription Models

A super admin can install and switch the local models from **Settings → Transcription → Provider & Model → Local models**, without stopping the stack. The same list of models is used by the Settings screen and by the server's checks, so they cannot disagree.

## The model list

The models offered are the ones the transcription engine runs: the Whisper family on the engine's own runtime (**Large V3 Turbo**, the default, with about 99 languages, and every other model faster-whisper names: Large V3, V2 and V1, Medium, Small, Base and Tiny with their English-only builds, and the distil-whisper builds, and **CrisperWhisper**; see [The Whisper models](#the-whisper-models)) and two NVIDIA **Parakeet** models (TDT 0.6B v3, 25 European languages, and v2, English only). Each row shows the model family, the download size, an estimated GPU memory need, whether the model is multilingual or English-only, how many languages it covers, how finely it times words (Whisper 20 ms, Parakeet 80 ms steps), whether it can translate to English, and its status as the transcription engine reports it (**In use**, **Installed**, **Downloading**, **Not installed** and so on). Every model is a pinned set of the engine's model manifest (`engine/models/manifest.toml`): a fixed revision and the SHA-256 of every file, so two installations get the same bytes. The memory figures are estimates carried over from earlier documentation, not measurements on your hardware.

A choice of any of these models saved by an earlier release is kept; a name outside the list is read as the default model. See [Upgrading to 0.7.0](../operations/upgrading-to-0-7-0.md).

The default model is `large-v3-turbo`.

## Licences, profiles and recommended models

Every row shows the model's licence (a link to the publisher's text) and a **Recommended** chip where the model is the pick for a task: **fastest** (Parakeet v3), **many languages** (Large V3 Turbo), **translation** (Large V3) and **small GPUs** and **CPU-only servers** (Small). The multilingual Whisper models other than Large V3 Turbo translate to English; the English-only builds, the distil-whisper builds and Large V3 Turbo do not. The picks are provisional until they are confirmed by measurement.

A model published for non-commercial use only is marked **Non-commercial**. On a self-hosted deployment an administrator may still install one: choosing **Install** first shows the licence and asks for an acknowledgement, and the server refuses the install without it (the audit log records that it was acknowledged). None of the listed models is non-commercial today. A model whose licence the model manifest pins by hash additionally needs the recorded acceptance described under first-time setup.

The deployment's **model profile** decides which of those models exist at all. `self_hosted` (the default) offers every model the engine runs. `hosted` offers only commercially usable models with word timestamps: a model outside it is not listed, cannot be installed or made active (the engine refuses its install too), and a per-file choice of it is refused with `403 model_not_offered_in_profile`. The cloud edition is always `hosted`; an administrator of a community deployment can tighten the profile to `hosted` with the `asr.model_catalog_profile` system setting, but nothing loosens a cloud build. The Local models panel shows the active profile, read-only.

<ModelLicences />

Only models on this list can be installed or selected. Typing a Hugging Face repository name is refused. A deployment configured with another model (an older saved choice, or `WHISPER_MODEL`) runs the default model instead, and the model card says so.

## Choose the ASR engine

**Settings → Transcription → Provider & Model → ASR engine** picks the model family that transcribes your files:

- **Auto (speed)** uses Parakeet when it supports the file's language, which is much faster, and Whisper otherwise.
- **Parakeet** is the fastest; files in a language it does not cover go to Whisper.
- **Whisper** covers about 99 languages. Whisper is the only family with models that translate to English: Large V3, V2 and V1, Medium, Small, Base and Tiny do; Large V3 Turbo, the English-only builds and the distil-whisper builds do not.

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

The model choice on upload and reprocess lists every model the engine serves now, grouped by family (Whisper, Parakeet). Choosing one it does not serve is refused (`409 local_model_not_installed`) with a message to install it first.

## Install a model

The transcription engine installs a model itself, the same way `scripts/download-models.sh` does: it downloads each file of the model's set at its pinned revision, refuses any file whose size or SHA-256 differs from the manifest, converts or exports what the engine runs (a Whisper checkpoint becomes the engine's native format), re-checks every file and records the set as installed. Nothing is downloaded into a Hugging Face cache: the engine serves models only from its own models directory.

1. Open **Settings → Transcription → Provider & Model**, find **Local models**, as a super admin. Other users see the section locked.
2. Choose **Install** on a model. A model whose licence needs accepting offers **Review licence** first (see [NVIDIA models and their licences](#nvidia-models-and-their-licences)).
3. Watch the progress bar: it counts the bytes downloaded, then shows the conversion and the check. You can leave the page; the install runs in the engine and the panel picks it up again when you come back.
4. **Cancel install** stops it at the next chunk or step. Files already on disk with their pinned hash are kept, so the next **Install** resumes.

Only one install runs at a time across the whole deployment. All listed models are public, so no Hugging Face token is needed; `HF_ENDPOINT` on the engine points it at a mirror.

**A Whisper or Parakeet model is usable as soon as its install finishes**, with no restart: on a GPU engine the engine adds it to the models it serves, and its weights load on the first file that uses it, within the GPU memory budget like every other model. A **live streaming** model is the exception: the live sessions' model slots are fixed when the engine starts, so its row reads **Installed, not in use yet** until the engine restarts (`./opentr.sh restart-backend --only ot-engine` in a source checkout). A Whisper or Parakeet row that reads the same means the running engine could not add it (the engine log says why) and the next start serves it. The engine never restarts by itself, so a running transcription or live session is not interrupted.

Errors are shown as fixed messages: the engine could not download the model, a file did not match its pinned checksum, the conversion failed, the disk is full, the engine's models folder is not writable, the engine could not be reached, or downloads are disabled (offline deployment). An offline deployment installs models with `scripts/download-models.sh` on a connected host instead.

## Choose a model's precision

An installed Whisper model can be served at FP16 (the default) or, on a GPU engine, at INT8: smaller and faster at a small measured accuracy cost. The row's **Precision** list shows what this engine can serve, and choosing INT8 first shows the measured trade (or "not measured"). See [Model precision: FP16 and INT8](./model-precision.md).

## Switch the active model

A model must be served by the engine before it can be made active. Only Whisper models can be the active model; Parakeet models have no **Set active** button and are chosen with the ASR engine setting.

Choose **Set active** on a model the engine serves. The server stores the choice and the engine loads the model on demand: no restart is involved, jobs already running finish on the old model, and the new one is used from the next file.

## Remove a model

Choose **Remove** on an installed model to free its disk space; a confirmation is asked first. The engine stops serving the model, unloading it from the GPU if it is loaded and idle, then deletes the model's files from its models folder (and only those: nothing outside that folder is touched, and the licence acceptance record stays). **Install** brings it back.

Some models stay:

- the **active** model: set another one active first;
- the **default** models every installation provisions (Whisper Large V3 Turbo, the two Parakeet TDT 0.6B models);
- a model the engine is **loading or transcribing with** right now: try again when that work is done;
- a **live streaming model** the engine serves, and the default Parakeet model live sessions use: the live sessions' model slots are fixed when the engine starts, so these keep their files while the engine runs.

## Cloud transcription providers

Below the model list, **Cloud providers for users** controls which cloud transcription providers plain users may pick and whether they may add their own keys. Shared credentials are the administrator's ASR configurations; the panel shows only a "key set" indicator, never a key. Admins and the server's own default provider are never blocked.

## First-time setup from the command line

`scripts/download-models.sh` pre-populates the engine's pinned model sets before the first start, for example on an offline host. It does not read `WHISPER_MODEL`. It installs every default set of `engine/models/manifest.toml`: Whisper Large V3 Turbo (exported to the engine's own format), both Parakeet models, the speaker models, the voice-activity model and the text, search and redaction models. It leaves out two kinds of set unless you name them in `OT_ENGINE_OPTIONAL_SETS` (a comma list, or `all`): the light Whisper exports below, and the sets under their own licence (the NVIDIA streaming models for live sessions and Parakeet TDT-CTC 110M), which ask for the licence to be accepted. A set whose licence an administrator already accepted in the model settings is installed without asking again. `./opentr.sh engine models status` shows what is installed. Every one of those sets can also be installed later from the Local models panel.

## NVIDIA models and their licences

Some NVIDIA models are published under a licence that asks for acceptance. You choose which of them to install, and none is installed by default:

| Model | Used for | Licence | Engine model set |
|---|---|---|---|
| Parakeet TDT-CTC 110M | Batch transcription, English | [CC-BY-4.0](https://creativecommons.org/licenses/by/4.0/) (the model card says that downloading it accepts the licence) | `parakeet-tdt-ctc-110m` |
| Nemotron Speech Streaming EN 0.6B | Live sessions, English | [NVIDIA Open Model License](https://www.nvidia.com/en-us/agreements/enterprise-software/nvidia-open-model-license/) | `nemotron-speech-streaming-en-0_6b` |
| Nemotron 3.5 ASR Streaming 0.6B | Live sessions, 32 language-locales | [OpenMDW-1.1](https://openmdw.ai/license/1-1/) | `nemotron-3_5-asr-streaming-0_6b` |

1. In **Settings → Transcription → Provider & Model → Local models**, a super admin chooses **Review licence** on the model, reads the licence (the link opens the publisher's text), ticks the confirmation and chooses **Accept**. The acceptance is recorded with the administrator's account, the date and the licence version (the hash of the model card the engine pins); a changed card asks again. The live models are listed under **Live streaming models** in the same panel.
2. Choose **Install** on the same row: the engine downloads the model at its pinned revision, converts it to its format and verifies every file. (On the host, `./scripts/download-models.sh` does the same for every set whose licence is accepted, or name it: `OT_ENGINE_OPTIONAL_SETS=<set> ./scripts/download-models.sh`.) The engine refuses to install a set whose licence has no acceptance on record.
3. Restart the engine: `./opentr.sh restart-backend --only ot-engine` in a source checkout.

The 110M model is then served for files that name it. For live sessions, the engine serves whichever streaming model is installed (the English one when both are), and the live view's engine list offers **NVIDIA streaming** for its languages; the panel shows the streaming model the engine is serving. The default model and the default live engine (**Auto**) do not change.

## The Whisper models

Besides Large V3 Turbo, the engine runs every Whisper model faster-whisper 1.2.1 names, on its own runtime (the same CUDA kernels, CPU path and word timing as the default). `large` and `turbo`, faster-whisper's short names, are read as Large V3 and Large V3 Turbo.

| Model | Languages | Translates | Mel bins | Decoder layers | Licence | Source checkpoint |
|---|---|---|---|---|---|---|
| Large V3 | about 99 | yes | 128 | 32 | Apache-2.0 card (MIT weights) | `openai/whisper-large-v3` |
| Large V2 | about 99 | yes | 80 | 32 | Apache-2.0 card (MIT weights) | `openai/whisper-large-v2` |
| Large V1 | about 99 | yes | 80 | 32 | Apache-2.0 card (MIT weights) | `openai/whisper-large` |
| Medium, Medium (English) | about 99, English | multilingual only | 80 | 24 | Apache-2.0 card (MIT weights) | `openai/whisper-medium`, `-medium.en` |
| Distil Large V3.5, V3, V2 (English) | English | no | 128, 128, 80 | 2 | MIT | `distil-whisper/distil-large-v3.5`, `-v3`, `-v2` |
| Distil Medium (English) | English | no | 80 | 2 | MIT | `distil-whisper/distil-medium.en` |
| Small, Small (English) | about 99, English | multilingual only | 80 | 12 | Apache-2.0 card (MIT weights) | `openai/whisper-small`, `-small.en` |
| Distil Small (English) | English | no | 80 | 4 | MIT | `distil-whisper/distil-small.en` |
| Base, Base (English) | about 99, English | multilingual only | 80 | 6 | Apache-2.0 card (MIT weights) | `openai/whisper-base`, `-base.en` |
| Tiny, Tiny (English) | about 99, English | multilingual only | 80 | 4 | Apache-2.0 card (MIT weights) | `openai/whisper-tiny`, `-tiny.en` |

Each is a pinned optional set of the engine's model manifest, `whisper-<model>-native` (for example `whisper-medium.en-native`, `whisper-distil-large-v3.5-native`, `whisper-large-v1-native`), that the engine downloads and converts on your machine. A default install does not pull them: choose **Install** on the model in the Local models panel, or name the ones you want on the host:

```bash
OT_ENGINE_OPTIONAL_SETS=whisper-small-native,whisper-large-v3-native ./scripts/download-models.sh
```

Word times come from the decoder's cross-attention heads, as in faster-whisper: OpenAI's own heads for the OpenAI checkpoints (the `alignment_heads` of each `generation_config.json`, equal to openai/whisper's table), the published heads of distil-large-v3 and distil-large-v3.5, and, for distil-small.en, distil-medium.en and distil-large-v2 (which publish none, or their teacher's), every head of the decoder's second half, which is what faster-whisper's builds of them use.

**A per-file choice runs that model.** The engine keeps one Whisper model in its main slot (Large V3 Turbo unless a class or the operator file changes it) and serves every other installed Whisper model on demand: the first file that names one loads it onto the card within the engine's memory budget, evicting idle models if it needs the room, and it is evicted again once idle. A model that does not fit the budget even then is refused with a memory reason rather than run on another model. The file's recorded model names the model that ran. On a server without a GPU the CPU runs the main slot's model only; point the slot at another model with a class (below) or the operator file.

Memory, derived and not measured: the engine leases each model's weights plus its decode lane (8 windows of 5 beams, the default lane). On a 12 GB card that is about 8.8 to 9.5 GB for the large models, 5.1 to 5.7 GB for Medium, about 3.2 GB for the distil large builds and about 2.2 GB for Distil Medium and Distil Small; the light models' figures are in the [Engine](../operations/engine-preview.md#classes-a-4-gb-budget-and-the-light-whisper-models) page's classes. A large model and the default therefore do not stay on a 12 GB card together with speaker detection: the engine swaps them. When the full decode lane does not fit beside what is loaded, the engine evicts idle models first and then leases the largest batch that does fit (it logs the batch it chose), so Large V1, V2 and V3 run on a 12 GB card, more slowly at a smaller batch; only a card that cannot hold the smallest batch refuses the model, naming that size.

Measured on 2026-12-08 on an RTX 3080 Ti: AMI dev (18 meetings, 9.67 h, 94,430 reference words, Mix-Headset, beam 5, English, no speaker detection):

| Model | Word error rate | Difference from turbo | Speed, whole job | Engine VRAM peak |
|---|---|---|---|---|
| large-v3-turbo (default, FP16) | 27.84 % | none | 224x real time | 4612 MiB |
| small | 30.20 % | +2.36 points | 234x | 4088 MiB |
| base | 31.56 % | +3.72 points | 360x | 2798 MiB |
| tiny | 34.55 % | +6.71 points | 434x | 2436 MiB |
| small.en | 30.68 % | +2.84 points | 223x | 4514 MiB |
| base.en | 31.61 % | +3.77 points | 328x | 2670 MiB |
| tiny.en | 33.41 % | +5.57 points | 401x | 2532 MiB |

The `.en` builds' word starts are looser than the multilingual build of the same size (base.en 53 % of words within 100 ms of the reference against base's 64 %). The other models are not measured yet. The whole-job speed includes audio decoding and voice-activity detection, so it understates the smaller models.

A class (`gpu.classes`, for example `light-small`) moves a light model into the main slot, which suits a small card or a CPU-only server. The engine then names the model it runs by its id (`whisper-small`) in each file's recorded model, its health report and its metrics. The class presets, including `vram-4g` for a 4 GB card (recognition only, no speaker detection on the same card), are described on the [Engine](../operations/engine-preview.md#classes-a-4-gb-budget-and-the-light-whisper-models) page; their lane and memory numbers are derived, not measured, and the engine logs a warning at start that names them.

**CrisperWhisper** (`nyralabs/CrisperWhisper`, formerly `nyrahealth/CrisperWhisper`) is Large V3 fine-tuned by its authors for verbatim transcription: it keeps fillers (`[UM]`, `[UH]`), repetitions and false starts, and writes every space as a token of its own, so a pause between two words is timed and the next word starts where its speech starts. The engine runs it on the same runtime as the other Whisper models, timing words on the alignment heads its authors trained (its `generation_config.json`). Its licence is CC-BY-NC-4.0, **non-commercial use only**: it is offered on self-hosted deployments only (the hosted profile never lists it), its download asks you to acknowledge the licence, and the engine's set (`OT_ENGINE_OPTIONAL_SETS=whisper-crisperwhisper-native`) is pulled only after its licence is accepted (on a terminal, or with the token `models list --gated` prints in `OT_ACCEPT_LICENCES`). When you measure its word error rate, score with the Whisper text normaliser (`scripts/score_asr_parity.py --normalizer whisper`), which drops bracketed fillers and hesitations on both sides; a plain comparison counts every verbatim filler and repetition as an error against references that leave them out.
