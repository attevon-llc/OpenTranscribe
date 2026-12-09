"""``MediaPlayer.wait_until_playable`` presses the busy overlay's Retry instead of timing out.

The e2e workers share the engine's few playback sessions, so a page can load while every slot is
taken. The app answers with a "busy" overlay and a Retry button; the page object has to do what
a viewer does, or a full engine reads as a broken player.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

# The e2e page objects import playwright at module level; the gate's test image deliberately
# installs none (requirements-test.txt), so the module is skipped there and runs wherever the
# e2e tooling (requirements-dev.txt) is present.
PlaywrightTimeoutError = pytest.importorskip(
    "playwright.sync_api", reason="e2e page objects import playwright; not in the test image"
).TimeoutError

E2E_DIR = Path(__file__).resolve().parents[1] / "e2e"


@pytest.fixture(scope="module")
def media_player_module():
    spec = importlib.util.spec_from_file_location("e2e_media_player", E2E_DIR / "media_player.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    yield module
    sys.modules.pop(spec.name, None)


class _Locator:
    def __init__(self, shown: list[bool], clicks: list[int]) -> None:
        self._shown = shown
        self._clicks = clicks
        self.first = self

    def count(self) -> int:
        return 1 if self._shown[0] else 0

    def click(self) -> None:
        self._clicks.append(1)
        self._shown[0] = False


class _Page:
    def __init__(self, shown: list[bool], clicks: list[int]) -> None:
        self.selectors: list[str] = []
        self._locator = _Locator(shown, clicks)

    def locator(self, selector: str) -> _Locator:
        self.selectors.append(selector)
        return self._locator


def _player(module, *, busy_for: int, never_ready: bool = False):
    shown = [True]
    clicks: list[int] = []
    attempts = {"n": 0}
    player = module.MediaPlayer(_Page(shown, clicks), ".c", "#player")

    def wait_for_metadata(timeout: int = 0) -> None:
        attempts["n"] += 1
        if never_ready or attempts["n"] <= busy_for:
            raise PlaywrightTimeoutError("no metadata")

    player.wait_for_metadata = wait_for_metadata
    return player, clicks, attempts


def test_presses_retry_while_busy_and_returns_once_the_media_has_metadata(media_player_module):
    player, clicks, attempts = _player(media_player_module, busy_for=1)

    player.wait_until_playable(timeout=60_000)

    assert clicks == [1]
    assert attempts["n"] == 2
    assert '[data-status="busy"] .status-action' in player.page.selectors


def test_returns_at_once_for_a_player_that_is_ready(media_player_module):
    player, clicks, attempts = _player(media_player_module, busy_for=0)

    player.wait_until_playable()

    assert clicks == []
    assert attempts["n"] == 1


def test_a_player_that_never_loads_still_fails_at_the_deadline(media_player_module):
    player, _, _ = _player(media_player_module, busy_for=0, never_ready=True)

    with pytest.raises(PlaywrightTimeoutError):
        player.wait_until_playable(timeout=0)
