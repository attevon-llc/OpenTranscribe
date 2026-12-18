"""The HLS playback token never reaches uvicorn's access log.

The token in ``/api/files/{uuid}/hls/{token}/...`` is a bearer credential for up to
``MEDIA_URL_EXPIRE_SECONDS`` (``services/playback/tokens.py``). uvicorn logs every request's
full path on the ``uvicorn.access`` logger, through its own handler (``propagate=False``), so
the root handler's filters never see those records: the filter must sit on that logger.

The records here are built the way uvicorn 0.54 builds them (``protocols/http/h11_impl.py``)
and formatted with uvicorn's own ``AccessFormatter``, which unpacks ``record.args`` into
exactly five fields, so a filter that changed the tuple's shape would fail here too.
"""

from __future__ import annotations

import io
import logging

import pytest
from uvicorn.logging import AccessFormatter

from app.core.logging_config import REDACTED_PATH_SEGMENT
from app.core.logging_config import configure_logging
from app.services.playback import tokens

pytestmark = pytest.mark.unit

_FILE = "3f1c2a4e-9b7d-4c1e-8a2f-5d6e7f809a1b"


def _minted_token() -> str:
    """A token exactly as the backend mints it, so the test sees the real URL segment."""
    return tokens.issue(
        tokens.PlaybackToken(
            file_uuid=_FILE,
            user_id=7,
            owner_id=7,
            org_id=None,
            session_id="9d6f2b0e-0000-4000-8000-000000000001",
            route="hls_video",
            audio_stream_index=None,
            max_height=720,
            expires_at=1_800_000_000,
            segment_count=100,
        )
    )


_TOKEN = _minted_token()


@pytest.fixture
def access_log():
    """``uvicorn.access`` with a capturing handler, restored afterwards (root logger too)."""
    root = logging.getLogger()
    root_handlers, root_level = list(root.handlers), root.level
    logger = logging.getLogger("uvicorn.access")
    saved = (list(logger.handlers), list(logger.filters), logger.propagate, logger.level)
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(AccessFormatter('%(client_addr)s - "%(request_line)s" %(status_code)s'))
    logger.handlers = [handler]
    logger.filters = []
    logger.propagate = False
    logger.setLevel(logging.INFO)
    configure_logging()
    yield logger, stream
    logger.handlers, logger.filters, logger.propagate, logger.level = (
        saved[0],
        saved[1],
        saved[2],
        saved[3],
    )
    for h in list(root.handlers):
        root.removeHandler(h)
    for h in root_handlers:
        root.addHandler(h)
    root.setLevel(root_level)


def _request(logger: logging.Logger, path: str, status: int = 200) -> None:
    logger.info('%s - "%s %s HTTP/%s" %d', "10.0.0.7:51234", "GET", path, "1.1", status)


@pytest.mark.parametrize("tail", ["main.m3u8", "init.mp4", "seg/12.m4s", "seg/12.m4s?_hls_retry=1"])
def test_the_token_segment_of_an_hls_request_is_replaced(access_log, tail) -> None:
    logger, stream = access_log
    _request(logger, f"/api/files/{_FILE}/hls/{_TOKEN}/{tail}", 206)

    line = stream.getvalue()
    assert _TOKEN not in line
    assert f"GET /api/files/{_FILE}/hls/{REDACTED_PATH_SEGMENT}/{tail} HTTP/1.1" in line
    assert line.rstrip().endswith(" 206 Partial Content")


def test_other_requests_are_logged_unchanged(access_log) -> None:
    logger, stream = access_log
    _request(logger, f"/api/files/{_FILE}/stream-url?media_type=video")

    assert f"GET /api/files/{_FILE}/stream-url?media_type=video HTTP/1.1" in stream.getvalue()


def test_configuring_twice_installs_one_filter(access_log) -> None:
    logger, _ = access_log
    configure_logging()
    configure_logging()

    assert len(logger.filters) == 1
