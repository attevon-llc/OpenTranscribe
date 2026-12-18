"""``verify`` over HTTP: log in as bots, read their library, probe the cross-tenant canary (7.5 items 3-5)."""

from __future__ import annotations

from typing import Any

import requests

from app.scripts.scale_dataset.verify_checks import Check
from app.scripts.scale_dataset.verify_checks import shape_diff
from app.scripts.scale_dataset.verify_checks import shape_of

TIMEOUT = 30
GET_SHAPES = ("/api/files/{file_uuid}", "/api/files/{file_uuid}/segments")
REFUSED = (403, 404)


def login(base_url: str, email: str, password: str) -> requests.Session:
    """A signed-in session (the app sets a session cookie); raises on a refused login."""
    session = requests.Session()
    resp = session.post(
        f"{base_url}/api/auth/login",
        data={"username": email, "password": password},
        timeout=TIMEOUT,
    )
    resp.raise_for_status()
    return session


def search_hits(session: requests.Session, base_url: str, phrase: str) -> int:
    """Number of results a keyword search for ``phrase`` returns to this session's user."""
    resp = session.get(f"{base_url}/api/search", params={"q": phrase}, timeout=TIMEOUT)
    resp.raise_for_status()
    return len(resp.json().get("results", []))


def index_health(base_url: str, email: str, password: str) -> Check:
    """Item 3: ``GET /api/search/index-health`` reports every index green."""
    session = login(base_url, email, password)
    resp = session.get(f"{base_url}/api/search/index-health", timeout=TIMEOUT)
    resp.raise_for_status()
    bad = {
        k: v.get("error") or v.get("status")
        for k, v in resp.json().items()
        if v["status"] != "green"
    }
    return Check(
        "index-health", "fail" if bad else "pass", f"not green: {bad}" if bad else "all green"
    )


def spot_check(base_url: str, password: str, roster: list[dict[str, Any]]) -> Check:
    """Item 4: each sampled bot sees its own file and canary, and none of a foreign one."""
    problems: list[str] = []
    for bot in roster:
        if not bot["owned_files"] or not bot["foreign_canaries"]:
            problems.append(f"{bot['email']}: roster has no owned file or foreign canary")
            continue
        s = login(base_url, bot["email"], password)
        own = s.get(f"{base_url}/api/files/{bot['owned_files'][0]}", timeout=TIMEOUT)
        if own.status_code != 200:
            problems.append(f"{bot['email']}: own file answered {own.status_code}")
        if bot["own_canaries"] and search_hits(s, base_url, bot["own_canaries"][0]) < 1:
            problems.append(f"{bot['email']}: own canary not found by search")
        problems.extend(
            f"{bot['email']}: foreign canary {phrase} was found (cross-tenant)"
            for phrase in bot["foreign_canaries"]
            if search_hits(s, base_url, phrase) != 0
        )
    return Check(
        "api-spot-check",
        "fail" if problems else "pass",
        "; ".join(problems[:5]) or f"{len(roster)} bots",
    )


def foreign_file_refused(base_url: str, password: str, roster: list[dict[str, Any]]) -> Check:
    """Item 4 (canary half): a bot asking for a file it was not given is refused (403 or 404)."""
    if len(roster) < 2 or not roster[0].get("foreign_files"):
        return Check(
            "cross-tenant-file", "not-measured", "needs a file the first bot may not reach"
        )
    s = login(base_url, roster[0]["email"], password)
    code = s.get(
        f"{base_url}/api/files/{roster[0]['foreign_files'][0]}", timeout=TIMEOUT
    ).status_code
    ok = code in REFUSED
    return Check("cross-tenant-file", "pass" if ok else "fail", f"foreign file answered {code}")


def capture_shapes(session: requests.Session, base_url: str, file_uuid: str) -> dict[str, Any]:
    """Skeletons of the main GETs for one file (stored in a bundle at export time)."""
    out: dict[str, Any] = {}
    for template in GET_SHAPES:
        resp = session.get(base_url + template.format(file_uuid=file_uuid), timeout=TIMEOUT)
        resp.raise_for_status()
        out[template] = shape_of(resp.json())
    return out


def shape_check(
    base_url: str, password: str, bot: dict[str, Any], recorded: dict[str, Any] | None
) -> Check:
    """Item 5: the main GETs of a built file have the shape recorded from the seed."""
    if recorded is None:
        return Check(
            "json-shape", "not-measured", "bundle has no shapes.json (export with --api-url)"
        )
    session = login(base_url, bot["email"], password)
    live = capture_shapes(session, base_url, bot["owned_files"][0])
    diffs = [d for t in GET_SHAPES for d in shape_diff(recorded.get(t, {}), live[t], t)]
    return Check("json-shape", "fail" if diffs else "pass", "; ".join(diffs[:5]) or "shapes match")
