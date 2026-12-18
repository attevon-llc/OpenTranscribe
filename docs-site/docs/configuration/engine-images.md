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
