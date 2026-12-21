---
---
![/settings > Transcription > Model library: Install, Set active, Recommended, progress](/img/screenshots/settings/settings-model-library.png)

import ModelLicences from '../installation/_generated/model-licences.md';

# Local Transcription Models

A super admin can install and switch the local models from **Settings → Transcription & Speakers → Transcription → Model library**, without stopping the stack. The same list of models is used by the Settings screen and by the server's checks, so they cannot disagree.

## The model list

The models offered are the ones the transcription engine runs: the Whisper family on the engine's own runtime (**Large V3 Turbo**, the default, with about 99 languages, and every other model faster-whisper names: Large V3, V2 and V1, Medium, Small, Base and Tiny with their English-only builds, and the distil-whisper builds, and **CrisperWhisper**; see [The Whisper models](./whisper-models.md#the-whisper-models)) and two NVIDIA **Parakeet** models (TDT 0.6B v3, 25 European languages, and v2, English only). Each row shows the model family, the download size, an estimated GPU memory need, whether the model is multilingual or English-only, how many languages it covers, how finely it times words (Whisper 20 ms, Parakeet 80 ms steps), whether it can translate to English, and its status as the transcription engine reports it (**In use**, **Installed**, **Downloading**, **Not installed** and so on). Every model is a pinned set of the engine's model manifest (`engine/models/manifest.toml`): a fixed revision and the SHA-256 of every file, so two installations get the same bytes. The memory figures are estimates carried over from earlier documentation, not measurements on your hardware.

A choice of any of these models saved by an earlier release is kept; a name outside the list is read as the default model. See [Upgrading to 0.7.0](../operations/upgrading-to-0-7-0.md).

The default model is `large-v3-turbo`.

## Licences, profiles and recommended models

Every row shows the model's licence (a link to the publisher's text) and a **Recommended** chip where the model is the pick for a task: **fastest** (Parakeet v3), **many languages** (Large V3 Turbo), **translation** (Large V3) and **small GPUs** and **CPU-only servers** (Small). The multilingual Whisper models other than Large V3 Turbo translate to English; the English-only builds, the distil-whisper builds and Large V3 Turbo do not. The picks are provisional until they are confirmed by measurement.

![/settings > Transcription > Model library: Accept the licence dialog with the confirmation ticked](/img/screenshots/settings/settings-licence-dialog.png)

A model published for non-commercial use only is marked **Non-commercial**. On a self-hosted deployment an administrator may still install one: choosing **Install** first shows the licence and asks for an acknowledgement, and the server refuses the install without it (the audit log records that it was acknowledged). CrisperWhisper is the listed non-commercial model (CC-BY-NC-4.0; see [Whisper models](./whisper-models.md)). A model whose licence the model manifest pins by hash additionally needs the recorded acceptance described under first-time setup.

The deployment's **model profile** decides which of those models exist at all. `self_hosted` (the default) offers every model the engine runs. `hosted` offers only commercially usable models with word timestamps: a model outside it is not listed, cannot be installed or made active (the engine refuses its install too), and a per-file choice of it is refused with `403 model_not_offered_in_profile`. The cloud edition is always `hosted`; an administrator of a community deployment can tighten the profile to `hosted` with the `asr.model_catalog_profile` system setting, but nothing loosens a cloud build. The Local models panel shows the active profile, read-only.

<ModelLicences />

Only models on this list can be installed or selected. Typing a Hugging Face repository name is refused. A deployment configured with another model (an older saved choice, or `WHISPER_MODEL`) runs the default model instead, and the model card says so.

## Choose the ASR engine

**Settings → Transcription → Model → ASR engine** picks the model family that transcribes your files:

- **Whisper** (the default) runs one model for every file, in the size chosen in the settings: about 99 languages. Whisper is the only family with models that translate to English: Large V3, V2 and V1, Medium, Small, Base and Tiny do; Large V3 Turbo, the English-only builds and the distil-whisper builds do not.
- **Auto (speed)** uses Parakeet when it supports the file's language, which is much faster, and the chosen Whisper otherwise. It keeps both models loaded: an opt-in for a larger card or a shared server ([Which model stays loaded](./whisper-models.md#which-model-stays-loaded)).
- **Parakeet** is the fastest; files in a language it does not cover go to the chosen Whisper. Whisper is loaded as well, because the language of every file is checked first, even when you set one.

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

The transcription engine installs a model itself, the same way `scripts/ops/download-models.sh` does: it downloads each file of the model's set at its pinned revision, refuses any file whose size or SHA-256 differs from the manifest, converts or exports what the engine runs (a Whisper checkpoint becomes the engine's native format), re-checks every file and records the set as installed. Nothing is downloaded into a Hugging Face cache: the engine serves models only from its own models directory.

1. Open **Settings → Transcription & Speakers → Transcription → Model library** as a super admin. Administrators see the tab locked; other users do not have it.
2. Choose **Install** on a model. A model whose licence needs accepting offers **Review licence** first (see [NVIDIA models and their licences](#nvidia-models-and-their-licences)).
3. Watch the progress bar: it counts the bytes downloaded, then shows the conversion and the check. You can leave the page; the install runs in the engine and the panel picks it up again when you come back.
4. **Cancel install** stops it at the next chunk or step. Files already on disk with their pinned hash are kept, so the next **Install** resumes.

Only one install runs at a time across the whole deployment. All listed models are public, so no Hugging Face token is needed; `HF_ENDPOINT` on the engine points it at a mirror.

**A Whisper or Parakeet model is usable as soon as its install finishes**, with no restart: on a GPU engine the engine adds it to the models it serves, and its weights load on the first file that uses it, within the GPU memory budget like every other model. A Whisper or Parakeet row that reads **Installed, not in use yet** means the running engine could not add it (the engine log says why) and the next start serves it. A **live streaming** model installed while the engine runs is the exception: the live engine's models are set when it starts, so its row reads **Installed, not in use yet** until the engine restarts (`./opentr.sh restart-backend --only ot-engine` in a source checkout); once served, both streaming models load and unload with the sessions that use them. A CPU engine runs only the model it started with: it has no GPU memory manager to load and give back models while it runs, so another model needs `WHISPER_MODEL` set to it and the engine restarted. The engine never restarts by itself, so a running transcription or live session is not interrupted.

Errors are shown as fixed messages: the engine could not download the model, a file did not match its pinned checksum, the conversion failed, the disk is full, the engine's models folder is not writable, the engine could not be reached, or downloads are disabled (offline deployment). An offline deployment installs models with `scripts/ops/download-models.sh` on a connected host instead.

## Choose a model's precision

An installed Whisper model can be served at FP16 (the default) or, on a GPU engine, at INT8: smaller and faster at a small measured accuracy cost. The row's **Precision** list shows what this engine can serve, and choosing INT8 first shows the measured trade (or "not measured"). See [Model precision: FP16 and INT8](./model-precision.md).

## Switch the active model

A model must be served by the engine before it can be made active. Only Whisper models can be the active model; Parakeet models have no **Set active** button and are chosen with the ASR engine setting.

Choose **Set active** on a model the engine serves, or **Download and use** on one that is not installed yet: it is downloaded and verified first, and becomes active only once the engine serves it (a failed download keeps the active model). The server stores the choice and the engine applies it from the next file with no restart: it holds one Whisper model at a time, so jobs already running finish on the old model, which is then given back. Live Whisper captions follow the same model.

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

`scripts/ops/download-models.sh` pre-populates the engine's pinned model sets before the first start, for example on an offline host. It does not read `WHISPER_MODEL`. It installs every default set of `engine/models/manifest.toml`: Whisper Large V3 Turbo (exported to the engine's own format), both Parakeet models, the speaker models, the voice-activity model and the text, search and redaction models. On a GPU deployment it also installs the two [NVIDIA streaming models](#nvidia-models-and-their-licences) for live sessions, accepting their licences for you. It leaves out two kinds of set unless you name them in `OT_ENGINE_OPTIONAL_SETS` (a comma list, or `all`): the light Whisper exports below, and the other sets under their own licence (Parakeet TDT-CTC 110M and CrisperWhisper), which ask for the licence to be accepted. A set whose licence an administrator already accepted in the model settings is installed without asking again. `./opentr.sh engine models status` shows what is installed. Every one of those sets can also be installed later from the Local models panel.

## NVIDIA models and their licences

Some NVIDIA models are published under a licence that asks for acceptance. The two streaming models for live sessions are installed on a GPU deployment by default; Parakeet TDT-CTC 110M is installed only when you choose it:

| Model | Used for | Licence | Engine model set |
|---|---|---|---|
| Parakeet TDT-CTC 110M | Batch transcription, English | [CC-BY-4.0](https://creativecommons.org/licenses/by/4.0/) (the model card says that downloading it accepts the licence) | `parakeet-tdt-ctc-110m` |
| Nemotron Speech Streaming EN 0.6B | Live sessions, English | [NVIDIA Open Model License](https://www.nvidia.com/en-us/agreements/enterprise-software/nvidia-open-model-license/) | `nemotron-speech-streaming-en-0_6b` |
| Nemotron 3.5 ASR Streaming 0.6B | Live sessions, 32 language-locales | [OpenMDW-1.1](https://openmdw.ai/license/1-1/) | `nemotron-3_5-asr-streaming-0_6b` |

### The streaming models are installed by default

`setup-opentranscribe.sh`, `./scripts/ops/download-models.sh` (`./opentranscribe.sh download-models`) and the offline installer do not stop to ask about the two Nemotron streaming models: they print each licence and its link and accept it for the deployment, and the engine records the acceptance (date, account, licence version) under `models/engine/licences/` as it does for a typed one. By installing them you are bound by those licences; read them at the links above.

- **Cost:** 4.8 GB download and 9.9 GB of disk (the downloaded files and the converted weights), on top of the other models. An install that upgrades downloads them the next time it runs `download-models`.
- **Opt out:** set `OT_ENGINE_STREAMING_MODELS=false` in `.env` or the environment, or pass `--no-streaming-models` to `download-models.sh` or `setup-opentranscribe.sh`. For the offline installer: `sudo OT_ENGINE_STREAMING_MODELS=false ./install.sh`. Opting out does not remove models already installed.
- **CPU-only and lite deployments** skip them: the CPU engine has no streaming backend.
- **Which one serves:** both, when both are installed. English sessions run on the English model, the default; choosing another language (or automatic detection) in the live view runs the session on the multilingual model, which loads on demand and gives the English one back when that is idle. The default live engine (**Auto**) picks NVIDIA streaming for the languages it covers, ahead of Parakeet and Whisper.
- **GPU memory:** the model loads when the first live session opens and is given back when the last one ends, on every profile. On a card without room for it beside a file being transcribed, live captions run on the chosen Whisper model instead (see [Live sessions](../operations/live-engine.md#live-sessions)).

### Installing another licensed model

1. In **Settings → Transcription & Speakers → Transcription → Model library**, a super admin chooses **Review licence** on the model, reads the licence (the link opens the publisher's text), ticks the confirmation and chooses **Accept**. The acceptance is recorded with the administrator's account, the date and the licence version (the hash of the model card the engine pins); a changed card asks again. The live models are listed under **Live streaming models** in the same panel.
2. Choose **Install** on the same row: the engine downloads the model at its pinned revision, converts it to its format and verifies every file. (On the host, `./scripts/ops/download-models.sh` does the same for every set whose licence is accepted, or name it: `OT_ENGINE_OPTIONAL_SETS=<set> ./scripts/ops/download-models.sh`.) The engine refuses to install a set whose licence has no acceptance on record.
3. Restart the engine: `./opentr.sh restart-backend --only ot-engine` in a source checkout.

The 110M model is then served for files that name it. For live sessions, the engine serves every installed streaming model (English sessions on the English one), and the live view's engine list offers **NVIDIA streaming** for their languages; the panel shows the streaming models the engine is serving. The default batch transcription model does not change.

The Whisper models: see [Whisper models: catalog and measurements](./whisper-models.md).
