"""The single-use token rows behind email verification and password reset. None commit."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Session

from app.models.invitation import EmailVerificationToken
from app.models.password_reset import PasswordResetToken


def count_verification_tokens_since(db: Session, user_id: int, since: datetime) -> int:
    """How many verification tokens the account was issued after ``since``."""
    return (
        db.query(EmailVerificationToken)
        .filter(
            EmailVerificationToken.user_id == user_id,
            EmailVerificationToken.created_at > since,
        )
        .count()
    )


def find_verification_token(db: Session, token_hash: str) -> EmailVerificationToken | None:
    """The verification token with this SHA-256, or ``None``."""
    return (
        db.query(EmailVerificationToken)
        .filter(EmailVerificationToken.token_hash == token_hash)
        .first()
    )


def count_reset_tokens_since(db: Session, user_id: int, since: datetime) -> int:
    """How many reset tokens the account was issued after ``since``."""
    return (
        db.query(PasswordResetToken)
        .filter(PasswordResetToken.user_id == user_id, PasswordResetToken.created_at > since)
        .count()
    )


def find_live_reset_token(db: Session, token_hash: str, now: datetime) -> PasswordResetToken | None:
    """The reset token with this SHA-256 that is unused and expires after ``now``, or ``None``."""
    return (
        db.query(PasswordResetToken)
        .filter(
            PasswordResetToken.token_hash == token_hash,
            PasswordResetToken.used_at.is_(None),
            PasswordResetToken.expires_at > now,
        )
        .first()
    )


def retire_other_reset_tokens(db: Session, user_id: int, keep_id: int, now: datetime) -> int:
    """Mark every other unused reset token of the account used at ``now``; rows touched."""
    return (
        db.query(PasswordResetToken)
        .filter(
            PasswordResetToken.user_id == user_id,
            PasswordResetToken.id != keep_id,
            PasswordResetToken.used_at.is_(None),
        )
        .update({"used_at": now})
    )
