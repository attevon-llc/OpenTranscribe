#!/usr/bin/env python3
"""Download NLTK's punkt_tab parameters the engine reads, into ``$NLTK_DATA``.

``scripts/ops/download-models.sh`` runs this in a one-shot container of the backend image, beside the
engine's own provisioning (``ot-engine models pull | convert | export-whisper | verify``, which
fetches every speech and text model and runs in the engine image). Nothing here downloads a
model: ``punkt_tab`` is plain data the engine's Punkt port reads for sentence splitting, chunking
and word tokens, and an air-gapped deployment cannot fetch it at runtime. The downloader itself
lives in the sibling ``model_download`` package.

Exit status: 0 when every corpus is in place, 1 otherwise.
"""

import sys
from pathlib import Path


def main() -> int:
    """Fetch the corpora and report; the exit status is the outcome."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from model_download.nltk import download_nltk_data
    from model_download.ui import print_error, print_header, print_info

    print_header('OpenTranscribe NLTK data')
    results = download_nltk_data()
    failed = {name: info for name, info in results.items() if info.get('status') == 'failed'}
    for name, info in failed.items():
        print_error(f'{name}: {info.get("error", "unknown error")}')
    if not failed:
        print_info('NLTK corpora are in place')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
