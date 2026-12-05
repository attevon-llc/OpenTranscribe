"""Digest and compare for high-entropy opaque bearer credentials (SCIM and service tokens).

These credentials are 256 bits of ``secrets`` output, so a fast approved one-way hash is the
right storage (NIST SP 800-63B section 5.1.2.2: look-up secrets with at least 112 bits of
entropy are hashed with an approved one-way function; salting and key stretching exist for
low-entropy passwords, per the OWASP Password Storage Cheat Sheet). SHA-256 is FIPS 180-4
approved, so it holds under ``FIPS_MODE`` too.

One implementation for every opaque bearer credential: SCIM's stored digests are byte-identical
to what this produces, so moving SCIM onto it needed no migration.
"""

from __future__ import annotations

import hashlib
import hmac


def sha256_hex(raw: str) -> str:
    """Return the lowercase hex SHA-256 digest of ``raw``'s UTF-8 bytes."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def constant_time_equals(a: str, b: str) -> bool:
    """Compare two digests without a timing side channel (``hmac.compare_digest``)."""
    return hmac.compare_digest(a, b)
