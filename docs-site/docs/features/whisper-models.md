---
title: "Whisper models: catalog and measurements"
description: "Whisper models: catalog and measurements"
---
![/settings > Transcription > Model library: Install, Set active, Recommended, progress](/img/screenshots/settings/settings-model-library.png)

Part of [features/local-transcription-models](./local-transcription-models.md).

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
OT_ENGINE_OPTIONAL_SETS=whisper-small-native,whisper-large-v3-native ./scripts/ops/download-models.sh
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

**CrisperWhisper** (`nyralabs/CrisperWhisper`, formerly `nyrahealth/CrisperWhisper`) is Large V3 fine-tuned by its authors for verbatim transcription: it keeps fillers (`[UM]`, `[UH]`), repetitions and false starts, and writes every space as a token of its own, so a pause between two words is timed and the next word starts where its speech starts. The engine runs it on the same runtime as the other Whisper models, timing words on the alignment heads its authors trained (its `generation_config.json`). Its licence is CC-BY-NC-4.0, **non-commercial use only**: it is offered on self-hosted deployments only (the hosted profile never lists it), its download asks you to acknowledge the licence, and the engine's set (`OT_ENGINE_OPTIONAL_SETS=whisper-crisperwhisper-native`) is pulled only after its licence is accepted (on a terminal, or with the token `models list --gated` prints in `OT_ACCEPT_LICENCES`). When you measure its word error rate, score with the Whisper text normaliser (`scripts/bench/score_asr_parity.py --normalizer whisper`), which drops bracketed fillers and hesitations on both sides; a plain comparison counts every verbatim filler and repetition as an error against references that leave them out.

## Which model stays loaded

A home install runs **one file model**: the ASR engine setting **Whisper** (the default) and the
Whisper size you choose. That size is the one that runs: a model chosen for one file, else the
model chosen in **Settings > Transcription**, else `WHISPER_MODEL`. A chosen model the engine does
not serve fails the file at once with a message that it is not installed; it never runs on another
model. The model download (`download-models`, `update`) fetches the model `WHISPER_MODEL` names,
and the launchers warn at start when it is missing.

**Changing the model applies live.** Choosing another model in **Settings > Transcription > Model
library** takes effect from the next file, with nothing restarted: every job names the model the
settings choose, and the engine holds one Whisper model at a time. The first file on the new model
loads it (about 2 s for Large V3 Turbo on an RTX 3080 Ti) after the engine has given the previous
model back; a file still running on the previous model finishes on it first, and that model is
given back once its work is done. The chosen model then stays loaded until another is chosen, or
until another model (speaker detection, search, redaction) needs its room. When the engine
restarts, or with one engine per card (`--gpu-scale`), each engine loads the chosen model on its
first file, so every engine follows the setting without a restart. A model that is not installed
shows **Download and use**: it downloads and verifies the model, then makes it the active one; if
the download fails, the model that was active stays active and the library says so.

`WHISPER_MODEL` only decides the model the engine starts with when nothing was chosen in the
settings, and which model the slot is built for at start (`./opentr.sh` and `./opentranscribe.sh`
pick a `light-*` class for Tiny, Base, Small, their English builds and Distil Large V3 when that
model is downloaded, unless you set `OT_ENGINE__GPU__CLASSES` yourself). That still matters on a
4 GB card, where the slot must hold a light model to start, and on a CPU engine, which runs only
the slot's model.

No recognition model is pinned (loaded at start and never evicted) on any shipped profile. Only the
chosen file model stays loaded when idle (the chosen Whisper model, and the chosen Parakeet model
when files run on Auto or Parakeet), once a file that runs the settings' choice or a live session has
named it to the engine: a model a file asked for by name and the live streaming model are given back
once idle (`text.idle_evict_s`, 900 s) or when another model needs the room. Parakeet loads on the
first job that needs it; the live streaming model loads with the first live session, only when it
has room beside the chosen file models, and is given back when the last session ends. Live Whisper captions run on the chosen model too. A lazy model costs its
load on the first file after it was given back; on an RTX 3080 Ti (December 2026)
`ot_engine_model_load_seconds` recorded 1.9 to 2.5 s for large-v3-turbo (nine starts) and 1.0 and
4.3 s for Parakeet v3 (two starts). An operator can still pin a model in the operator file
(`residency = "pinned"` under its model table; model tables cannot be set from the environment);
`ot-engine config check` sums the pinned leases against the budget.

**More capability: Auto and Parakeet.** The settings **Auto** (Parakeet for the languages it
covers, Whisper otherwise) and **Parakeet** are opt-in. They keep a Parakeet model and a Whisper
model on the card, which suits a larger card or a server many people share. Under either, the
Whisper size you chose is the one that transcribes every file routed to Whisper, and it also
identifies the language, so no second Whisper model is loaded for those files. A Parakeet-first
install still needs Whisper: the engine identifies the language of every file before Parakeet
runs, even when you set the language, so Whisper is loaded beside Parakeet. A smaller Whisper
costs less memory there but identifies languages less reliably (not measured).
