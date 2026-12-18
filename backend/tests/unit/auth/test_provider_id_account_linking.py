"""A stale/reassigned provider identifier may not silently take over an account.

``account_linking.py`` protected the email-match branch (never link a super_admin;
never link an unverified email) but explicitly declared the provider-ID-match branch
(``ldap_uid`` / ``oidc_subject`` / ``saml_subject`` / ``pki_subject_dn`` /
``external_id``) out of scope, on the assumption that a stored identifier was only
ever set by a deliberate admin action. That assumption is false: JIT provisioning
stamps the same identifier on an ordinary first login too, on every one of LDAP,
OIDC, SAML, PKI and the registry-based external seam. A stale or reassigned
identifier (a recycled LDAP uid, a replayed OIDC ``sub`` from a different tenant, a
reissued certificate subject DN) therefore matched with **no guard at all** and
silently authenticated the new holder of that identifier as the account's original
owner — including, in the worst case, a ``super_admin`` account.

``account_linking.assert_provider_id_link_permitted`` closes that gap: never
super_admin, and the login's asserted email (when it asserts one) must still agree
with the account's stored email. These tests pin three things: the exploit (a
divergent email) is refused; the ordinary case (matching email, or a source that
asserts none) is unaffected; and the super_admin protection applies on this branch
too, unconditionally.
"""

from __future__ import annotations

from typing import Any
from typing import cast
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.auth import account_linking
from app.auth import external_sync
from app.auth import ldap_auth
from app.auth import pki_certificate
from app.auth import pki_provisioning
from app.auth.oidc import provisioning as oidc_provisioning
from app.auth.provider_registry import ExternalIdentity
from app.auth.saml import provisioning as saml_provisioning
from app.core.exceptions import AuthenticationError
from app.core.exceptions import ExternalIdentityLinkRefusedError
from app.models.user import User
from app.services.auth import idp_login_sync


def _make_user(
    email: str = "victim@example.com",
    role: str = "user",
    auth_type: str = "ldap",
    platform_super_admin_link_authorized: bool = False,
) -> User:
    return User(
        id=1,
        email=email,
        role=role,
        auth_type=auth_type,
        ldap_uid="existing-uid",
        pki_subject_dn="CN=Existing",
        oidc_subject="existing-sub",
        saml_subject="existing-nameid",
        external_id="existing-ext",
        platform_super_admin_link_authorized=platform_super_admin_link_authorized,
    )


class _FakeQuery:
    def __init__(self, results):
        self._results = results

    def filter(self, *_a, **_k):
        return self

    def first(self):
        return self._results.pop(0) if self._results else None


class _FakeProviderIdSession(Session):
    """The provider-id lookup finds ``user`` directly — no email fallback needed."""

    def __init__(self, user: User) -> None:
        # ``external_sync`` asks the bind's dialect whether it can read the auth_type
        # CHECK (#866); a non-Postgres bind means "unreadable", which admits the provider.
        super().__init__(bind=create_engine("sqlite://"))
        self._user = user

    def query(self, *_entities: Any, **_kwargs: Any) -> Any:
        return _FakeQuery([self._user])

    def refresh(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    def commit(self) -> None:
        pass


@pytest.mark.unit
class TestProviderIdLinkGuardRule:
    """The shared rule, exercised directly."""

    def test_divergent_asserted_email_is_refused(self):
        """The exploit: the identifier matched, but the person behind it changed."""
        with pytest.raises(AuthenticationError) as exc:
            account_linking.assert_provider_id_link_permitted(
                _make_user(email="victim@example.com"),
                provider="ldap",
                source_identifier="recycled-uid",
                asserted_email="attacker@example.com",
                failure_detail="Incorrect username or password",
            )
        assert exc.value.status_code == 401

    def test_matching_asserted_email_is_permitted(self):
        """The ordinary case: same identifier, same person. Must not be blocked."""
        account_linking.assert_provider_id_link_permitted(
            _make_user(email="victim@example.com"),
            provider="ldap",
            source_identifier="existing-uid",
            asserted_email="victim@example.com",
            failure_detail="nope",
        )

    def test_no_asserted_email_is_permitted(self):
        """A source with no verified-address concept must still work as before."""
        account_linking.assert_provider_id_link_permitted(
            _make_user(),
            provider="pki",
            source_identifier="CN=Existing",
            asserted_email=None,
            failure_detail="nope",
        )

    def test_super_admin_is_refused_even_with_a_matching_email(self):
        """Unconditional — a matching email does not lift the super_admin guard."""
        with pytest.raises(AuthenticationError):
            account_linking.assert_provider_id_link_permitted(
                _make_user(email="victim@example.com", role="super_admin"),
                provider="oidc",
                source_identifier="existing-sub",
                asserted_email="victim@example.com",
                failure_detail="Invalid access token",
            )

    def test_super_admin_is_still_refused_by_default_when_the_flag_is_absent(self):
        """Regression (issue #993): with no explicit opt-in, self-serve/JIT login can
        never produce or refresh a super_admin — the pre-fix behavior is unchanged."""
        with pytest.raises(AuthenticationError) as exc:
            account_linking.assert_provider_id_link_permitted(
                _make_user(
                    email="victim@example.com",
                    role="super_admin",
                    platform_super_admin_link_authorized=False,
                ),
                provider="oidc",
                source_identifier="existing-sub",
                asserted_email="victim@example.com",
                failure_detail="Invalid access token",
            )
        assert exc.value.status_code == 401

    def test_flagged_super_admin_row_is_linked_when_the_flag_is_set(self):
        """Issue #993's escape hatch: the out-of-band-authorized row is permitted."""
        account_linking.assert_provider_id_link_permitted(
            _make_user(
                email="victim@example.com",
                role="super_admin",
                platform_super_admin_link_authorized=True,
            ),
            provider="oidc",
            source_identifier="existing-sub",
            asserted_email="victim@example.com",
            failure_detail="Invalid access token",
        )

    def test_flagged_super_admin_row_still_refused_on_a_divergent_email(self):
        """The flag lifts ONLY the super_admin refusal — email corroboration (check 2)
        still runs unconditionally, even on an explicitly-authorized row."""
        with pytest.raises(AuthenticationError) as exc:
            account_linking.assert_provider_id_link_permitted(
                _make_user(
                    email="victim@example.com",
                    role="super_admin",
                    platform_super_admin_link_authorized=True,
                ),
                provider="oidc",
                source_identifier="existing-sub",
                asserted_email="attacker@example.com",
                failure_detail="Invalid access token",
            )
        assert exc.value.status_code == 401

    def test_refusal_is_audited_as_provider_id_match(self):
        with patch.object(account_linking.audit_logger, "log") as log:
            with pytest.raises(AuthenticationError):
                account_linking.assert_provider_id_link_permitted(
                    _make_user(email="victim@example.com"),
                    provider="ldap",
                    source_identifier="recycled-uid",
                    asserted_email="attacker@example.com",
                    failure_detail="Incorrect username or password",
                )

        assert log.called, "a refused provider-id match must leave an audit record"
        assert log.call_args.kwargs["error_code"] == account_linking.LINK_REFUSED_ERROR_CODE
        assert log.call_args.kwargs["details"]["matched_by"] == "provider_id"

    def test_refusal_response_matches_the_ordinary_failure(self):
        with pytest.raises(AuthenticationError) as exc:
            account_linking.assert_provider_id_link_permitted(
                _make_user(email="victim@example.com"),
                provider="ldap",
                source_identifier="recycled-uid",
                asserted_email="attacker@example.com",
                failure_detail="Incorrect username or password",
                failure_headers={"WWW-Authenticate": "Bearer"},
            )
        assert exc.value.detail == "Incorrect username or password"
        assert exc.value.headers == {"WWW-Authenticate": "Bearer"}


def _ldap_data(email: str) -> ldap_auth.LdapUserData:
    return cast(
        "ldap_auth.LdapUserData",
        {
            "username": "existing-uid",
            "email": email,
            "full_name": "A",
            "is_admin": False,
            "groups": [],
        },
    )


@pytest.mark.unit
class TestLdapSyncProviderIdGuard:
    def test_divergent_email_blocks_the_login(self):
        user = _make_user(email="victim@example.com", auth_type="ldap")
        db = _FakeProviderIdSession(user)

        with patch.object(ldap_auth, "_update_ldap_user") as update:
            with pytest.raises(AuthenticationError) as exc:
                idp_login_sync.sync_ldap_user_to_db(db, _ldap_data("attacker@example.com"))

        assert exc.value.status_code == 401
        assert not update.called, "the account must not be updated/authenticated into"

    def test_matching_email_still_authenticates_normally(self):
        """Common case, unchanged: same uid, same email, ordinary login proceeds."""
        user = _make_user(email="victim@example.com", auth_type="ldap")
        db = _FakeProviderIdSession(user)

        with (
            patch.object(ldap_auth, "_update_ldap_user", return_value=user) as update,
            patch("app.services.auth.idp_group_mapping_service.reconcile_user", return_value=None),
        ):
            result = idp_login_sync.sync_ldap_user_to_db(db, _ldap_data("victim@example.com"))

        assert update.called
        assert result is user

    def test_super_admin_account_is_never_taken_over_via_provider_id(self):
        user = _make_user(email="victim@example.com", role="super_admin", auth_type="ldap")
        db = _FakeProviderIdSession(user)

        with patch.object(ldap_auth, "_update_ldap_user") as update:
            with pytest.raises(AuthenticationError) as exc:
                idp_login_sync.sync_ldap_user_to_db(db, _ldap_data("victim@example.com"))

        assert exc.value.status_code == 401
        assert not update.called


def _pki_data(email: str) -> pki_certificate.PKIUserData:
    return cast(
        "pki_certificate.PKIUserData",
        {
            "subject_dn": "CN=Existing",
            "common_name": "Existing",
            "email": email,
            "is_admin": False,
            "serial_number": None,
            "issuer_dn": None,
            "organization": None,
            "organizational_unit": None,
            "not_before": None,
            "not_after": None,
            "fingerprint": None,
        },
    )


@pytest.mark.unit
class TestPkiSyncProviderIdGuard:
    def test_divergent_email_blocks_the_login(self):
        user = _make_user(email="victim@example.com", auth_type="pki")
        db = _FakeProviderIdSession(user)

        with patch.object(pki_provisioning, "_update_pki_user") as update:
            with pytest.raises(AuthenticationError) as exc:
                pki_provisioning.sync_pki_user_to_db(db, _pki_data("attacker@example.com"))

        assert exc.value.status_code == 401
        assert not update.called

    def test_matching_email_still_authenticates_normally(self):
        user = _make_user(email="victim@example.com", auth_type="pki")
        db = _FakeProviderIdSession(user)

        with patch.object(pki_provisioning, "_update_pki_user", return_value=user) as update:
            result = pki_provisioning.sync_pki_user_to_db(db, _pki_data("victim@example.com"))

        assert update.called
        assert result is user

    def test_super_admin_account_is_never_taken_over_via_provider_id(self):
        user = _make_user(email="victim@example.com", role="super_admin", auth_type="pki")
        db = _FakeProviderIdSession(user)

        with patch.object(pki_provisioning, "_update_pki_user") as update:
            with pytest.raises(AuthenticationError) as exc:
                pki_provisioning.sync_pki_user_to_db(db, _pki_data("victim@example.com"))

        assert exc.value.status_code == 401
        assert not update.called


def _oidc_data(email: str) -> dict[str, Any]:
    return {
        "oidc_subject": "existing-sub",
        "email": email,
        "email_verified": True,
        "full_name": "A",
        "username": "a",
        "is_admin": False,
        "roles": [],
        "claim_keys": [],
        "roles_claim_source": "id_token",
    }


@pytest.mark.unit
class TestOidcSyncProviderIdGuard:
    def test_divergent_email_blocks_the_login(self):
        user = _make_user(email="victim@example.com", auth_type="oidc")
        db = _FakeProviderIdSession(user)

        with (
            patch.object(oidc_provisioning, "_update_oidc_user") as update,
            patch(
                "app.auth.oidc.admission.assert_oidc_admission_permitted",
                return_value=None,
            ),
            patch(
                "app.services.auth.idp_group_mapping_service.resolve_grants",
                return_value=type("G", (), {"grants_admin": False})(),
            ),
            patch("app.services.auth.idp_group_mapping_service.reconcile_user", return_value=None),
        ):
            with pytest.raises(AuthenticationError) as exc:
                idp_login_sync.sync_oidc_user_to_db(
                    db, cast("Any", _oidc_data("attacker@example.com"))
                )

        assert exc.value.status_code == 401
        assert not update.called

    def test_matching_email_still_authenticates_normally(self):
        user = _make_user(email="victim@example.com", auth_type="oidc")
        db = _FakeProviderIdSession(user)

        with (
            patch.object(oidc_provisioning, "_update_oidc_user", return_value=user) as update,
            patch(
                "app.auth.oidc.admission.assert_oidc_admission_permitted",
                return_value=None,
            ),
            patch(
                "app.services.auth.idp_group_mapping_service.resolve_grants",
                return_value=type("G", (), {"grants_admin": False})(),
            ),
            patch("app.services.auth.idp_group_mapping_service.reconcile_user", return_value=None),
        ):
            result = idp_login_sync.sync_oidc_user_to_db(
                db, cast("Any", _oidc_data("victim@example.com"))
            )

        assert update.called
        assert result is user

    def test_super_admin_account_is_never_taken_over_via_provider_id(self):
        user = _make_user(email="victim@example.com", role="super_admin", auth_type="oidc")
        db = _FakeProviderIdSession(user)

        with (
            patch.object(oidc_provisioning, "_update_oidc_user") as update,
            patch(
                "app.auth.oidc.admission.assert_oidc_admission_permitted",
                return_value=None,
            ),
        ):
            with pytest.raises(AuthenticationError) as exc:
                idp_login_sync.sync_oidc_user_to_db(
                    db, cast("Any", _oidc_data("victim@example.com"))
                )

        assert exc.value.status_code == 401
        assert not update.called


def _saml_data(email: str) -> dict[str, Any]:
    return {
        "saml_subject": "existing-nameid",
        "email": email,
        "email_verified": False,
        "full_name": "A",
        "groups": [],
        "is_admin": False,
    }


@pytest.mark.unit
class TestSamlSyncProviderIdGuard:
    def test_divergent_email_blocks_the_login(self):
        user = _make_user(email="victim@example.com", auth_type="saml")
        db = _FakeProviderIdSession(user)

        with (
            patch.object(saml_provisioning, "_update_saml_user") as update,
            patch(
                "app.auth.saml.admission.assert_saml_admission_permitted",
                return_value=None,
            ),
        ):
            with pytest.raises(AuthenticationError) as exc:
                saml_provisioning.sync_saml_user_to_db(
                    db, cast("Any", _saml_data("attacker@example.com"))
                )

        assert exc.value.status_code == 401
        assert not update.called

    def test_matching_email_still_authenticates_normally(self):
        user = _make_user(email="victim@example.com", auth_type="saml")
        db = _FakeProviderIdSession(user)

        with (
            patch.object(saml_provisioning, "_update_saml_user", return_value=user) as update,
            patch(
                "app.auth.saml.admission.assert_saml_admission_permitted",
                return_value=None,
            ),
        ):
            result = saml_provisioning.sync_saml_user_to_db(
                db, cast("Any", _saml_data("victim@example.com"))
            )

        assert update.called
        assert result is user

    def test_super_admin_account_is_never_taken_over_via_provider_id(self):
        user = _make_user(email="victim@example.com", role="super_admin", auth_type="saml")
        db = _FakeProviderIdSession(user)

        with (
            patch.object(saml_provisioning, "_update_saml_user") as update,
            patch(
                "app.auth.saml.admission.assert_saml_admission_permitted",
                return_value=None,
            ),
        ):
            with pytest.raises(AuthenticationError) as exc:
                saml_provisioning.sync_saml_user_to_db(
                    db, cast("Any", _saml_data("victim@example.com"))
                )

        assert exc.value.status_code == 401
        assert not update.called


@pytest.mark.unit
class TestExternalSyncProviderIdGuard:
    def _identity(self, email: str) -> ExternalIdentity:
        return ExternalIdentity(
            provider="cloudidp",
            external_id="existing-ext",
            email=email,
            email_verified=True,
        )

    def test_divergent_email_blocks_the_login(self):
        user = _make_user(email="victim@example.com", auth_type="cloudidp")
        db = cast("Any", _FakeProviderIdSession(user))

        with pytest.raises(ExternalIdentityLinkRefusedError):
            external_sync.sync_external_user_to_db(db, self._identity("attacker@example.com"))

        assert user.email == "victim@example.com", "the account row must be left untouched"

    def test_matching_email_still_authenticates_normally(self):
        user = _make_user(email="victim@example.com", auth_type="cloudidp")
        db = cast("Any", _FakeProviderIdSession(user))

        result = external_sync.sync_external_user_to_db(db, self._identity("victim@example.com"))

        assert cast("Any", result) is user

    def test_super_admin_account_is_never_taken_over_via_provider_id(self):
        user = _make_user(email="victim@example.com", role="super_admin", auth_type="cloudidp")
        db = cast("Any", _FakeProviderIdSession(user))

        with pytest.raises(ExternalIdentityLinkRefusedError):
            external_sync.sync_external_user_to_db(db, self._identity("victim@example.com"))


# --------------------------------------------------------------------------- #
# Issue #910(b) — LDAP's email write must be conditional, like every other
# provider. Confirmed LATENT, not live: the upstream `_extract_user_attributes`
# already refuses a blank/malformed `mail` before an `LdapUserData` is ever
# built, and `assert_provider_id_link_permitted` (exercised above) already
# refuses a disagreeing email before either LDAP function runs. These tests
# call `_update_ldap_user`/`_convert_local_user_to_ldap` DIRECTLY with an
# empty email — a path unreachable through the normal sync flow today — to pin
# the write guard itself as defense-in-depth against a future change to that
# upstream validation, not to claim a live exploit.
# --------------------------------------------------------------------------- #


@pytest.mark.unit
class TestLdapEmailWriteGuard:
    def test_ldap_does_not_clobber_a_stored_email_with_an_empty_one(self):
        user = _make_user(email="victim@example.com", auth_type="ldap")
        db = _FakeProviderIdSession(user)

        ldap_auth._update_ldap_user(db, user, "existing-uid", "", _ldap_data(""))

        assert user.email == "victim@example.com"

    def test_ldap_conversion_does_not_clobber_a_stored_email_with_an_empty_one(self):
        user = _make_user(email="victim@example.com", auth_type="local")
        db = _FakeProviderIdSession(user)

        ldap_auth._convert_local_user_to_ldap(db, user, "existing-uid", "", _ldap_data(""))

        assert user.email == "victim@example.com"

    def test_ldap_still_applies_a_genuinely_new_address(self):
        """Control: without it, deleting both write lines entirely would also pass
        the two tests above."""
        user = _make_user(email="victim@example.com", auth_type="ldap")
        db = _FakeProviderIdSession(user)

        new_email = "victim.renamed@example.com"
        ldap_auth._update_ldap_user(db, user, "existing-uid", new_email, _ldap_data(new_email))

        assert user.email == "victim.renamed@example.com"


class _FakeGuardUser:
    """A minimal stand-in accepted by every provider's update/convert function.

    Deliberately not `_make_user` above: OIDC/SAML's convert functions also touch
    `hashed_password` and `is_superuser`/`role`, so this needs a couple more
    writable attributes than the provider-ID guard tests exercise.
    """

    def __init__(self, email: str = "victim@example.com") -> None:
        self.email = email
        self.full_name = "Victim"
        self.role = "user"
        self.is_superuser = False
        self.auth_type = "local"
        self.ldap_uid = None
        self.oidc_subject = None
        self.saml_subject = None
        # Same sentinel spelling as test_audit_correlation.py, deliberately not a
        # short/low-entropy literal — the secrets scanner reads `hashed_password =
        # "<literal>"` as a credential pattern otherwise.
        self.hashed_password = "sentinel-not-a-credential"
        self.cert_dn = None
        self.cert_serial = None
        self.cert_issuer = None
        self.cert_org = None
        self.cert_ou = None
        self.cert_valid_from = None
        self.cert_valid_until = None
        self.cert_fingerprint = None


class _FakeCommitOnlySession:
    def commit(self) -> None:
        pass


def _guard_cases():
    """(label, callable(user, db) -> None) for every provider's update+convert pair.

    Copies the `_PROVIDERS`/parametrize shape from `test_idp_email_change_lockout.py`
    rather than inventing a new harness.
    """
    return [
        (
            "ldap-update",
            lambda user, db: ldap_auth._update_ldap_user(db, user, "uid", "", _ldap_data("")),
        ),
        (
            "ldap-convert",
            lambda user, db: ldap_auth._convert_local_user_to_ldap(
                db, user, "uid", "", _ldap_data("")
            ),
        ),
        (
            "oidc-update",
            lambda user, db: oidc_provisioning._update_oidc_user(
                db, user, cast("Any", _oidc_data(""))
            ),
        ),
        (
            "oidc-convert",
            lambda user, db: oidc_provisioning._convert_local_user_to_oidc(
                db, user, cast("Any", _oidc_data(""))
            ),
        ),
        (
            "saml-update",
            lambda user, db: saml_provisioning._update_saml_user(
                db, user, cast("Any", _saml_data("")), is_admin=False
            ),
        ),
        (
            "saml-convert",
            lambda user, db: saml_provisioning._convert_local_user_to_saml(
                db, user, cast("Any", _saml_data("")), is_admin=False
            ),
        ),
    ]


@pytest.mark.unit
@pytest.mark.parametrize("label,call", _guard_cases(), ids=[c[0] for c in _guard_cases()])
def test_every_provider_guards_its_email_write_identically(label, call):
    user = _FakeGuardUser(email="victim@example.com")
    db = _FakeCommitOnlySession()

    call(user, db)

    assert user.email == "victim@example.com", f"{label} clobbered a stored email with an empty one"
