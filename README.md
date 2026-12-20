<div align="center">
  <img src=".github/assets/logo-banner.png" alt="OpenTranscribe Logo" width="400">

  **Self-hosted transcription and media analysis**
</div>

<!-- BEGIN GENERATED -->
<p align="center">
  <a href="https://github.com/attevon-llc/OpenTranscribe/releases"><img alt="Release" src="https://img.shields.io/github/v/release/attevon-llc/OpenTranscribe"></a>
  <a href="LICENSE"><img alt="Licence" src="https://img.shields.io/github/license/attevon-llc/OpenTranscribe"></a>
  <a href="https://docs.opentranscribe.app"><img alt="Docs" src="https://img.shields.io/badge/docs-opentranscribe.app-blue"></a>
  <a href="https://github.com/attevon-llc/OpenTranscribe/actions/workflows/pre-commit.yml"><img alt="pre-commit" src="https://github.com/attevon-llc/OpenTranscribe/actions/workflows/pre-commit.yml/badge.svg?branch=master"></a>
  <a href="https://github.com/attevon-llc/OpenTranscribe/actions/workflows/codeql.yml"><img alt="CodeQL" src="https://github.com/attevon-llc/OpenTranscribe/actions/workflows/codeql.yml/badge.svg?branch=master"></a>
  <a href="https://scorecard.dev/viewer/?uri=github.com/attevon-llc/OpenTranscribe"><img alt="OpenSSF Scorecard" src="https://api.scorecard.dev/projects/github.com/attevon-llc/OpenTranscribe/badge"></a>
  <a href="https://hub.docker.com/r/davidamacey/opentranscribe-backend"><img alt="Docker pulls" src="https://img.shields.io/docker/pulls/davidamacey/opentranscribe-backend"></a>
  <br>
  <a href="docs-site/docs/developer-guide/architecture.md"><img alt="Python" src="https://img.shields.io/badge/Python-3.13-3776AB"></a>
  <a href="docs-site/docs/developer-guide/architecture.md"><img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-0.136-009688"></a>
  <a href="docs-site/docs/developer-guide/architecture.md"><img alt="Rust engine" src="https://img.shields.io/badge/Rust-1.97.1-B7410E"></a>
  <a href="docs-site/docs/developer-guide/architecture.md"><img alt="SvelteKit" src="https://img.shields.io/badge/SvelteKit-3-FF3E00"></a>
  <a href="docs-site/docs/installation/docker-compose.md"><img alt="Docker Compose" src="https://img.shields.io/badge/Docker-Compose-2496ED"></a>
  <a href="docs-site/docs/operations/kubernetes.md"><img alt="Helm" src="https://img.shields.io/badge/Helm-chart-0F1689"></a>
  <a href="docs-site/docs/installation/offline-installation.md"><img alt="Offline" src="https://img.shields.io/badge/install-offline-555555"></a>
  <a href="docs-site/docs/installation/offline-windows-installer.md"><img alt="Windows installer" src="https://img.shields.io/badge/installer-Windows-0078D4"></a>
  <a href="docs-site/docs/installation/gpu-setup.md"><img alt="NVIDIA GPU" src="https://img.shields.io/badge/GPU-NVIDIA-76B900"></a>
</p>
<!-- END GENERATED -->

> **Project status: active development.** The default branch tracks ongoing work and may
> contain unreleased features. For a stable deployment install a published
> [release](https://github.com/attevon-llc/OpenTranscribe/releases); the installer below pins your
> deployment to the latest one.

OpenTranscribe transcribes audio and video, tells the speakers apart, and lets you search,
summarize and chat with the result. The speech and media work runs on your own hardware in one
Rust service, the engine (`ot-engine`); a Python API and Celery workers handle accounts, storage,
search and the optional language-model features.

> **Note**: This application is 99.9% written by AI using frontier models from commercial providers, demonstrating the power of AI-assisted development.

<p align="center">
  <img src="docs-site/static/img/opentranscribe-workflow.gif" alt="OpenTranscribe workflow: upload, transcribe, identify speakers, tag and collect" width="800">
</p>

## Why OpenTranscribe

- **Local by default.** Transcription, speaker detection, search and redaction run on your
  hardware. Audio leaves it only if you choose a cloud provider.
- **Speakers and search.** Any number of speakers is found and recognised across recordings;
  hybrid keyword and semantic search and cited AI chat work over everything you upload.
- **Built for operators.** Docker Compose, offline and air-gapped installs, LDAP, OIDC, SAML and
  PKI sign-in, redaction, legal holds and audit logs, in 12 interface languages.

## Quick start

1. Have Docker with Compose, 8 GB of RAM (16 GB recommended) and, ideally, an NVIDIA GPU
   ([hardware requirements](docs-site/docs/installation/hardware-requirements.md)).
2. Install the latest release:

   ```bash
   curl -fsSL https://raw.githubusercontent.com/attevon-llc/OpenTranscribe/master/setup-opentranscribe.sh | bash
   ```

3. Start it and open <http://localhost:5173>:

   ```bash
   cd opentranscribe && ./opentranscribe.sh start
   ```

From a source checkout use `./opentr.sh start dev`. Upgrading from 0.6.x: read
[Upgrading to 0.7.0](docs-site/docs/operations/upgrading-to-0-7-0.md) first.

## Documentation

Everything else is on <https://docs.opentranscribe.app>, in `docs-site/docs/`:

- [Getting started](docs-site/docs/getting-started/quick-start.md) and
  [installation](docs-site/docs/installation/docker-compose.md), including
  [offline](docs-site/docs/installation/offline-installation.md) and
  [GPU setup](docs-site/docs/installation/gpu-setup.md)
- [User guide](docs-site/docs/user-guide/uploading-files.md) and
  [features](docs-site/docs/features/transcription.md)
- [Authentication](docs-site/docs/authentication/overview.md) and
  [configuration](docs-site/docs/configuration/environment-variables.md)
- [Operations](docs-site/docs/operations/runbooks.md) and
  [troubleshooting](docs-site/docs/installation/troubleshooting.md)
- [Security and compliance](docs-site/docs/compliance/index.md)
- [Developer guide](docs-site/docs/developer-guide/architecture.md),
  [contributing](docs/CONTRIBUTING.md) and the [roadmap](https://docs.opentranscribe.app/roadmap)

Questions and bugs: [GitHub Issues](https://github.com/attevon-llc/OpenTranscribe/issues).

## License

Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0); see [LICENSE](LICENSE).
Third-party notices are in [NOTICE](NOTICE).

## Acknowledgments

Built on OpenAI Whisper, NVIDIA Parakeet, pyannote.audio and speakrs, OpenSearch, FastAPI, Svelte
and FFmpeg; the full list is on the [acknowledgements page](docs-site/docs/legal/acknowledgements.md).
