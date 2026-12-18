"""The consent notices: built-in texts, operator overrides and the version check (issue #1132).

A consent record names the text the person agreed to (key, version, sha256). Three notices ship
as templates in ``app/privacy_templates/`` (front matter: ``notice`` (the key), ``version``, ``title``,
``purpose``, ``status``); an operator may override the text of any of them with their own
counsel-reviewed wording (``privacy.notice.<key>``, JSON ``{version, markdown, history}``). Every
shipped text is a template and is marked "Template, not legal advice; counsel to review".

``history`` maps every version an operator has ever served for the notice to the sha256 of its text.
A version number is never reused for other text, even after the override was cleared: a consent
record names (key, version, sha256), and a number that meant two texts would make old evidence
describe words the person never saw. Keeping the history beside the override means the check needs
no scan of the (large) record table.

The sha256 is over the exact UTF-8 bytes of the markdown body that is served and shown (not the
front matter), so a client can recompute it from what it displayed. Notices are English only: legal
wording needs counsel per language, and an operator supplies a translation as an override.

The consent routes call :func:`require_current` and refuse (409 ``consent_notice_outdated``) a
consent recorded against anything but the notice the settings currently name, so a form left open
in a tab cannot record agreement to words that have since changed.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any
from typing import Literal

from app.core import privacy_defaults as d
from app.legal.registry import parse_front_matter
from app.legal.registry import strip_front_matter
from app.services.system.system_settings_service import get_settings_map
from app.services.system.system_settings_service import set_setting

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

TEMPLATES_DIR = Path(__file__).resolve().parents[2] / "privacy_templates"
OVERRIDE_KEY_PREFIX = "privacy.notice."
NOTICE_LOCALE = "en"
VERSION_MAX = 32
MARKDOWN_MAX = 20_000
#: Versions one notice may have served; a bound on the stored JSON, far above any real use.
HISTORY_MAX = 500

NoticeSource = Literal["built_in", "operator"]


class NoticeError(Exception):
    """A notice operation refused. ``code`` is the stable wire code; ``status`` the HTTP status."""

    status = 400
    code = "notice_error"


class UnknownNoticeError(NoticeError):
    """No notice has that key."""

    status = 404
    code = "unknown_notice"


class NoticeOutdatedError(NoticeError):
    """The notice a client names is not the one currently in force."""

    status = 409
    code = "consent_notice_outdated"


class NoticeVersionExistsError(NoticeError):
    """A version number already served with one text cannot be reused for a different text."""

    status = 409
    code = "version_exists"


class NoticeInvalidError(NoticeError):
    """The submitted override is empty or over its bounds."""

    status = 422
    code = "invalid_notice"


@dataclass(frozen=True)
class Notice:
    """One notice as served: the text, who supplied it and its fingerprint."""

    key: str
    version: str
    title: str
    purpose: str
    markdown: str
    source: NoticeSource
    locale: str = NOTICE_LOCALE

    @property
    def sha256(self) -> str:
        """Hex SHA-256 of the exact UTF-8 bytes of ``markdown``."""
        return hashlib.sha256(self.markdown.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class NoticeRef:
    """What a client sends to say which notice the person saw."""

    key: str
    version: str
    sha256: str


def override_setting_key(key: str) -> str:
    """The ``system_settings`` key holding an operator's override of notice ``key``."""
    return f"{OVERRIDE_KEY_PREFIX}{key}"


@cache
def built_in_notice(key: str) -> Notice:
    """The shipped template for ``key``; :class:`UnknownNoticeError` for any other key."""
    if key not in d.PRIVACY_NOTICE_KEYS:
        raise UnknownNoticeError(key)
    text = (TEMPLATES_DIR / f"{key}.md").read_text(encoding="utf-8")
    meta = parse_front_matter(text)
    if meta.get("notice") != key:
        raise RuntimeError(f"privacy template {key}.md declares notice {meta.get('notice')!r}")
    return Notice(
        key=key,
        version=meta["version"],
        title=meta["title"],
        purpose=meta["purpose"],
        markdown=strip_front_matter(text),
        source="built_in",
    )


def _stored(raw: str | None) -> dict[str, Any]:
    """The stored override JSON as a dict (empty when absent or unreadable)."""
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        logger.exception("privacy notice override is not JSON; ignoring it")
        return {}
    return data if isinstance(data, dict) else {}


def _history(stored: dict[str, Any]) -> dict[str, str]:
    history = stored.get("history")
    if not isinstance(history, dict):
        return {}
    return {str(v): str(sha) for v, sha in history.items()}


def _override_of(built_in: Notice, raw: str | None) -> Notice:
    """The operator's override from its stored JSON; the built-in when absent, cleared or unusable."""
    stored = _stored(raw)
    version, markdown = stored.get("version"), stored.get("markdown")
    if not (isinstance(version, str) and isinstance(markdown, str) and version and markdown):
        if stored.get("version") or stored.get("markdown"):
            # An unreadable override must not leave the person facing no text at all.
            logger.error(
                "privacy notice override for %s is unusable; using the built-in", built_in.key
            )
        return built_in
    return Notice(
        key=built_in.key,
        version=version,
        title=built_in.title,
        purpose=built_in.purpose,
        markdown=markdown,
        source="operator",
    )


def effective_notices(db: Session) -> list[Notice]:
    """Every notice in force: the operator's override, else the built-in text (one query)."""
    keys = {k: override_setting_key(k) for k in d.PRIVACY_NOTICE_KEYS}
    stored = get_settings_map(db, list(keys.values()))
    return [_override_of(built_in_notice(k), stored.get(sk)) for k, sk in keys.items()]


def effective_notice(db: Session, key: str) -> Notice:
    """The notice in force for ``key``; :class:`UnknownNoticeError` for an unknown key."""
    built_in = built_in_notice(key)
    stored = get_settings_map(db, [override_setting_key(key)])
    return _override_of(built_in, stored.get(override_setting_key(key)))


def require_current(db: Session, expected_key: str, ref: NoticeRef) -> Notice:
    """The notice in force for ``expected_key``, if ``ref`` names exactly it.

    Args:
        db: Session.
        expected_key: The notice the settings name for this consent (upload or profile).
        ref: What the client says the person saw.

    Raises:
        NoticeOutdatedError: ``ref`` names another key, another version or another text.
    """
    current = effective_notice(db, expected_key)
    if ref.key != current.key or ref.version != current.version or ref.sha256 != current.sha256:
        raise NoticeOutdatedError(expected_key)
    return current


def _write(db: Session, key: str, notice: Notice | None, history: dict[str, str]) -> None:
    payload = {
        "version": notice.version if notice else None,
        "markdown": notice.markdown if notice else None,
        "history": history,
    }
    set_setting(
        db,
        override_setting_key(key),
        json.dumps(payload),
        f"Operator text of the {key} consent notice",
    )


def set_override(db: Session, key: str, version: str, markdown: str) -> Notice:
    """Replace the text of notice ``key`` with the operator's; commits.

    Raises:
        UnknownNoticeError: ``key`` is not a notice.
        NoticeInvalidError: empty, or over :data:`VERSION_MAX` / :data:`MARKDOWN_MAX`.
        NoticeVersionExistsError: ``version`` was already served for this notice with other text
            (the shipped text's own version included).
    """
    built_in = built_in_notice(key)
    version = version.strip()
    if not version or len(version) > VERSION_MAX:
        raise NoticeInvalidError("version")
    if not markdown.strip() or len(markdown) > MARKDOWN_MAX:
        raise NoticeInvalidError("markdown")
    candidate = Notice(key, version, built_in.title, built_in.purpose, markdown, "operator")
    stored = _stored(
        get_settings_map(db, [override_setting_key(key)]).get(override_setting_key(key))
    )
    history = _history(stored)
    served = {built_in.version: built_in.sha256, **history}
    if served.get(version, candidate.sha256) != candidate.sha256:
        raise NoticeVersionExistsError(key)
    if version not in history and len(history) >= HISTORY_MAX:
        raise NoticeInvalidError("history")
    _write(db, key, candidate, {**history, version: candidate.sha256})
    return candidate


def clear_override(db: Session, key: str) -> Notice:
    """Go back to the built-in text of ``key``; commits. Returns the notice now in force.

    The versions the operator served stay in the history, so their numbers are not reused.
    """
    built_in = built_in_notice(key)
    stored = _stored(
        get_settings_map(db, [override_setting_key(key)]).get(override_setting_key(key))
    )
    if stored:
        _write(db, key, None, _history(stored))
    return built_in
