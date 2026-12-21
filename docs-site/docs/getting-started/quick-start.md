---
title: "Quick Start Guide"
sidebar_label: "Quick Start"
---

Install OpenTranscribe with the one-line installer. Allow a few minutes plus the model downloads, which are several GB.

## One-Line Installation

Run this single command on any platform (Linux, macOS, Windows WSL2; on Windows run it [inside WSL 2](../installation/gpu-setup.md#windows-wsl2-installation), not in Git Bash):

```bash
curl -fsSL https://raw.githubusercontent.com/attevon-llc/OpenTranscribe/master/setup-opentranscribe.sh | bash
```

The installer will detect your hardware (NVIDIA GPU, Apple Silicon, CPU), write a secure configuration, download the Docker images and set up the `opentranscribe.sh` management script. It verifies the signed release checksums of what it downloads; `--allow-unsigned` accepts a release that publishes none, for that run only.

By default it installs the **full** image (local transcription and speaker detection, on the GPU when one is found). Without an NVIDIA GPU, choose `--lite` (cloud provider for transcription and speaker detection: needs a provider account, audio leaves the machine, small and fast) or `--cpu` (`curl ... | bash -s -- --cpu`: the full image runs everything locally on the CPU, fully private with no provider account, but much slower; a CPU-optimised pipeline is planned, see the [Roadmap](/roadmap)). On an arm64 host such as Apple Silicon it defaults to the lite image, the only one published for arm64. Add `--version vX.Y.Z` to install a specific release instead of the latest one. See [Deployment Variants](../installation/deployment-variants.md) to choose.

## Prerequisites

Before running the installer, ensure you have:

1. **Docker & Docker Compose** installed and running
2. **Internet connection** for downloading images and models
3. Enough RAM and disk for your variant; see [Hardware Requirements](../installation/hardware-requirements.md)

:::info[No HuggingFace account needed]
Every model the engine uses, including the speaker detection models, is ungated, so there is no token to create and no agreement to accept. The installer downloads and verifies them for you (`scripts/ops/download-models.sh`).
:::

## Installation Steps

### Follow the prompts

The installer will ask for:

1. **Whisper Model Size** (default: `large-v3-turbo` — auto-detected based on hardware)
   - `large-v3-turbo` - much faster than `large-v3`, excellent accuracy (default, NVIDIA GPU recommended)
   - `large-v3` - Best accuracy; use it rather than the turbo model if you need translation to English
   - `medium` - Good balance (the installer's pick for NVIDIA GPUs with 4-8GB VRAM)
   - `small` - The installer's pick on Apple Silicon and GPUs under 4GB VRAM
   - `base` - Fast (recommended on CPU-only systems)

      The installer also offers `tiny` and `large-v2`. You can change the model later in `.env` (`WHISPER_MODEL`).

### Start OpenTranscribe

```bash
cd opentranscribe
./opentranscribe.sh start
```

### Open the application

Open your browser and navigate to:

- **Web Interface**: http://localhost:5173
- **API Documentation**: http://localhost:5174/api/docs (disabled on production deployments unless `ENABLE_API_DOCS=true` is set in `.env`)
- **Task Monitor** (Flower): http://localhost:5175/flower

## First Transcription

### 1. Sign In as the Bootstrap Administrator

![/login: Empty sign-in form](/img/screenshots/auth/auth-login.png)

On first start the backend creates one `super_admin` account, `admin@example.com` (or the
address in `INITIAL_ADMIN_EMAIL`). What its password is depends on the deployment:

- **Installer or production install** (the default): unless you set `INITIAL_ADMIN_PASSWORD` in
  `.env` before the first start, a random password is generated and written **once** to the
  backend log. Read it with `./opentranscribe.sh logs backend` and look for
  `Created bootstrap admin ... with a GENERATED password`. A generated password must be changed
  at first sign-in.
- **Development stack** (`./opentr.sh start dev`): `admin@example.com` / `password`.

Other people can create their own accounts from the registration page (email, password, then
"Create Account") unless self-registration is turned off (`ALLOW_OPEN_REGISTRATION=false`, or
Settings → Authentication). Administrators can also require approval of new accounts.

The bootstrap `super_admin` also sees a one-time guided setup wizard (change password, deployment type, security defaults); it can be run again from **Settings → Authentication**.

### 2. Upload a Media File

![Gallery for a new user: Empty library message](/img/screenshots/gallery/gallery-empty-first-login.png)

Click **Add Media** in the gallery, drop a file (up to 15 GB by default, `MAX_UPLOAD_BYTES`) and finish the wizard. Progress shows in the floating upload manager and a notification appears when the transcript is ready; click the file to open it. The full walkthrough is in [Your First Transcription](./first-transcription.md).

## What's Next?

- [LLM Integration](../features/llm-integration.md): add a provider under **Settings → AI & Chat → LLM Provider Configuration** for summaries and chat
- [Authentication Overview](../authentication/overview.md): LDAP, OIDC, SAML, PKI and MFA
- [Speaker Management](../user-guide/speaker-management.md)
- [Collections](../user-guide/collections.md)
- [Search & Filters](../user-guide/search-and-filters.md)

## Common commands

`./opentranscribe.sh` with no arguments lists every command (`start`, `stop`, `logs`, `status`, `update`, `backup`). Updates: [Upgrading](../operations/upgrading.md). Problems: [Troubleshooting](../installation/troubleshooting.md).

## Getting help

[FAQ](../faq.md), [GitHub Issues](https://github.com/attevon-llc/OpenTranscribe/issues), [GitHub Discussions](https://github.com/attevon-llc/OpenTranscribe/discussions). Next: the [User Guide](../user-guide/uploading-files.md).
