"""The ``punkt_tab`` download: the sentence-boundary parameters the engine's Punkt port reads.

The engine (``Text.Sentences``, ``Text.WordTokens``, transcript assembly) loads NLTK's
``punkt_tab`` parameter files from ``$NLTK_DATA/tokenizers/punkt_tab``. They are plain data, so
this module needs no NLTK package: it fetches the upstream zip (nltk_data's ``punkt_tab``
package), checks it against a pinned sha256, and unpacks it with the standard library.
"""

import hashlib
import logging
import os
import tempfile
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

from model_download.ui import print_error, print_header, print_info, print_success

logger = logging.getLogger(__name__)

#: nltk_data's package (https://github.com/nltk/nltk_data, ``packages/tokenizers/punkt_tab.zip``).
PUNKT_TAB_URL = (
    'https://raw.githubusercontent.com/nltk/nltk_data/gh-pages/packages/tokenizers/punkt_tab.zip'
)
PUNKT_TAB_SHA256 = 'e57f64187974277726a3417ca6f181ec5403676c717672eef6a748a7b20e0106'
#: A file every language directory of the package has; its presence means the package is in place.
PUNKT_TAB_MARKER = Path('tokenizers/punkt_tab/english/ortho_context.tab')
FETCH_TIMEOUT_S = 120

# build_opener's defaults also include ftp: and data: handlers; only https and file are wanted.
_FETCH_OPENER = urllib.request.OpenerDirector()
for _handler in (
    urllib.request.HTTPSHandler,
    urllib.request.FileHandler,
    urllib.request.HTTPRedirectHandler,
    urllib.request.HTTPDefaultErrorHandler,
    urllib.request.HTTPErrorProcessor,
):
    _FETCH_OPENER.add_handler(_handler())


def _fetch(url: str, dest: Path) -> str:
    """Download ``url`` to ``dest`` and return its sha256 (the stream is hashed as written)."""
    if urllib.parse.urlparse(url).scheme not in ('https', 'file'):
        raise ValueError(f'refusing to fetch {url!r}: only https and file URLs are allowed')
    digest = hashlib.sha256()
    with _FETCH_OPENER.open(url, timeout=FETCH_TIMEOUT_S) as reply, Path(dest).open('wb') as out:
        for block in iter(lambda: reply.read(1 << 20), b''):
            digest.update(block)
            out.write(block)
    return digest.hexdigest()


def _unpack(archive: Path, root: Path) -> None:
    """Extract ``archive`` under ``root``, refusing any member that would land outside it."""
    base = os.path.realpath(root)
    with zipfile.ZipFile(archive) as zf:
        for member in zf.namelist():
            target = os.path.realpath(Path(base) / member)
            if os.path.commonpath([base, target]) != base:
                raise ValueError(f'{member!r} is outside {base}')
        zf.extractall(base)


def download_nltk_data(
    url: str = PUNKT_TAB_URL, sha256: str = PUNKT_TAB_SHA256
) -> dict[str, dict[str, object]]:
    """Fetch ``punkt_tab`` into ``$NLTK_DATA`` (default ``~/.cache/nltk_data``) unless present.

    Args:
        url: The package zip (tests pass a local file).
        sha256: The digest the zip must have.

    Returns:
        ``{'nltk': {...}}`` with ``status`` ``downloaded``, ``present`` or ``failed``.
    """
    print_header('Downloading Punkt sentence parameters')
    root = Path(os.environ.get('NLTK_DATA') or (Path.home() / '.cache' / 'nltk_data'))
    try:
        root.mkdir(parents=True, exist_ok=True)
        if (root / PUNKT_TAB_MARKER).is_file():
            print_info(f'punkt_tab already present in {root}')
            return {'nltk': {'packages': ['punkt_tab'], 'path': str(root), 'status': 'present'}}
        with tempfile.TemporaryDirectory(dir=root) as scratch:
            archive = Path(scratch) / 'punkt_tab.zip'
            print_info(f'Fetching {url}')
            got = _fetch(url, archive)
            if got != sha256:
                raise ValueError(f'punkt_tab.zip has sha256 {got}, expected {sha256}')
            _unpack(archive, root / 'tokenizers')
        if not (root / PUNKT_TAB_MARKER).is_file():
            raise ValueError(f'the package did not contain {PUNKT_TAB_MARKER}')
        print_success(f'punkt_tab installed in {root}')
        return {'nltk': {'packages': ['punkt_tab'], 'path': str(root), 'status': 'downloaded'}}
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        logger.exception('punkt_tab download failed')
        print_error(f'Failed to download punkt_tab: {exc}')
        return {'nltk': {'status': 'failed', 'error': str(exc)}}
