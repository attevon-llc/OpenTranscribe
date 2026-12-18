---
title: "Engine images per GPU family"
description: "Engine images per GPU family"
---

Part of [Deployment Variants](../installation/deployment-variants.md).

## Engine images per GPU family

The engine is published as one image per GPU family, plus the CPU image. They are built from the
same source; what differs is which GPU kernels of the speaker model they carry.

| Image | Cards | Used by |
|---|---|---|
| `opentranscribe-engine` | NVIDIA RTX 30 / Ampere (also runs RTX 40 / Ada) | Full and CPU-only, unless you name another |
| `opentranscribe-engine-rtx40` | NVIDIA RTX 40 / Ada | Named by you |
| `opentranscribe-engine-rtx50` | NVIDIA RTX 50 / Blackwell | Named by you |
| `opentranscribe-engine-sm90` | NVIDIA H100 / Hopper | Named by you |
| `opentranscribe-engine-sm75` | NVIDIA RTX 20 / Turing | Named by you |
| `opentranscribe-engine-lite` | None (CPU only; amd64 and arm64) | Lite |

Nothing picks the family for you, but an image without the kernels for the card refuses to start
and names the image to use (an RTX 50 card on the default image, for example). On a card other
than RTX 30 / RTX 40, set the image in `.env` and restart:

```bash
OT_ENGINE_IMAGE=davidamacey/opentranscribe-engine-rtx50:latest
```

The RTX 40 and H100 images carry the same speaker-model kernels as the default image; they exist
so the image can be named for the card. With `--gpu-scale` every engine runs the image
`OT_ENGINE_IMAGE` names, so put cards of one family in one stack
([Multi-GPU Scaling](./multi-gpu-scaling.md)). Lite always runs the CPU image; set
`OT_ENGINE_LITE_IMAGE` only to pin another tag of it.

### Cards without a shipped profile

Any other NVIDIA card an engine image serves (an RTX 40 or RTX 50 card, an RTX 3090, an A100,
an H100) starts with `gpu.profile = "auto"` too. The engine derives its profile at start from
the card's NVML total memory, SM count and compute capability, by the same rules (the same code
checks the shipped provisional profiles), and names it after the card:
`derived-sm89-24564mib-128sm` is a card of compute capability 8.9 with 24564 MiB and 128 SMs.
Every derived value is provisional, with the same WARN, `/healthz` and `config check` reports as
above. `gpu.profile` can name a derived profile on any host, so
`ot-engine config check` on a file with `[gpu] profile = "derived-sm89-24564mib-128sm"` shows
what such a card would start with.

The compute capability picks the kernel tier:

| Compute capability | Tier | Cards | Image |
|---|---|---|---|
| 7.5 | `sm75` | RTX 20, T4 | `opentranscribe-engine-sm75` or any other CUDA image |
| 8.0 | `sm80` | A100 | `opentranscribe-engine` (or any CUDA image except `-sm75`) |
| 8.6, 8.7 | `sm86` | RTX 30, A10G, A6000 | `opentranscribe-engine` (or any CUDA image except `-sm75`) |
| 8.9 | `sm89` | RTX 40, L4, L40S | `opentranscribe-engine-rtx40` or `opentranscribe-engine` |
| 9.0 | `sm90` | H100, H200 | `opentranscribe-engine-sm90` or `opentranscribe-engine` |
| 12.x | `sm120` | RTX 50 | `opentranscribe-engine-rtx50` |

A card of any other compute capability (before Turing, or 10.x and 11.x) is refused at start with
a message naming its capability; name a profile with `gpu.profile` to run on it anyway. An image
whose speaker-model kernels stop below the card's tier refuses it too and names the image to use:
the RTX 30 / RTX 40 / H100 images on an RTX 50 card, the `-sm75` image on anything newer than
Turing. An 8 GB card fits the default models. A smaller one fails the VRAM budget check like any
profile does (the message names `gpu.vram_budget_mb` or the lazy Whisper's lease); start it with
the 4 GB class and a light Whisper (`gpu.classes = ["vram-4g","light-small"]`, below).

`./opentr.sh start dev --with-engine-sweep` (never automatic) mounts
`engine/config/operator.sweep.toml`: values marked **SWEEP-ONLY, NOT MEASURED**. As an operator
file it overrides the profile, measured values included, so use it only for functional tests on a
card whose profile still has pending values; numbers taken with it are not release numbers.
