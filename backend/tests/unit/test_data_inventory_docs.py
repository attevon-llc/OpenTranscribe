"""The compliance data-inventory page stays in step with the code (issue #1132, plan section 9).

``docs-site/docs/compliance/data-inventory.md`` names every erasure store by its registry key and
every retention control by its settings key. These tests fail when a store in
``erasure_receipt.inventory.STORES`` or a retention setting in ``settings_registry`` is missing
from the page, when the page names one that does not exist, and (proved below) when the page is
edited to drop or invent a key.
"""

from __future__ import annotations

import re
from pathlib import Path

from app.services.erasure_receipt.inventory import STORES
from app.services.privacy.settings_linked import LINKED_SETTINGS
from app.services.privacy.settings_registry import PRIVACY_SETTINGS

PAGE = (
    Path(__file__).resolve().parents[3] / "docs-site" / "docs" / "compliance" / "data-inventory.md"
)

STORE_COLUMN = 2
RETENTION_COLUMN = 5
_TOKEN = re.compile(r"`([^`]+)`")
_STORE_PREFIXES = ("pg.", "os.", "s3.", "redis.", "fs.", "mirror.", "backup.")

REAL_STORE_KEYS = {store.key for store in STORES}
REAL_RETENTION_KEYS = {
    setting.key
    for setting in PRIVACY_SETTINGS
    if "retention" in setting.key or "expiry" in setting.key
}
KNOWN_SETTING_KEYS = {s.key for s in PRIVACY_SETTINGS} | {s.key for s in LINKED_SETTINGS}


def _inventory_rows(text: str) -> list[list[str]]:
    """Cells of every data row of the inventory table (the one whose header starts Category)."""
    rows: list[list[str]] = []
    inside = False
    for line in text.splitlines():
        if line.startswith("| Category |"):
            inside = True
            continue
        if not inside:
            continue
        if not line.startswith("|"):
            break
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if set(line.replace("|", "").strip()) <= {"-", " "}:
            continue
        rows.append(cells)
    return rows


def _tokens(cell: str) -> list[str]:
    return _TOKEN.findall(cell)


def _problems(text: str) -> list[str]:
    rows = _inventory_rows(text)
    problems: list[str] = []
    if not rows:
        return ["no inventory table found"]
    stores = {t for row in rows for t in _tokens(row[STORE_COLUMN])}
    retention = {t for row in rows for t in _tokens(row[RETENTION_COLUMN])}
    problems += [f"store missing from page: {k}" for k in sorted(REAL_STORE_KEYS - stores)]
    problems += [f"unknown store on page: {k}" for k in sorted(stores - REAL_STORE_KEYS)]
    problems += [
        f"retention key missing from page: {k}" for k in sorted(REAL_RETENTION_KEYS - retention)
    ]
    problems += [
        f"unknown retention key on page: {k}" for k in sorted(retention - KNOWN_SETTING_KEYS)
    ]
    anywhere = {t for t in _tokens(text) if t.startswith(_STORE_PREFIXES)}
    problems += [f"unknown store named in prose: {k}" for k in sorted(anywhere - REAL_STORE_KEYS)]
    return problems


def _page() -> str:
    return PAGE.read_text(encoding="utf-8")


def test_inventory_page_matches_the_code() -> None:
    assert _problems(_page()) == []


def test_every_row_has_all_eight_columns() -> None:
    assert {len(row) for row in _inventory_rows(_page())} == {8}


def test_a_dropped_store_fires() -> None:
    text = _page().replace("`pg.speaker_profile`, ", "", 1)
    assert "store missing from page: pg.speaker_profile" in _problems(text)


def test_an_invented_store_fires() -> None:
    text = _page().replace("`pg.user`,", "`pg.user`, `pg.no_such_table`,", 1)
    assert "unknown store on page: pg.no_such_table" in _problems(text)


def test_a_dropped_retention_key_fires() -> None:
    text = _page().replace("`privacy.dsr_log_retention_days`", "never", 1)
    assert "retention key missing from page: privacy.dsr_log_retention_days" in _problems(text)


def test_an_invented_retention_key_fires() -> None:
    text = _page().replace("`privacy.export_retention_hours`", "`privacy.no_such_setting`", 1)
    assert "unknown retention key on page: privacy.no_such_setting" in _problems(text)


def test_a_misspelt_store_in_prose_fires() -> None:
    text = _page() + "\nSee `pg.speakr_profile`.\n"
    assert "unknown store named in prose: pg.speakr_profile" in _problems(text)


def test_the_retention_keys_the_page_must_cover_are_not_empty() -> None:
    assert "privacy.voiceprint_retention_months" in REAL_RETENTION_KEYS
    assert "privacy.profile_expiry_action" in REAL_RETENTION_KEYS
