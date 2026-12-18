"""The About baseline must not depend on which build the capture stack runs.

The dialog's header build line is masked, but two other regions follow the SERVER build: the
"version mismatch" notice and the source-offer link text (exact commit versus repository root
plus a caveat). ``pin_server_build`` answers ``GET /api/version`` with an unidentified build so
both are in one fixed state on every stack. The browser half is exercised by the visual phase.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import ModuleType
from typing import Any

_E2E_DIR = Path(__file__).resolve().parents[2] / "e2e"


def _load(name: str) -> ModuleType:
    if str(_E2E_DIR) not in sys.path:
        sys.path.insert(0, str(_E2E_DIR))
    module = __import__(name)
    assert isinstance(module, ModuleType)
    return module


capture = _load("_visual_capture")


class _Route:
    def __init__(self, method: str) -> None:
        self.request = type("Request", (), {"method": method})()
        self.fulfilled: dict[str, Any] | None = None
        self.continued = False

    def fulfill(self, *, json: dict[str, Any]) -> None:
        self.fulfilled = json

    def continue_(self) -> None:
        self.continued = True


class _Page:
    def __init__(self) -> None:
        self.routes: list[tuple[str, Any]] = []

    def route(self, pattern: str, handler: Any) -> None:
        self.routes.append((pattern, handler))


def test_version_endpoint_is_answered_with_an_unidentified_build() -> None:
    page = _Page()
    capture.pin_server_build(page)
    assert [pattern for pattern, _ in page.routes] == ["**/api/version"]
    route = _Route("GET")
    page.routes[0][1](route)
    assert route.fulfilled == {"version": "", "git_sha": ""}
    assert not route.continued


def test_other_methods_reach_the_server() -> None:
    page = _Page()
    capture.pin_server_build(page)
    route = _Route("POST")
    page.routes[0][1](route)
    assert route.continued
    assert route.fulfilled is None
