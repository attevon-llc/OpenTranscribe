"""First-run wizard completion for admin e2e sessions (registered as a pytest plugin by conftest)."""

from __future__ import annotations

import pytest
import requests


def complete_first_run_wizard(backend_url: str, token: str) -> None:
    """Complete the super_admin's first-run wizard, as a real operator's first session ends.

    The wizard mounts in the root layout and, on a fresh stack, opens a modal whose backdrop
    intercepts every click. Its visibility is server-derived, so the only way past it is the
    same endpoint the wizard's own finish/skip calls. Idempotent; fails loudly if refused.
    """
    response = requests.post(
        f"{backend_url}/api/admin/first-run-wizard/complete",
        headers={"Authorization": f"Bearer {token}"},
        timeout=10,
    )
    assert response.status_code in (200, 204), (
        f"first-run wizard completion refused: HTTP {response.status_code}"
    )


@pytest.fixture(scope="session")
def first_run_wizard_completed(backend_url: str, admin_token: str) -> None:
    """Session fixture form of :func:`complete_first_run_wizard` for admin UI flows."""
    complete_first_run_wizard(backend_url, admin_token)


@pytest.fixture(scope="session", autouse=True)
def admin_first_run_wizard_gate(request: pytest.FixtureRequest, backend_url: str) -> None:
    """Get every admin e2e session past the first-run wizard, except the wizard's own test.

    Tests log in as the admin many ways (``authenticated_page``, ``shared_auth_state``,
    hand-rolled ``page.fill("#email", ...)`` flows), and on a fresh stack the wizard modal's
    backdrop intercepts every click after any of them. Completion is server-side state, so one
    autouse session fixture covers every login path with no per-fixture wiring to forget
    (pytest docs, "Autouse fixtures":
    https://docs.pytest.org/en/stable/how-to/fixtures.html#autouse-fixtures-fixtures-you-don-t-have-to-request).

    ``test_first_run_wizard_terms.py`` (marker ``first_run``) needs the wizard NOT completed, so
    a session whose selected items are all ``first_run`` skips completion: that is the dedicated
    ``run-e2e-first-run.sh`` phase. A session mixing both kinds cannot satisfy both on one
    stack, so it is refused instead of letting one side fail confusingly.
    """
    items = request.session.items
    first_run = [i for i in items if i.get_closest_marker("first_run")]
    if first_run and len(first_run) == len(items):
        return
    if first_run:
        pytest.exit(
            "E2E: first_run tests cannot share a session with the others (completing the "
            "wizard for them makes the wizard test unreachable). Run them first, on their own: "
            "scripts/test/e2e/run-e2e-first-run.sh",
            returncode=3,
        )
    complete_first_run_wizard(backend_url, request.getfixturevalue("admin_token"))
