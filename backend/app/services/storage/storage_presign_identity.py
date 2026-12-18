"""Dedicated, least-privilege MinIO identity for browser-facing presigned GETs (issue #907).

A presigned MinIO URL is valid for ``MEDIA_URL_EXPIRE_SECONDS`` (6 h default). If a file is
quarantined via takedown while that window is still open, the already-minted URL keeps
working — a takedown revokes read *access* going forward, not a signature already handed to a
browser. Four cheaper mitigations were considered and rejected (measured, not re-litigated
here — see ``docs/security/abuse-and-takedown.md``): shortening the TTL breaks in-flight playback,
a bucket-policy Deny is bypassed by root-signed URLs, rotating the signing credential revokes
every URL including bystanders', and renaming the object key is blocked by legal-hold and
isn't cleanly reversible.

The fix: presign browser-facing GETs with a dedicated, non-root MinIO **service account**
whose inline policy Denies ``s3:GetObject`` on any object carrying the quarantine tag
(``app.core.constants.storage.STORAGE_QUARANTINE_TAG_KEY``). A URL minted *before* the object was
tagged 403s the instant the tag is applied — same URL, same signature, no new mint. Removing
the tag restores the identical pre-existing URL to 200. All measured against the repo's
pinned MinIO image; see the module functions below for the specific constraints that were
also measured (case sensitivity, the write/read action split, least privilege).

**MinIO-only.** There is no admin API on native AWS S3 (``STORAGE_BACKEND=s3``): the tag is
still written but nothing here can enforce it — see
:func:`ensure_presign_identity`'s docstring and ``docs/security/abuse-and-takedown.md`` for the
equivalent bucket-policy JSON an S3 operator would attach by hand. At startup
:func:`report_native_s3_revocation_posture` checks whether that policy is attached and logs a
single WARNING (not a per-presign ERROR) if it isn't: until it is, an already-minted URL stays
valid until it expires, so ``MEDIA_URL_EXPIRE_SECONDS`` is the exposure window.

**Fails open, visibly.** If the service account cannot be created or refreshed (admin API
unreachable, a non-MinIO S3-compatible backend, ``STORAGE_PRESIGN_IDENTITY_ENABLED=false``),
presigning falls back to the root client — today's exact pre-#907 behavior, no regression, but
silently inert unless something logs it. :func:`presign_client` logs ERROR once per process when
provisioning *failed* on MinIO; the two expected no-identity cases (feature disabled, native S3)
are reported once at startup instead, since neither is a fault.

**Admin bypass, on purpose (decision, not a bug):** admins presign through this same
restricted identity, so an admin also gets 403 on a quarantined file's media URL — the same
403 a normal user (already 404'd off every list surface) would encounter if they had somehow
kept a URL. We do not carve out a root-signed bypass for admin review, because that would
reopen a signed URL that outlives the review window. Admins review the transcript text
instead, which this change does not touch.

**Reads only.** This revokes future reads of a presigned URL; it cannot un-download bytes a
client already fetched before the tag was applied.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
from typing import TYPE_CHECKING
from typing import Literal
from typing import Protocol

import urllib3

if TYPE_CHECKING:
    from minio import Minio

from minio.error import MinioException

from app.core.config import settings
from app.core.constants.storage import STORAGE_QUARANTINE_TAG_KEY
from app.services.storage import storage_backend

logger = logging.getLogger(__name__)

#: The value the presign identity's policy Deny checks for with StringEquals.
#: ⚠️ MEASURED: StringEquals is CASE-SENSITIVE — "TRUE" does NOT trigger the Deny.
#: Every tagger (``minio_service.write_object_quarantine_tag``) must write exactly
#: this lowercase string; do not "normalize" it to a bool-ish value elsewhere.
QUARANTINE_TAG_VALUE = "true"

_SERVICE_ACCOUNT_NAME = "ot-presign"
_SERVICE_ACCOUNT_DESCRIPTION = "OpenTranscribe presigned-GET identity (issue #907)"

# ``XMinioIAMServiceAccountNotAllowed`` is what MinIO's admin API returns for
# "a service account with this access key already exists" — measured against the
# repo's pinned image. There is no dedicated exception subtype for it in minio-py;
# it surfaces as a MinioAdminException whose body/message contains this string.
_ALREADY_EXISTS_MARKER = "XMinioIAMServiceAccountNotAllowed"

# Module-global memoization: one admin round trip (or one no-op decision) per
# process, not one per presigned URL. Celery workers pick this up the same way
# the API process does — via the first call to presign_client()/ensure_presign_identity()
# in that process — rather than through celery.py's worker-init hook, which forbids
# network calls.
_ensure_attempted = False
_ensure_result = False
_restricted_client: Minio | None = None
_fallback_error_logged = False


def derive_presign_credentials() -> tuple[str, str]:
    """Deterministically derive the presign identity's access/secret key pair.

    No new table and no cross-process coordination: every process (API, each Celery
    worker) derives the SAME pair from ``JWT_SECRET_KEY``, so they always agree on the
    identity to create/use. Rotating ``JWT_SECRET_KEY`` produces a new derived identity
    that :func:`ensure_presign_identity` provisions on next start — the old service
    account is simply abandoned (MinIO does not need it deleted for the new one to work).

    Returns:
        ``(access_key, secret_key)`` — 20 and 40 base32 characters respectively.
    """
    secret = settings.JWT_SECRET_KEY.encode()
    access = (
        base64.b32encode(
            hmac.new(secret, b"opentranscribe/minio/presign/access-key/v1", hashlib.sha256).digest()
        )
        .decode()
        .rstrip("=")[:20]
    )
    secret_key = (
        base64.b32encode(
            hmac.new(secret, b"opentranscribe/minio/presign/secret-key/v1", hashlib.sha256).digest()
        )
        .decode()
        .rstrip("=")[:40]
    )
    return access, secret_key


def build_presign_policy(buckets: list[str], tag_key: str) -> dict:
    """Build the presign identity's IAM policy JSON.

    Three statements, in order:

    1. ``Allow s3:GetBucketLocation`` on the BUCKET-level ARNs. Presigning itself needs
       this — minio-py's internal ``_get_region()`` call raises ``AccessDenied`` before a
       URL is even produced without it (measured; this bit the research probe on the
       first attempt).
    2. ``Allow s3:GetObject`` on the OBJECT-level ARNs (``bucket/*``).
    3. ``Deny s3:GetObject`` on the same object ARNs, conditioned on
       ``StringEquals {s3:ExistingObjectTag/<tag_key>: "true"}`` — the quarantine kill
       switch. A URL minted before the tag was applied 403s the instant the tag lands.

    Deliberately excluded (both measured, both load-bearing for least privilege):

    - No ``s3:PutObject`` in the Deny's Action list — MinIO rejects an
      ``ExistingObjectTag`` condition on a write action and the whole policy-creation
      call 400s.
    - No ``s3:PutObjectTagging`` / ``s3:DeleteObjectTagging`` / ``s3:ListBucket`` anywhere
      — the identity that can be Denied by a tag must not be able to clear that tag
      itself, and does not need to enumerate the bucket to presign a known key.

    Args:
        buckets: Bucket names the identity may presign GETs against.
        tag_key: The object-tag key the Deny condition checks (``STORAGE_QUARANTINE_TAG_KEY``).

    Returns:
        The policy as a plain dict, ready for ``MinioAdmin.add_service_account``/
        ``update_service_account``'s ``policy=`` kwarg.
    """
    bucket_arns = [f"arn:aws:s3:::{b}" for b in buckets]
    object_arns = [f"arn:aws:s3:::{b}/*" for b in buckets]
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": ["s3:GetBucketLocation"],
                "Resource": bucket_arns,
            },
            {
                "Effect": "Allow",
                "Action": ["s3:GetObject"],
                "Resource": object_arns,
            },
            {
                "Effect": "Deny",
                "Action": ["s3:GetObject"],
                "Resource": object_arns,
                "Condition": {
                    "StringEquals": {f"s3:ExistingObjectTag/{tag_key}": QUARANTINE_TAG_VALUE}
                },
            },
        ],
    }


def _presign_buckets() -> list[str]:
    """Buckets the presign identity's policy must cover.

    Both are GET-presigned by browser-facing helpers today (media originals + the
    derived/bulk-export cache), so both are read from settings — a deployment that
    repoints ``CACHE_BUCKET_NAME`` (issue #985) would otherwise get a policy scoped to
    a bucket it no longer uses, and every presigned derived-asset URL would 403.
    """
    return [settings.MEDIA_BUCKET_NAME, settings.CACHE_BUCKET_NAME]


def presign_identity_available() -> bool:
    """Whether the restricted presign identity is usable in this process.

    Triggers :func:`ensure_presign_identity` on first call (per process) and returns
    its cached result thereafter. Never raises.
    """
    return ensure_presign_identity()


def ensure_presign_identity() -> bool:
    """Idempotently create (or refresh the policy of) the restricted presign identity.

    No-op — returns ``False`` immediately, with no admin call attempted — when
    ``STORAGE_PRESIGN_IDENTITY_ENABLED`` is off or the configured backend is native S3
    (:func:`storage_backend.is_native_s3`): there is no MinIO admin API on AWS, so the
    quarantine tag is still written by ``minio_service.write_object_quarantine_tag`` (harmless)
    but nothing here can enforce it. An operator on native S3 attaches the equivalent
    bucket-policy JSON by hand — see ``docs/security/abuse-and-takedown.md``.

    Otherwise builds a ``MinioAdmin`` client from the root credentials
    (``MINIO_ROOT_USER``/``MINIO_ROOT_PASSWORD``) and the configured storage endpoint, and
    tries ``add_service_account``. If the account already exists (MinIO's admin API answers
    ``XMinioIAMServiceAccountNotAllowed``), refreshes its policy with
    ``update_service_account`` instead — this is how a ``STORAGE_QUARANTINE_TAG_KEY`` or
    bucket-list change reaches an already-provisioned identity.

    Never raises: any failure (admin API unreachable, unexpected response, a
    S3-compatible-but-not-MinIO backend with no admin API) is logged and reported as
    ``False`` so the caller falls back to the root client.

    Returns:
        True if the restricted identity is ready to presign with, False otherwise.
    """
    global _ensure_attempted, _ensure_result

    if _ensure_attempted:
        return _ensure_result
    _ensure_attempted = True

    if not settings.STORAGE_PRESIGN_IDENTITY_ENABLED:
        logger.info(
            "Presign identity disabled (STORAGE_PRESIGN_IDENTITY_ENABLED=false); "
            "presigned media URLs will be signed with the root credential."
        )
        _ensure_result = False
        return False

    if storage_backend.is_native_s3():
        logger.info(
            "Presign identity skipped: STORAGE_BACKEND=s3 has no admin API to create a "
            "restricted signing identity, so presigned URLs are signed with the configured "
            "S3 credentials. Quarantine tags are still written to objects; revoking "
            "presigned URLs relies on the bucket policy in docs/security/abuse-and-takedown.md."
        )
        _ensure_result = False
        return False

    from minio.credentials import StaticProvider
    from minio.minioadmin import MinioAdmin
    from minio.minioadmin import MinioAdminException

    try:
        endpoint, secure = storage_backend.storage_endpoint()
        admin = MinioAdmin(
            endpoint=endpoint,
            credentials=StaticProvider(settings.MINIO_ROOT_USER, settings.MINIO_ROOT_PASSWORD),
            secure=secure,
        )
        access_key, secret_key = derive_presign_credentials()
        policy = build_presign_policy(_presign_buckets(), STORAGE_QUARANTINE_TAG_KEY)

        try:
            admin.add_service_account(
                access_key=access_key,
                secret_key=secret_key,
                name=_SERVICE_ACCOUNT_NAME,
                description=_SERVICE_ACCOUNT_DESCRIPTION,
                policy=policy,
            )
            logger.info(f"Created MinIO presign service account '{_SERVICE_ACCOUNT_NAME}'")
        except MinioAdminException as e:
            if _ALREADY_EXISTS_MARKER in str(e):
                admin.update_service_account(access_key=access_key, policy=policy)
                logger.info(
                    f"Refreshed policy for existing MinIO presign service account "
                    f"'{_SERVICE_ACCOUNT_NAME}'"
                )
            else:
                raise

        _ensure_result = True
        return True
    except (
        MinioAdminException,
        urllib3.exceptions.HTTPError,
        OSError,
        ValueError,
    ) as e:  # must never break presigning
        # The credentials are derived, so every process agrees on the identity. If another
        # process provisioned it, this one can sign with it even though its own admin call
        # failed; otherwise this process would sign with root while another process reported
        # the takedown as enforced by the identity.
        if _derived_identity_works():
            logger.warning(
                f"Could not refresh the presign identity's policy ({e}); the existing identity "
                f"answers, so presigned media URLs are still signed with it."
            )
            _ensure_result = True
            return True
        logger.error(
            f"Could not provision the restricted presign identity — falling back to the "
            f"root client for presigned media URLs (quarantine will not revoke "
            f"already-minted URLs while this persists): {e}",
            exc_info=True,
        )
        _ensure_result = False
        return False


def _derived_identity_works() -> bool:
    """Whether the derived presign credentials are accepted by storage right now.

    Presigning the media bucket makes minio-py resolve the bucket's region with those
    credentials (``GetBucketLocation``, which the identity's policy allows), so an identity
    that does not exist fails here. Never raises.
    """
    try:
        from minio import Minio

        endpoint, secure = storage_backend.storage_endpoint()
        access_key, secret_key = derive_presign_credentials()
        client = Minio(endpoint, access_key=access_key, secret_key=secret_key, secure=secure)
        client.presigned_get_object(settings.MEDIA_BUCKET_NAME, "_opentranscribe/probes/identity")
        return True
    except (
        MinioException,
        urllib3.exceptions.HTTPError,
        OSError,
        ValueError,
    ):  # "does not answer" is the answer
        logger.debug("derived presign identity probe failed", exc_info=True)
        return False


def presign_client() -> Minio:
    """The client browser-facing GET-presign helpers should sign with.

    Lazily ensures the restricted identity exists (memoized per process — see
    :func:`ensure_presign_identity`). On success, returns a memoized restricted
    ``Minio`` client built from the derived credentials. On failure, logs ERROR
    **once** per process (not once per call) and returns the existing root
    ``minio_service.minio_client`` — presigning must never be blocked by this feature.

    Returns:
        A ``minio.Minio`` client: the restricted presign identity's, or the root
        client as a fallback.
    """
    global _restricted_client, _fallback_error_logged

    if not ensure_presign_identity():
        # Only a provisioning FAILURE is an error. Disabled-by-config and native S3 are
        # expected states, already reported once at startup — logging them here fired in
        # every API/worker process that presigned anything (issue #1005).
        provisioning_failed = (
            settings.STORAGE_PRESIGN_IDENTITY_ENABLED and not storage_backend.is_native_s3()
        )
        if provisioning_failed and not _fallback_error_logged:
            logger.error(
                "Presigning media URLs with the ROOT MinIO credential (presign identity "
                "unavailable) — quarantine will NOT revoke already-minted URLs until this "
                "is resolved. See the preceding log line for why provisioning failed."
            )
            _fallback_error_logged = True
        from app.services.storage.client import minio_client

        return minio_client

    if _restricted_client is None:
        from minio import Minio

        endpoint, secure = storage_backend.storage_endpoint()
        access_key, secret_key = derive_presign_credentials()
        _restricted_client = Minio(
            endpoint, access_key=access_key, secret_key=secret_key, secure=secure
        )

    return _restricted_client


#: Object keys shaped like every kind of media the app presigns from the media bucket (an
#: original, a thumbnail, a playback rendition). A Deny counts as covering the app's URLs only
#: when its Resource matches ALL of them; a resource wildcard narrower than that (one prefix,
#: one extension) is not proof.
_SAMPLE_MEDIA_KEYS = (
    "user_1/file_1/original.mp4",
    "user_1/file_1/thumbnail.jpg",
    "user_1/file_1/original.aiff.playback.m4a",
    # Older uploads and imports use other shapes (the orphan sweep lists ``media/...``), so a
    # Deny scoped to the ``user_`` prefix does not cover every presignable object.
    "media/00000000-0000-0000-0000-000000000000/original.mp4",
)

PolicyVerdict = Literal["enforced", "missing", "unknown"]


def classify_quarantine_policy(policy_json: str | None, bucket: str) -> PolicyVerdict:
    """Whether a bucket policy carries the quarantine Deny, decided conservatively.

    ``enforced`` only for a statement this code can PROVE stops every principal from reading
    a tagged media object: ``Effect: Deny``; ``Principal`` ``*`` (or ``{"AWS": "*"}`` /
    ``{"AWS": ["*"]}``); an ``Action`` covering ``s3:GetObject`` (``s3:GetObject``,
    ``s3:Get*``, ``s3:*``, ``*``); a ``Resource`` covering every sample media key; and a
    ``Condition`` that is EXACTLY ``StringEquals {s3:ExistingObjectTag/<key>: "true"}``.

    ``unknown`` for anything that could narrow it in ways this code does not evaluate: a
    second condition operator or key (an ``aws:PrincipalArn`` / ``aws:SourceVpce`` /
    ``aws:userid`` exemption is exactly such a narrowing), any ``Not*`` element
    (``NotPrincipal``, ``NotAction``, ``NotResource``), a resource covering only some media
    keys, or a document that does not parse. ``missing`` only when no statement Denies reads
    on the quarantine tag at all.
    """
    import json

    if not policy_json:
        return "missing"
    try:
        policy = json.loads(policy_json)
    except (TypeError, ValueError):
        return "unknown"
    statements = policy.get("Statement", []) if isinstance(policy, dict) else None
    if isinstance(statements, dict):
        statements = [statements]
    if not isinstance(statements, list):
        return "unknown"
    verdict: PolicyVerdict = "missing"
    for stmt in statements:
        found = _statement_verdict(stmt, bucket)
        if found == "enforced":
            return "enforced"
        if found == "unknown":
            verdict = "unknown"
    return verdict


def _as_list(value: object) -> list[object]:
    return value if isinstance(value, list) else [value]


def _statement_verdict(stmt: object, bucket: str) -> PolicyVerdict | None:
    """One statement: ``enforced``, ``unknown`` (about the tag, unprovable) or None (not about it)."""
    import fnmatch
    import json

    if not isinstance(stmt, dict) or stmt.get("Effect") != "Deny":
        return None
    tag_key = f"s3:existingobjecttag/{STORAGE_QUARANTINE_TAG_KEY}".lower()
    if tag_key not in json.dumps(stmt.get("Condition", {})).lower():
        return None
    # About the quarantine tag from here on: unprovable means "unknown", never "missing".
    if any(k in stmt for k in ("NotPrincipal", "NotAction", "NotResource")):
        return "unknown"
    principal = stmt.get("Principal")
    everyone = principal == "*" or (
        isinstance(principal, dict)
        and set(principal) == {"AWS"}
        and _as_list(principal["AWS"]) == ["*"]
    )
    actions = [str(a).lower() for a in _as_list(stmt.get("Action", []))]
    covers_get = any(fnmatch.fnmatchcase("s3:getobject", a) for a in actions)
    resources = [str(r) for r in _as_list(stmt.get("Resource", []))]
    covers_media = all(
        any(fnmatch.fnmatchcase(f"arn:aws:s3:::{bucket}/{key}", r) for r in resources)
        for key in _SAMPLE_MEDIA_KEYS
    )
    condition = stmt.get("Condition")
    equals = condition.get("StringEquals") if isinstance(condition, dict) else None
    exact = (
        isinstance(condition, dict)
        and set(condition) == {"StringEquals"}
        and isinstance(equals, dict)
        and len(equals) == 1
    )
    if not (everyone and covers_get and covers_media and exact and isinstance(equals, dict)):
        return "unknown"
    ((key, value),) = equals.items()
    # Condition key names are case-insensitive on S3; values are not.
    if key.lower() == tag_key and _as_list(value) == [QUARANTINE_TAG_VALUE]:
        return "enforced"
    return "unknown"


class BucketPolicyReader(Protocol):
    """The one storage-client call the revocation-posture check makes (``Minio`` satisfies it)."""

    def get_bucket_policy(self, bucket_name: str) -> str:
        """The bucket's policy document as a JSON string."""


#: The storage action the app identity needs to read the media bucket's policy.
BUCKET_POLICY_READ_ACTION = "s3:GetBucketPolicy"


def read_native_s3_revocation_policy(
    client: BucketPolicyReader,
) -> tuple[Literal["enforced", "missing", "unknown", "unreadable"], str | None]:
    """Read the media bucket's policy and say whether it carries the quarantine Deny.

    The single reader behind both the startup posture log and the per-takedown
    ``enforcement`` field (``media_revocation``), so the two can never disagree about what
    counts as "revocation is enforced". Never raises.

    Args:
        client: The storage client (``minio_service.minio_client``).

    Returns:
        ``(state, error_code)``: ``enforced`` / ``missing`` / ``unknown`` (a quarantine Deny
        this code cannot prove covers the app's URLs) with no code, or ``unreadable``
        with the storage error code (``AccessDenied`` when the identity lacks
        :data:`BUCKET_POLICY_READ_ACTION`).
    """
    bucket = settings.MEDIA_BUCKET_NAME
    try:
        policy_json: str | None = client.get_bucket_policy(bucket)
    except (
        MinioException,
        urllib3.exceptions.HTTPError,
        OSError,
    ) as e:  # no policy, or no permission to read it
        code = getattr(e, "code", None) or type(e).__name__
        if code != "NoSuchBucketPolicy":
            logger.debug("bucket policy read failed: %s", code, exc_info=True)
            return "unreadable", str(code)
        policy_json = None
    return classify_quarantine_policy(policy_json, bucket), None


def report_native_s3_revocation_posture(client: BucketPolicyReader) -> bool:
    """Log, once at startup, whether quarantine can revoke presigned URLs on native S3.

    The MinIO presign identity doesn't exist on S3, so revocation depends on the operator
    having attached the bucket policy from ``docs/security/abuse-and-takedown.md``. This reads the
    media bucket's policy and logs INFO if the quarantine Deny is present, otherwise a
    single WARNING naming the exposure window (``MEDIA_URL_EXPIRE_SECONDS``) — replacing a
    MinIO-worded ERROR that used to fire from every process on its first presign (#1005).
    A policy the identity may not read is reported with the missing action by name
    (:data:`BUCKET_POLICY_READ_ACTION`). Never raises.

    Whether the identity can WRITE the quarantine tag at all is a separate check,
    ``media_revocation.report_native_s3_tagging_posture``.

    Args:
        client: The storage client (``minio_service.minio_client``).

    Returns:
        True if the media bucket's policy enforces quarantine revocation.
    """
    bucket = settings.MEDIA_BUCKET_NAME
    exposure = (
        f"an already-minted presigned URL for a quarantined file stays valid until it "
        f"expires (MEDIA_URL_EXPIRE_SECONDS={settings.MEDIA_URL_EXPIRE_SECONDS}s, capped by "
        f"PRESIGNED_URL_MAX_SECONDS={settings.PRESIGNED_URL_MAX_SECONDS}s). Attach the "
        f"quarantine Deny bucket policy from docs/security/abuse-and-takedown.md to revoke such URLs "
        f"immediately, or lower MEDIA_URL_EXPIRE_SECONDS to shorten the window."
    )
    state, code = read_native_s3_revocation_policy(client)
    if state == "unreadable":
        missing = (
            f" — the app identity is missing {BUCKET_POLICY_READ_ACTION} on arn:aws:s3:::{bucket}"
            if code == "AccessDenied"
            else ""
        )
        logger.warning(
            f"STORAGE_BACKEND=s3: could not read the bucket policy of '{bucket}' ({code}{missing}) "
            f"to confirm presigned-URL revocation on quarantine; assuming it is not "
            f"enforced — {exposure}"
        )
        return False

    if state == "unknown":
        logger.warning(
            f"STORAGE_BACKEND=s3: the bucket policy on '{bucket}' has a quarantine Deny this "
            f"backend cannot confirm covers its presigned URLs (an extra condition, a Not* "
            f"element, a principal or resource narrower than all media); treating revocation as "
            f"unverified — {exposure}"
        )
        return False

    if state == "enforced":
        logger.info(
            f"STORAGE_BACKEND=s3: bucket policy on '{bucket}' denies reads of quarantined "
            f"objects — quarantine revokes already-minted presigned media URLs."
        )
        return True

    logger.warning(
        f"STORAGE_BACKEND=s3: the bucket policy on '{bucket}' has no quarantine Deny, so "
        f"quarantine cannot revoke presigned media URLs — {exposure}"
    )
    return False
