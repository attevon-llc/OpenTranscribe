"""``voiceprint_changes``: tell every engine a voiceprint or a voiceprint scope changed.

Redis pub/sub channel :data:`CHANNEL`, JSON, **no vectors** (plan section 3.6)::

    {"v":1,"op":"upsert|delete|scope_changed","profile_uuid":"...","owner":"<hmac>|null",
     "org":"<hmac>|null","published_unix_us":1796400000000000}

* ``delete``: every engine tombstones the profile in every loaded index at once, with no call
  back to Python. ``owner`` and ``org`` are ``null``: a deleted profile leaves every index.
* ``upsert``: an engine whose loaded index has this ``owner`` or ``org`` calls
  ``GetProfileCentroids(token, [profile_uuid])`` and gets the row, or ``not_visible``.
* ``scope_changed`` (a share, an unshare, a consent or policy change, a membership change):
  ``profile_uuid`` is ``null``; the engine re-validates its loaded indexes with
  ``ValidateIndexVersion`` and reloads the stale ones. ``owner`` and ``org`` name who changed
  but cannot name who is affected (a share reaches its recipients), so an engine re-validates
  every index when it cannot tell. Both ``null`` means everyone.

``owner`` and ``org`` are the HMACs :mod:`profile_scope` puts in ``scope_key``. They are keyed
with the deployment secret so a subscriber learns no user or organisation id.

Pub/sub is at most once; the engine also re-validates every index at each session start and every
60 s, so a lost message delays a change, it never loses it. Every publish is best-effort and
never raises: the write that caused it has already happened.

The row ``version`` of an upsert is not in the event: the row carries it in ``GetProfileCentroids``.
Redis docs: https://redis.io/docs/latest/develop/pubsub/ (at-most-once delivery).
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterable
from functools import lru_cache
from typing import Literal

from redis.exceptions import RedisError
from sqlalchemy import select

from app.core.redis import get_request_redis
from app.db.session_utils import session_scope
from app.engine_client.http_auth import engine_secret
from app.engine_client.request_builder import fairness_key
from app.models.organization import Organization
from app.models.user import User

logger = logging.getLogger(__name__)

CHANNEL = "voiceprint_changes"
#: A profile's document id in the speaker index is ``profile_<uuid>``.
PROFILE_DOC_PREFIX = "profile_"
VERSION = 1
Op = Literal["upsert", "delete", "scope_changed"]
#: The user and organisation id to uuid lookups never change (ids are not reused), so they are
#: kept; the bound keeps a long-lived worker's memory flat.
_ID_CACHE = 4096


@lru_cache(maxsize=_ID_CACHE)
def _user_uuid(user_id: int) -> str | None:
    with session_scope() as db:
        found = db.execute(select(User.uuid).where(User.id == user_id)).scalar_one_or_none()
    return str(found) if found is not None else None


@lru_cache(maxsize=_ID_CACHE)
def _org_uuid(org_id: int) -> str | None:
    with session_scope() as db:
        found = db.execute(
            select(Organization.uuid).where(Organization.id == org_id)
        ).scalar_one_or_none()
    return str(found) if found is not None else None


def hmac_of(uuid_value: str | None) -> str | None:
    """The scope HMAC of a user or organisation uuid, or ``None`` when there is none."""
    secret = engine_secret()
    if uuid_value is None or secret is None:
        return None
    return fairness_key(secret, uuid_value).hex()


def _publish(op: Op, profile_uuid: str | None, owner: str | None, org: str | None) -> bool:
    event = {
        "v": VERSION,
        "op": op,
        "profile_uuid": profile_uuid,
        "owner": owner,
        "org": org,
        "published_unix_us": time.time_ns() // 1000,
    }
    try:
        get_request_redis().publish(CHANNEL, json.dumps(event))
        return True
    except (RedisError, TypeError, ValueError) as e:
        logger.error("Failed to publish %s on %s: %s", op, CHANNEL, e, exc_info=True)
        return False


def publish_profile_upsert(profile_uuid: str, *, user_id: int, organization_id: int | None) -> bool:
    """A profile's voiceprint was written. Call it after the OpenSearch write succeeded."""
    owner = hmac_of(_user_uuid(user_id))
    org = hmac_of(_org_uuid(organization_id)) if organization_id is not None else None
    return _publish("upsert", str(profile_uuid), owner, org)


def publish_profile_deletes(profile_uuids: Iterable[str]) -> bool:
    """Profiles' voiceprints were deleted. Call it after the OpenSearch delete succeeded.

    Returns:
        True when every event was published (also when there was nothing to publish).
    """
    return all([_publish("delete", str(u), None, None) for u in profile_uuids])


def publish_profile_deletes_by_doc_id(doc_ids: Iterable[str]) -> bool:
    """:func:`publish_profile_deletes` for speaker-index document ids.

    Ids of other kinds (speakers, clusters) are ignored.
    """
    return publish_profile_deletes(
        i.removeprefix(PROFILE_DOC_PREFIX) for i in doc_ids if i.startswith(PROFILE_DOC_PREFIX)
    )


def publish_scope_changed(*, user_uuid: str | None = None, org_uuid: str | None = None) -> bool:
    """Who may match against whom changed for this user and/or organisation.

    Both ``None`` means the whole deployment (an instance-wide policy change or purge).
    """
    return _publish("scope_changed", None, hmac_of(user_uuid), hmac_of(org_uuid))
