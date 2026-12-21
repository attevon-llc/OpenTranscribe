"""
E2E: Settings > Transcription > Model library (issue #1246).

Every route the library uses is fulfilled in the browser with scripted responses, so nothing
reaches the backend for them: no install starts, no engine call, no model file or worker change,
no dev data touched. The real engine install (``AdminService.InstallModelSet``), its cancel and the
uninstall are covered by the backend endpoint tests and the engine's own tests.

Scripted routes (a fixed-sentence UI must work from the error *code* alone):
    GET  /api/admin/local-models                catalog + the engine's install state per model
    POST /api/admin/local-models/install        202 the install the engine started
    POST /api/admin/local-models/install/cancel 200 cancelled
    POST /api/admin/local-models/uninstall      200 removed
    POST /api/asr-settings/local-model/set      200
    GET  /api/asr-settings/local-model/active   the active model

The library re-reads the catalog every 3 s while an install runs, so a scripted install finishes
in ~7 s: first read 40% downloaded, second "checking files", third installed and served.

Requirements: dev environment running, super_admin ``admin@example.com`` / ``password``.

Run:
    pytest backend/tests/e2e/test_local_models.py -v
    DISPLAY=:11 pytest backend/tests/e2e/test_local_models.py -v --headed
"""

from __future__ import annotations

import json
import re
from typing import Any

import pytest
from playwright.sync_api import BrowserContext
from playwright.sync_api import Page
from playwright.sync_api import Route
from playwright.sync_api import expect

pytestmark = pytest.mark.settings

GB = 1_000_000_000
MODEL = "large-v3"


def _model(model_id: str, **over: Any) -> dict[str, Any]:
    base = {
        "id": model_id,
        "display_name": model_id,
        "repo_id": f"Systran/faster-whisper-{model_id}",
        "approx_bytes": 3 * GB,
        "vram_hint_gb": 10,
        "language_support": "multilingual",
        "supports_translation": True,
        "is_default": False,
        # "Set active" is offered only for the whisper family.
        "family": "whisper",
        "language_count": 99,
        "timestamp_grid_ms": 20,
        "licence_id": "MIT",
        "licence_url": "https://opensource.org/license/mit",
        "commercial_use": True,
        "restricted": False,
        "recommended_for": [],
        "licence_acceptance_required": False,
        "licence_accepted": True,
        "licence_version": None,
        "installed": False,
        "served": False,
        "install": None,
        "is_active": False,
        "precisions": [],
        "precision": None,
        "precision_pending": False,
    }
    base.update(over)
    return base


def _job(status: str, done: int, percent: float | None) -> dict[str, Any]:
    return {
        "model_id": MODEL,
        "status": status,
        "bytes_done": done,
        "bytes_total": 3 * GB,
        "percent": percent,
        "error_code": None,
    }


class ScriptedEngine:
    """The library routes, with the requests recorded for assertions."""

    def __init__(self) -> None:
        self.installed = False
        self.active = "tiny"
        self.job: dict[str, Any] | None = None
        self.reads_since_start = 0
        self.calls: list[str] = []

    def _advance(self) -> None:
        """One catalog read of a running install: downloading, then checking, then installed."""
        if self.job is None or self.job["status"] not in ("pulling", "verifying"):
            return
        self.reads_since_start += 1
        if self.reads_since_start == 1:
            self.job = _job("pulling", int(1.2 * GB), 40.0)
        elif self.reads_since_start == 2:
            self.job = _job("verifying", 3 * GB, None)
        else:
            self.installed = True
            self.job = _job("installed", 3 * GB, 100.0)

    def catalog(self) -> dict[str, Any]:
        self._advance()
        running = self.job is not None and self.job["status"] in ("pulling", "verifying")
        return {
            "models": [
                _model(
                    "tiny",
                    approx_bytes=75_000_000,
                    vram_hint_gb=1,
                    installed=True,
                    served=True,
                    is_active=self.active == "tiny",
                ),
                _model(
                    MODEL,
                    installed=self.installed,
                    served=self.installed,
                    install=self.job,
                    is_active=self.active == MODEL,
                ),
                _model("medium", approx_bytes=int(1.5 * GB), vram_hint_gb=5),
            ],
            "streaming_models": [],
            "profile": "self_hosted",
            "engine_reachable": True,
            "installing": MODEL if running else None,
            "active_model": self.active,
        }

    def start(self) -> dict[str, Any]:
        self.reads_since_start = 0
        self.job = _job("pulling", 0, 0.0)
        return self.job

    def cancel(self) -> None:
        self.job = _job("cancelled", int(1.2 * GB), None)

    def uninstall(self) -> None:
        self.installed = False
        self.job = None


def _json(route: Route, body: dict[str, Any], status: int = 200) -> None:
    route.fulfill(status=status, content_type="application/json", body=json.dumps(body))


def _model_id(route: Route) -> str:
    body = json.loads(route.request.post_data or "{}")
    assert body["model_id"] == MODEL
    return str(body["model_id"])


def _install(context: BrowserContext, script: ScriptedEngine) -> None:
    def catalog(route: Route) -> None:
        script.calls.append("GET catalog")
        _json(route, script.catalog())

    def start(route: Route) -> None:
        script.calls.append("POST install")
        assert json.loads(route.request.post_data or "{}") == {"model_id": MODEL}
        _json(route, script.start(), 202)

    def cancel(route: Route) -> None:
        script.calls.append("POST cancel")
        script.cancel()
        _json(route, {"model_id": _model_id(route), "cancelled": True})

    def uninstall(route: Route) -> None:
        script.calls.append("POST uninstall")
        script.uninstall()
        _json(route, {"model_id": _model_id(route), "removed": True})

    def set_model(route: Route) -> None:
        script.calls.append("POST set")
        script.active = json.loads(route.request.post_data or "{}")["model_name"]
        _json(route, {"model_name": script.active, "message": "ok"})

    def active(route: Route) -> None:
        _json(
            route,
            {
                "active_model": script.active,
                "source": "database",
                "available_models": [],
                "model_info": {
                    "display_name": script.active,
                    "description": "",
                    "supports_translation": True,
                    "supports_diarization": True,
                    "language_support": "multilingual",
                },
            },
        )

    # Exact-path patterns: `.../local-models$` does not match `.../local-models/install`.
    context.route(re.compile(r".*/api/admin/local-models$"), catalog)
    context.route(re.compile(r".*/api/admin/local-models/install$"), start)
    context.route(re.compile(r".*/api/admin/local-models/install/cancel$"), cancel)
    context.route(re.compile(r".*/api/admin/local-models/uninstall$"), uninstall)
    context.route(re.compile(r".*/api/asr-settings/local-model/set$"), set_model)
    context.route(re.compile(r".*/api/asr-settings/local-model/active$"), active)


@pytest.fixture
def library_page(browser, shared_auth_state: str, base_url: str):
    """A logged-in page with the library routes scripted; yields (page, script)."""
    context = browser.new_context(
        storage_state=shared_auth_state,
        viewport={"width": 1600, "height": 1200},
        ignore_https_errors=True,
    )
    script = ScriptedEngine()
    _install(context, script)
    try:
        page = context.new_page()
        page.goto(base_url)
        page.wait_for_selector(".user-button", timeout=30000)
        yield page, script
    finally:
        context.close()


def _open_library(page: Page) -> None:
    page.locator(".user-button").click()
    page.locator(".dropdown-menu .dropdown-item", has_text="Settings").first.click()
    expect(page.locator(".settings-modal")).to_be_visible(timeout=10000)
    page.locator(".settings-sidebar .nav-item", has_text=re.compile("^Transcription")).first.click()
    page.locator("#tab-tx-library").click()
    expect(page.get_by_test_id("local-model-library")).to_be_visible(timeout=15000)
    expect(page.get_by_test_id(f"local-model-{MODEL}")).to_be_visible(timeout=10000)


def _button(row, name: str):
    """A row button by its visible label (its accessible name is "<label> - <model>")."""
    return row.get_by_role("button", name=re.compile(f"^{name} - "))


def _status(row):
    """The row's status word (the screen-reader live region repeats the visible badge)."""
    return row.get_by_role("status")


def test_install_activate_and_uninstall_a_model(library_page) -> None:
    """Install shows progress and completes; the model is then activatable and removable."""
    page, script = library_page
    _open_library(page)
    row = page.get_by_test_id(f"local-model-{MODEL}")
    tiny = page.get_by_test_id("local-model-tiny")

    # Not on the engine: Install is offered, and the activate control downloads first ("Download
    # and use", in place of a "Set active" there is nothing to set yet); nothing to remove. The
    # active model has neither Install nor Remove.
    expect(_status(row)).to_have_text("Not installed")
    expect(_button(row, "Install")).to_be_enabled()
    expect(_button(row, "Download and use")).to_be_enabled()
    expect(_button(row, "Set active")).to_have_count(0)
    expect(_button(row, "Remove")).to_have_count(0)
    expect(_button(tiny, "Install")).to_have_count(0)
    expect(_button(tiny, "Remove")).to_have_count(0)

    _button(row, "Install").click()
    bar = row.get_by_role("progressbar")
    expect(bar).to_be_visible(timeout=10000)
    expect(bar).to_have_attribute("aria-valuenow", "40")
    expect(_status(row)).to_have_text("Downloading 40%")
    expect(_button(row, "Cancel install")).to_be_visible()
    # One install at a time: another model cannot start one meanwhile.
    expect(_button(page.get_by_test_id("local-model-medium"), "Install")).to_be_disabled()

    # The scripted install finishes on the next polls; the engine now serves the model.
    expect(_status(row)).to_have_text("Installed", timeout=20000)
    expect(row.get_by_role("progressbar")).to_have_count(0)
    assert script.calls.count("POST install") == 1
    activate = _button(row, "Set active")
    expect(activate).to_be_enabled()
    assert "POST set" not in script.calls

    # The engine loads models per job, so there is no confirmation and no worker restart: the
    # model is set and the row becomes the active one, which cannot be removed.
    activate.click()
    expect(_status(row)).to_have_text("In use", timeout=10000)
    expect(_button(row, "Remove")).to_have_count(0)
    assert script.active == MODEL
    assert not any("restart" in call for call in script.calls)

    # Back to the model the stack started with, then remove the installed one.
    _button(tiny, "Set active").click()
    expect(_status(tiny)).to_have_text("In use", timeout=10000)
    _button(row, "Remove").click()
    page.get_by_test_id("confirm-dialog-confirm").click()
    expect(_status(row)).to_have_text("Not installed", timeout=10000)
    expect(_button(row, "Install")).to_be_enabled()
    assert script.calls.count("POST uninstall") == 1


def test_cancel_a_running_install(library_page) -> None:
    """Cancel is sent once and the row goes back to Install when the cancelled state arrives."""
    page, script = library_page
    _open_library(page)
    row = page.get_by_test_id(f"local-model-{MODEL}")

    _button(row, "Install").click()
    cancel = _button(row, "Cancel install")
    expect(cancel).to_be_visible(timeout=10000)
    cancel.click()

    expect(_button(row, "Install")).to_be_visible(timeout=15000)
    expect(row.get_by_role("progressbar")).to_have_count(0)
    expect(_status(row)).to_have_text("Not installed")
    assert script.calls.count("POST cancel") == 1
    assert not script.installed
