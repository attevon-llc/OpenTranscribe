"""The user account model."""

import uuid as uuid_pkg
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean
from sqlalchemy import CheckConstraint
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import String
from sqlalchemy import Text
from sqlalchemy import UniqueConstraint
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.core.auth_types import auth_type_check_sql
from app.core.auth_types import service_account_shape_check_sql
from app.db.base import Base
from app.utils.uuid7 import uuid7

if TYPE_CHECKING:
    from app.models.collection import Collection
    from app.models.comment import Comment
    from app.models.custom_vocabulary import CustomVocabulary
    from app.models.group import UserGroup
    from app.models.group import UserGroupMember
    from app.models.media import MediaFile
    from app.models.organization import OrganizationMembership
    from app.models.password_history import PasswordHistory
    from app.models.prompt import SummaryPrompt
    from app.models.prompt import UserSetting
    from app.models.refresh_token import RefreshToken
    from app.models.sharing import CollectionShare
    from app.models.speaker import Speaker
    from app.models.speaker import SpeakerCollection
    from app.models.speaker import SpeakerProfile
    from app.models.topic import TopicSuggestion
    from app.models.user_asr_settings import UserASRSettings
    from app.models.user_diarization_settings import UserDiarizationSettings
    from app.models.user_llm_settings import UserLLMSettings
    from app.models.user_media_source import UserMediaSource
    from app.models.user_mfa import UserMFA


class User(Base):
    """A user account."""

    __tablename__ = "user"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    uuid: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), unique=True, nullable=False, default=uuid7, index=True
    )
    email: Mapped[str] = mapped_column(String, unique=True, index=True, nullable=False)
    hashed_password: Mapped[str] = mapped_column(String, nullable=False)
    full_name: Mapped[str | None] = mapped_column(String, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Derived mirror of (role == "super_admin"). Kept in sync at every write and
    # enforced by a DB CHECK constraint (migration v369). Never set independently
    # of role — see app.auth.roles.role_implies_superuser. role is the source of
    # truth for authorization.
    is_superuser: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    role: Mapped[str] = mapped_column(
        String, default="user", nullable=False
    )  # "user", "admin", or "super_admin" (authorization source of truth)
    # Escape hatch for `auth.account_linking.assert_provider_id_link_permitted`'s
    # otherwise-unconditional refusal to JIT-link/refresh an external identity onto
    # a `role == super_admin` row (issue #993). False for every existing row and
    # every row this codebase itself ever creates — nothing in core ever sets it.
    # It exists for a deployment with its own out-of-band, audited, non-self-serve
    # admin-grant mechanism (outside this repo's scope) that deliberately granted
    # super_admin to an externally-authenticated user and needs that grant to
    # actually be usable on login. Narrow on purpose: it only lifts the super_admin
    # refusal in that one function: it does not weaken email corroboration
    # (`emails_agree`, still unconditional) and it is not read anywhere else —
    # `assert_email_link_permitted`'s super_admin refusal is untouched.
    platform_super_admin_link_authorized: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    auth_type: Mapped[str] = mapped_column(
        String, default="local", nullable=False
    )  # "local", "ldap", "oidc", "pki" — see core/auth_types.VALID_AUTH_TYPES
    allow_local_fallback: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )  # When True: user can authenticate via password even if auth_type != 'local'
    ldap_uid: Mapped[str | None] = mapped_column(
        String, nullable=True, unique=True, index=True
    )  # sAMAccountName from AD
    # The OIDC ``sub`` claim. Named for what it is: ``sub`` is unique **per issuer**,
    # not globally, so the column is a subject identifier and not an account id. The
    # UNIQUE index is safe only while exactly one provider is configured — supporting
    # several simultaneously means keying on ``(issuer, subject)``.
    oidc_subject: Mapped[str | None] = mapped_column(
        String(255), unique=True, nullable=True, index=True
    )
    # Uniqueness lives in __table_args__ as the PARTIAL index the database
    # actually has (uq_user_external_id ... WHERE external_id IS NOT NULL).
    # A column-level unique=/index= here would describe a total index named
    # ix_user_external_id that exists in no database.
    external_id: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )  # External IdP subject id
    external_org_id: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )  # Last-seen external org — convenience only, never authorization authority
    oidc_refresh_token: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )  # Encrypted provider refresh token, for federated logout
    pki_subject_dn: Mapped[str | None] = mapped_column(
        String(512), unique=True, nullable=True, index=True
    )  # X.509 certificate DN
    # The SAML assertion's NameID. Mirrors oidc_subject's caveat: unique per IdP
    # entity, not globally — sound only while exactly one SAML IdP is configured.
    saml_subject: Mapped[str | None] = mapped_column(
        String(255), unique=True, nullable=True, index=True
    )

    # PKI certificate metadata fields
    pki_serial_number: Mapped[str | None] = mapped_column(
        String(128), nullable=True
    )  # Certificate serial number
    pki_issuer_dn: Mapped[str | None] = mapped_column(
        String(512), nullable=True
    )  # Certificate issuer DN
    pki_organization: Mapped[str | None] = mapped_column(
        String(256), nullable=True
    )  # Organization from cert
    pki_organizational_unit: Mapped[str | None] = mapped_column(
        String(256), nullable=True
    )  # Organizational unit from cert
    pki_common_name: Mapped[str | None] = mapped_column(
        String(256), nullable=True
    )  # Common name from cert
    pki_not_before: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )  # Cert valid from
    pki_not_after: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )  # Cert valid until
    pki_fingerprint_sha256: Mapped[str | None] = mapped_column(
        String(64), nullable=True, index=True
    )  # SHA256 fingerprint for cert tracking

    # FedRAMP compliance fields
    password_hash_version: Mapped[str | None] = mapped_column(
        String(20), default="bcrypt", nullable=True
    )  # bcrypt, pbkdf2
    password_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )  # For password expiration
    # Set only by the holder's own successful change; NULL = never chosen one, so the
    # minimum-age check lets the first change through. Admin/emailed resets never set it.
    password_last_self_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    must_change_password: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )  # Force password change
    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )  # For account inactivity
    account_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )  # Account expiration date
    banner_acknowledged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )  # Login banner ack

    # Administrator admission of a newly provisioned account (v381). Distinct from
    # is_active on purpose: deactivation revokes an account that was once usable,
    # approval gates one that never has been. 'approved' is the column default, so
    # every pre-existing row and every path that does not opt in is unaffected.
    # See app/auth/approval.py.
    approval_status: Mapped[str] = mapped_column(
        String(20), default="approved", server_default="approved", nullable=False, index=True
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The administrator who decided. Self-referential FK with no relationship: the
    # column is only ever read for display, and a relationship on "user" would be
    # the third pair of FKs needing an explicit foreign_keys= on both sides.
    approved_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )

    # Proof that THIS deployment sent mail to `email` and someone holding it came
    # back. Gates local login when the `require_email_verification` auth-config
    # key is on (app/services/auth/email_verification.py) — that key had no reader at all
    # before v377. Not to be confused with ExternalIdentity.email_verified, which
    # records an IdP's assertion about an address (app/auth/external_sync.py).
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    email_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(DateTime, default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=func.now(), onupdate=func.now(), nullable=False
    )

    # Every rule below is already enforced by Postgres and was, until now,
    # declared nowhere in Python — this class carried no ``__table_args__`` at
    # all despite holding five CHECKs and six UNIQUEs. Writing them down adds and
    # drops no DDL; it makes the ORM describe the schema that already exists, so
    # a violation reads as a rule someone can find in this file instead of a 500
    # naming a constraint that appears nowhere in the tree.
    __table_args__ = (
        # v369/v377. ``role`` is the sole authorization truth (app/auth/roles.py).
        CheckConstraint(
            "role IN ('user', 'admin', 'super_admin')",
            name="ck_user_role_valid",
        ),
        # v369. ``is_superuser`` is a derived mirror of ``role == 'super_admin'``;
        # this CHECK is the only thing that stops a write setting one without the
        # other.
        CheckConstraint(
            "is_superuser = (role = 'super_admin')",
            name="ck_user_superuser_matches_role",
        ),
        # v377/v380/v383. The body is rendered from
        # ``app.core.auth_types.DB_ADMITTED_AUTH_TYPES``, the single source of the set
        # the database admits (issue #866). ⚠️ Do NOT render it from ``VALID_AUTH_TYPES``
        # instead: the CHECK is required to be a **superset** of that list, so a value
        # may be admitted by the database before any code supports it (that ordering is
        # what lets a widening migration ship ahead of its provider), and deriving it
        # from the supported list would encode equality. Widen the constant only in the
        # commit that widens the DDL.
        CheckConstraint(
            auth_type_check_sql(),
            name="ck_user_auth_type_valid",
        ),
        # v381. The approval helpers read the column fail-safe; this is what keeps
        # that sound.
        CheckConstraint(
            "approval_status IN ('pending', 'approved', 'rejected')",
            name="ck_user_approval_status_valid",
        ),
        # v070. ⚠️ DEFERRABLE INITIALLY DEFERRED — this one fails at **COMMIT**,
        # not at ``flush()``, so the statement that caused the violation has long
        # since returned by the time it raises. ``deferrable=``/``initially=`` are
        # not decoration: dropping them would declare a constraint that surfaces
        # at a different time from the one the database enforces.
        # ``tests/unit/auth/test_schema_constraint_rejections.py`` pins it as the
        # schema's only deferred constraint, in both directions.
        UniqueConstraint(
            "pki_serial_number",
            "pki_issuer_dn",
            name="user_pki_cert_unique",
            deferrable=True,
            initially="DEFERRED",
        ),
        # v377. PARTIAL, not total — the predicate is part of the object's
        # identity. See the note on ``external_id`` above.
        Index(
            "uq_user_external_id",
            "external_id",
            unique=True,
            postgresql_where=text("external_id IS NOT NULL"),
        ),
        # v473 (issue #1393). A service account can never hold a role above ``user``, a
        # password or an IdP identity: the body is rendered from the single source.
        CheckConstraint(
            service_account_shape_check_sql(),
            name="ck_user_service_account_shape",
        ),
        # v473. Keyset page of ``GET /admin/service-accounts`` (uuid DESC). Built after the
        # upgrade by the runner (app.db.service_account_indexes), not by v473.
        Index(
            "ix_user_service_account_uuid",
            text("uuid DESC"),
            postgresql_where=text("auth_type = 'service'"),
        ),
        # Built after the upgrade by the runner (app.db.lookup_indexes, app.db.list_indexes):
        # case-insensitive email lookups and uniqueness (a plain ix_user_lower_email stands in
        # while v502 left accounts differing only in case), the first super admin, the admin
        # list by name.
        Index("uq_user_lower_email", text("lower(email)"), unique=True),
        Index("ix_user_super_admin_id", "id", postgresql_where=text("role = 'super_admin'")),
        Index("ix_user_lower_full_name_id", text("lower(full_name)"), "id"),
        # Substring search of the admin account search and the share picker (``ILIKE '%x%'``);
        # built CONCURRENTLY by ``app/db/trigram_indexes.py`` once v500's pg_trgm exists.
        Index(
            "ix_user_email_trgm",
            "email",
            postgresql_using="gin",
            postgresql_ops={"email": "gin_trgm_ops"},
        ),
        Index(
            "ix_user_full_name_trgm",
            "full_name",
            postgresql_using="gin",
            postgresql_ops={"full_name": "gin_trgm_ops"},
        ),
    )

    @property
    def is_admin(self) -> bool:
        """Check if user has admin or super_admin role."""
        return self.role in ("admin", "super_admin")

    @property
    def is_super_admin(self) -> bool:
        """Check if user is a platform super_admin (authorization source of truth)."""
        return self.role == "super_admin"

    # Relationships
    # MediaFile has two FKs to user.id (owner user_id + takedown admin
    # quarantined_by), so the owner relationship must name its join column.
    media_files: Mapped[list["MediaFile"]] = relationship(
        "MediaFile", back_populates="user", foreign_keys="MediaFile.user_id"
    )
    comments: Mapped[list["Comment"]] = relationship("Comment", back_populates="user")
    speakers: Mapped[list["Speaker"]] = relationship(
        "Speaker", back_populates="user", foreign_keys="Speaker.user_id"
    )
    speaker_profiles: Mapped[list["SpeakerProfile"]] = relationship(
        "SpeakerProfile", back_populates="user"
    )
    speaker_collections: Mapped[list["SpeakerCollection"]] = relationship(
        "SpeakerCollection", back_populates="user"
    )
    collections: Mapped[list["Collection"]] = relationship("Collection", back_populates="user")
    # SummaryPrompt has two FKs to user (creator + sharer); disambiguate on the creator FK.
    summary_prompts: Mapped[list["SummaryPrompt"]] = relationship(
        "SummaryPrompt", back_populates="user", foreign_keys="SummaryPrompt.user_id"
    )
    # passive_deletes="all" on every relationship whose FK is NOT NULL + ON DELETE CASCADE:
    # the database removes these rows with the account. Without it the ORM first NULLs the
    # FK of every child (loaded or not) and the delete fails; plain True would still NULL
    # any child already loaded in the session (tests/unit/test_orm_relationships_respect_
    # db_cascade.py).
    settings: Mapped[list["UserSetting"]] = relationship(
        "UserSetting", back_populates="user", passive_deletes="all"
    )
    llm_settings: Mapped[list["UserLLMSettings"]] = relationship(
        "UserLLMSettings", back_populates="user", passive_deletes="all"
    )
    asr_settings: Mapped[list["UserASRSettings"]] = relationship(
        "UserASRSettings", back_populates="user", cascade="all, delete-orphan"
    )
    diarization_settings: Mapped[list["UserDiarizationSettings"]] = relationship(
        "UserDiarizationSettings", back_populates="user", cascade="all, delete-orphan"
    )
    media_sources: Mapped[list["UserMediaSource"]] = relationship(
        "UserMediaSource", back_populates="user", cascade="all, delete-orphan"
    )
    custom_vocabulary: Mapped[list["CustomVocabulary"]] = relationship(
        "CustomVocabulary", back_populates="user", cascade="all, delete-orphan"
    )
    # Topic extraction relationships
    topic_suggestions: Mapped[list["TopicSuggestion"]] = relationship(
        "TopicSuggestion", back_populates="user", passive_deletes="all"
    )
    # Refresh tokens for session management (FedRAMP AC-12)
    refresh_tokens: Mapped[list["RefreshToken"]] = relationship(
        "RefreshToken", back_populates="user", cascade="all, delete-orphan"
    )
    # MFA configuration (FedRAMP IA-2)
    mfa: Mapped["UserMFA | None"] = relationship(
        "UserMFA", back_populates="user", uselist=False, cascade="all, delete-orphan"
    )
    # Password history for reuse prevention (FedRAMP IA-5)
    password_history: Mapped[list["PasswordHistory"]] = relationship(
        "PasswordHistory",
        back_populates="user",
        cascade="all, delete-orphan",
        order_by="desc(PasswordHistory.created_at)",
    )
    # Organization (tenant) memberships — cloud-edition seam, empty for self-host
    org_memberships: Mapped[list["OrganizationMembership"]] = relationship(
        "OrganizationMembership", back_populates="user", cascade="all, delete-orphan"
    )
    # Groups and sharing relationships
    owned_groups: Mapped[list["UserGroup"]] = relationship(
        "UserGroup", back_populates="owner", cascade="all, delete-orphan"
    )
    group_memberships: Mapped[list["UserGroupMember"]] = relationship(
        "UserGroupMember", back_populates="user", cascade="all, delete-orphan"
    )
    shared_by_me: Mapped[list["CollectionShare"]] = relationship(
        "CollectionShare",
        foreign_keys="CollectionShare.shared_by_id",
        back_populates="shared_by",
        passive_deletes=True,
    )
    shared_with_me: Mapped[list["CollectionShare"]] = relationship(
        "CollectionShare",
        foreign_keys="CollectionShare.target_user_id",
        back_populates="target_user",
        passive_deletes=True,
    )
