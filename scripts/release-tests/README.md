# OpenTranscribe Release-Test Harness

End-to-end validation for every release, run through `./scripts/release/release.sh` (the
`rehearse` stage), which needs the live stack stopped. Four scenarios:

| Script | What it proves |
|---|---|
| `test-fresh-install.sh` | The documented `setup-opentranscribe.sh` one-liner ends in a working stack on the current release |
| `test-upgrade.sh` | A user with real data on the previous release can follow the upgrade path and find the data intact and migrations applied |
| `test-lite-mode.sh` | The no-GPU lite topology and pipeline (cloud-only ASR, mocked) run the real upload to summary path |
| `test-cold-model-download.sh` | `download-models.sh` provisions the engine models from an empty cache |

Scenarios A and B run the shipped commands (`./opentranscribe.sh start` and `update`), never
the development script `./opentr.sh`. Every resource the harness creates carries the label
`com.opentranscribe.release-test=*`, and teardown removes only those.

## Where the detail is

- Scenarios, isolation, the secrets file, crash recovery and known limits:
  [Releasing](../../docs-site/docs/developer-guide/releasing.md), "The rehearsal scenarios".
- Stage contracts, exit codes and the version-facts rule: [release/CLAUDE.md](../release/CLAUDE.md).
- Conventions for this folder: [CLAUDE.md](CLAUDE.md).
