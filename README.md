<div align="center">
  <img src=".github/assets/logo-banner.png" alt="OpenTranscribe Logo" width="400">

  **Self-hosted transcription and media analysis**
</div>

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
  <img src="docs-site/static/img/screenshots/gallery/gallery-overview.png" alt="OpenTranscribe gallery with the demo library: filters, speakers and transcripts" width="800">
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
