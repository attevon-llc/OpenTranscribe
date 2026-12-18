"""The pyannote community-1 snapshot the v0.7.0 diarizer used, identified by file digest.

``pyannote/speaker-diarization-community-1`` bundles the segmentation, the WeSpeaker embedding
and the PLDA files in one snapshot (``config.yaml``: ``$model/embedding`` ...). Models are keyed
by the sha256 of their weights, not by name, so a re-uploaded revision is a different key.
Docs: https://huggingface.co/docs/huggingface_hub/package_reference/file_download
(``snapshot_download(..., local_files_only=True)`` resolves the cached snapshot offline).
"""

from __future__ import annotations

import datetime
import os
import platform
import subprocess
from pathlib import Path
from typing import Any

from speaker_bank.errors import BankError
from speaker_bank.keys import model_ref
from speaker_bank.store import REPO_ROOT, sha256_file

# The v0.7.0 producers run in the shipped image, which has no git: the operator names the commit.
COMMIT_ENV = 'OT_BANK_CODE_COMMIT'
REPOSITORY = 'pyannote/speaker-diarization-community-1'
LICENCE = (
    'AMI and ICSI: CC BY 4.0 (University of Edinburgh); see /mnt/nas/datasets/speech/README.md'
)
ATTRIBUTION = (
    'Audio and transcripts from the AMI Meeting Corpus (Carletta et al., 2005) and the ICSI '
    'Meeting Corpus (Janin et al., 2003), University of Edinburgh, CC BY 4.0'
)


def snapshot_dir() -> Path:
    """The cached community-1 snapshot (offline; the bank never downloads)."""
    from huggingface_hub import snapshot_download
    from huggingface_hub.errors import LocalEntryNotFoundError

    try:
        return Path(snapshot_download(REPOSITORY, local_files_only=True))
    except LocalEntryNotFoundError as exc:
        raise BankError(f'{REPOSITORY} is not in the local Hugging Face cache: {exc}') from exc


def embedding_model(snapshot: Path) -> dict[str, Any]:
    """Describe the embedding model of a community-1 snapshot, with its weights hash."""
    weights = snapshot / 'embedding' / 'pytorch_model.bin'
    return dict(
        model_ref(
            'wespeaker-voxceleb-resnet34-LM',
            f'{REPOSITORY}/embedding',
            snapshot.name,
            {'embedding/pytorch_model.bin': sha256_file(weights)},
        )
    )


def segmentation_model(snapshot: Path) -> dict[str, Any]:
    """Segmentation weights plus the PLDA files that decide the chunk-level clustering."""
    weights = {
        'segmentation/pytorch_model.bin': sha256_file(
            snapshot / 'segmentation' / 'pytorch_model.bin'
        ),
        'plda/plda.npz': sha256_file(snapshot / 'plda' / 'plda.npz'),
        'plda/xvec_transform.npz': sha256_file(snapshot / 'plda' / 'xvec_transform.npz'),
    }
    return {
        'kind': 'model',
        **model_ref(
            'pyannote-segmentation-3.0', f'{REPOSITORY}/segmentation', snapshot.name, weights
        ),
    }


def provenance(tool_version: str, *, gpu: str | None = None) -> dict[str, Any]:
    """Provenance fields (recorded in KEY.json, never hashed)."""
    commit = (
        os.environ.get(COMMIT_ENV)
        or subprocess.run(
            ['git', '-C', str(REPO_ROOT), 'rev-parse', 'HEAD'],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
    )
    return {
        'code_commit': commit or 'unknown',
        'tool_version': tool_version,
        'host': platform.platform(),
        'gpu': gpu or 'none',
        'created_utc': datetime.datetime.now(datetime.UTC).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'licence': LICENCE,
        'attribution': ATTRIBUTION,
    }
