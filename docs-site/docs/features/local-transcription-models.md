---
---

import ModelLicences from '../installation/_generated/model-licences.md';

# Local Transcription Models

A super admin can download and switch the local Whisper model from **Settings → Transcription → Provider & Model → Local models**, without stopping the stack. The same list of models is used by the Settings screen and by the server's checks, so they cannot disagree.

## The model list

Fifteen models are offered in two families: thirteen faster-whisper (CTranslate2) **Whisper** models, from `tiny` to `large-v3` and the turbo and CrisperWhisper builds, and two NVIDIA **Parakeet** models (TDT 0.6B v3, 25 European languages, and v2, English only). Each row shows the model family, the download size, an estimated GPU memory need, whether the model is multilingual or English-only, how many languages it covers, how finely it times words (Whisper 20 ms, Parakeet 80 ms steps), whether it can translate to English, and its status (**In use**, **Downloaded**, **Downloading**, **Not downloaded** and so on). Every model downloads at a fixed Hugging Face revision, so two installations get the same files. The memory figures are estimates carried over from earlier documentation, not measurements on your hardware.

The default model is `large-v3-turbo`.

## Licences, profiles and recommended models

Every row shows the model's licence (a link to the publisher's text) and a **Recommended** chip where the model is the pick for a task: **fastest** (Parakeet v3), **many languages** (Large V3 Turbo), **translation** (Large V3), **small GPUs** and **CPU-only servers** (Small). The picks are provisional until they are confirmed by measurement.

A model published for non-commercial use only (today: CrisperWhisper) is marked **Non-commercial**. On a self-hosted deployment an administrator may still download it: choosing **Download** first shows the licence and asks for an acknowledgement, and the server refuses the download without it (the audit log records that it was acknowledged). A model whose licence the model manifest pins by hash additionally needs the recorded acceptance described under first-time setup.

The deployment's **model profile** decides which models exist at all. `self_hosted` (the default) offers every compatible model. `hosted` offers only commercially usable models with word timestamps: a model outside it is not listed, cannot be downloaded or made active, and a per-file choice of it is refused with `403 model_not_offered_in_profile`. The cloud edition is always `hosted`; an administrator of a community deployment can tighten the profile to `hosted` with the `asr.model_catalog_profile` system setting, but nothing loosens a cloud build. The Local models panel shows the active profile, read-only.

<ModelLicences />

Only models on this list can be downloaded or selected. Typing a Hugging Face repository name is refused. A deployment that already runs another model keeps running it, but the switch buttons only accept listed models.

## Choose the ASR engine

**Settings → Transcription → Provider & Model → ASR engine** picks the model family that transcribes your files:

- **Auto (speed)** uses Parakeet when it supports the file's language, which is much faster, and Whisper otherwise.
- **Parakeet** is the fastest; files in a language it does not cover go to Whisper.
- **Whisper** covers about 99 languages and is the only family that translates to English.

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

The two Parakeet models and their languages, as NVIDIA's model cards list them:

- **Parakeet TDT 0.6B v3** ([model card](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3)): 25 European languages: Bulgarian, Croatian, Czech, Danish, Dutch, English, Estonian, Finnish, French, German, Greek, Hungarian, Italian, Latvian, Lithuanian, Maltese, Polish, Portuguese, Romanian, Slovak, Slovenian, Spanish, Swedish, Russian and Ukrainian. It is the model used when you choose Parakeet or Auto.
- **Parakeet TDT 0.6B v2** ([model card](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2)): English only. Choose it for one file from the model list on upload or reprocess.

Both are CC-BY-4.0.

An administrator can set the deployment default under the transcription defaults; your own choice wins. The choice only takes effect where the engine backend serves transcription. On a server that still transcribes with the single Whisper model an administrator pinned, the options are disabled and say so.

## Choose a model for one file

Where the engine backend is active, the model choice on upload and reprocess lists every downloaded model, grouped by family (Whisper, Parakeet). Choosing a model that is not downloaded is refused with a message to download it first. On the Python path only the pinned model and the lightweight models can be chosen per file.

## Download a model

1. Open **Settings → Transcription → Provider & Model**, find **Local models**, as a super admin. Other users see the section locked.
2. Choose **Download** on a model. The panel shows free disk space and checks it before starting.
3. Watch the progress bar. You can leave the page; progress also arrives as a live update to the admin who started the download.
4. **Cancel download** stops the download and removes only that model's unfinished files; a partly downloaded model offers **Resume download**.

Only one download runs at a time across the whole deployment. A download interrupted by a restart is reported as failed, and you can start it again. All listed models are public, so no Hugging Face token is needed. If you have saved one under **Speaker Engine**, it is used.

Errors are shown as fixed messages: authentication failed, repository not found, Hugging Face unreachable, disk full, cache not writable, downloads disabled (offline deployment), timed out, or failed.

## Switch the active model

A model must be fully downloaded before it can be made active. Only Whisper models can be the active model of the Python worker; Parakeet models have no **Set active** button and are chosen with the ASR engine setting.

1. Choose **Set active** on a downloaded model and confirm. The dialog says the transcription worker restarts after running jobs finish.
2. The server stores the choice, then asks only the Whisper workers to restart. Jobs already running finish on the old model; new jobs wait for the restarted worker.
3. The panel shows the switch as complete once every restarted worker reports the new model. If no Whisper worker answers, nothing is restarted and you are told so.

The stack itself stays up. Only the transcription worker restarts.

## Cloud transcription providers

Below the model list, **Cloud providers for users** controls which cloud transcription providers plain users may pick and whether they may add their own keys. Shared credentials are the administrator's ASR configurations; the panel shows only a "key set" indicator, never a key. Admins and the server's own default provider are never blocked.

## First-time setup from the command line

`scripts/download-models.sh` pre-populates the engine's pinned model sets (which include the Whisper checkpoint the engine runs) before the first start, for example on an offline host. It does not read `WHISPER_MODEL`: every set of the engine manifest is fetched.
