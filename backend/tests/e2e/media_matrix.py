"""Browser-side checks for the playback format matrix (``test_media_playback.py``).

Whether a file *plays* is not whether the element reports ``playing``: a black picture and a
silent track both leave the clock running. So the checks read what the browser decoded:

* **picture**: ``videoWidth > 0`` and a frame that is not black. A frame is read through a canvas;
  a direct original comes from the object store on another origin without CORS, which taints the
  canvas, so that case falls back to a screenshot of the element.
* **sound**: Chromium counts decoded audio in ``webkitAudioDecodedByteCount``; Firefox reports the
  track it found in ``mozHasAudio``. Neither is on the element's standard surface, which is why the
  browser name selects the check.
* **route**: which delivery served the file is read from the traffic (a ``main.m3u8`` request means
  an HLS session), never from the app's own state.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from dataclasses import field
from typing import TYPE_CHECKING

from PIL import Image

if TYPE_CHECKING:
    from playwright.sync_api import Page

#: A pixel counts as lit above this luma (0-255); the clips average about 57.
LIT_LUMA = 24
#: At least this share of the frame must be lit for the picture to count as shown.
LIT_SHARE = 0.05

_PLAYLIST = re.compile(r"/hls/([^/]+)/main\.m3u8")

_FRAME_JS = """(litLuma) => {
  const m = document.querySelector('#player');
  if (!m || !(m.videoWidth > 0)) return {width: m ? m.videoWidth : 0, lit: 0, total: 1};
  const c = document.createElement('canvas');
  c.width = 32; c.height = 18;
  const x = c.getContext('2d');
  try {
    x.drawImage(m, 0, 0, 32, 18);
    const d = x.getImageData(0, 0, 32, 18).data;
    let lit = 0;
    for (let i = 0; i < d.length; i += 4) {
      if (0.299 * d[i] + 0.587 * d[i + 1] + 0.114 * d[i + 2] > litLuma) lit += 1;
    }
    return {width: m.videoWidth, lit, total: 32 * 18};
  } catch (e) {
    return {width: m.videoWidth, tainted: true};
  }
}"""


@dataclass
class HlsTraffic:
    """The playlist requests a page made, in order."""

    playlists: list[str] = field(default_factory=list)

    @property
    def tokens(self) -> list[str]:
        """The distinct session tokens, oldest first."""
        seen: list[str] = []
        for url in self.playlists:
            token = _PLAYLIST.search(url)
            if token and token.group(1) not in seen:
                seen.append(token.group(1))
        return seen

    @property
    def used_hls(self) -> bool:
        return bool(self.playlists)


def record_hls(page: Page) -> HlsTraffic:
    """Start recording playlist requests on ``page``."""
    traffic = HlsTraffic()
    page.on(
        "request",
        lambda request: (
            traffic.playlists.append(request.url) if _PLAYLIST.search(request.url) else None
        ),
    )
    return traffic


def _lit_share_of_screenshot(page: Page) -> float:
    """Share of lit pixels in the middle of the media element, from a screenshot of it."""
    shot = page.locator("#player").screenshot()
    image = Image.open(io.BytesIO(shot)).convert("L")
    width, height = image.size
    middle = image.crop((width // 4, height // 4, width * 3 // 4, height * 3 // 4))
    pixels = list(middle.getdata())
    return sum(1 for value in pixels if value > LIT_LUMA) / len(pixels)


def picture_shown(page: Page) -> bool:
    """Whether the element has decoded dimensions and the current frame is not black."""
    frame = page.evaluate(_FRAME_JS, LIT_LUMA)
    if not frame["width"]:
        return False
    if frame.get("tainted"):
        return _lit_share_of_screenshot(page) >= LIT_SHARE
    return bool(frame["lit"] / frame["total"] >= LIT_SHARE)


def sound_decoded_js(browser_name: str) -> str:
    """A predicate over ``m`` that is true once the browser has decoded or found audio."""
    if browser_name == "firefox":
        return "m.mozHasAudio === true && !m.muted && m.volume > 0"
    return "m.webkitAudioDecodedByteCount > 0 && !m.muted && m.volume > 0"
