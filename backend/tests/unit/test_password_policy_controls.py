"""The password-policy controls nothing was exercising (FedRAMP IA-5).

Seven separate controls in ``app/auth/password_policy.py`` (and its
``password_history.py`` service wrapper) could be deleted with the whole suite still
green. Each test below names the consequence it prevents.

The *wiring* — that the endpoints actually consult any of this — is a different
question, and it lives in ``test_password_control_wiring.py``. A policy enforced
perfectly and consulted nowhere is not a control.

* **Password reuse** (``check_password_history``). ``rg check_password_history
  backend/tests`` returned ZERO hits before this file: the FedRAMP IA-5 reuse control
  had no test at all. Flipping ``not self.enabled or`` to ``self.enabled or`` makes the
  function return ``True`` immediately whenever the policy is **on**, so every user may
  set their current password again — and, worse, the forced-change flow becomes a no-op
  the user can satisfy with the credential an administrator just handed them.
* **The minimum-length boundary** (``_check_character_requirements``). No test used a
  password of *exactly* ``min_length``, so ``<`` could become ``<=`` and silently
  require 13 characters where the policy says 12 — a deployment-wide rejection of
  compliant passwords, reported as "password too short" with no way to satisfy it.
* **The personal-information thresholds** (``_check_personal_info``). The
  four-character email-local-part and three-character name-part floors exist so
  ``a@x.com`` / a two-letter name cannot make every password illegal. Nothing pinned
  either side of either threshold.
* **The weak-pattern warnings** (``_check_common_patterns``). ``rg '\\.warnings'
  backend/tests`` was EMPTY: nothing asserted a warning is ever produced, so the whole
  pattern list could be deleted (or made unconditional) unnoticed.
* **``max_age_days <= 0``** (``expiry_cutoff``). ``0`` is the documented "never
  expires". Narrowing the guard to ``< 0`` makes the cutoff ``now``, so **every**
  password reads as expired and every account in the deployment is force-reset on next
  login. Only the *setting's* acceptance of 0 was tested, never the behaviour.
* **The minimum password age** (``min_age_remaining``). There was no minimum age
  anywhere in ``backend/``, which made the bounded history self-defeating: nothing
  rate-limits a password change, so any user could run ``password_history_count``
  throwaway changes back to back, prune the row holding their original out of the
  retained window, and set the original again (FedRAMP IA-5(1)(e)).
* **The current-password floor** (``password_history.check_password_against_history``).
  ``check_password_history`` fails **open** on an entry it cannot verify, so a history
  of unreadable rows turned the reuse control entirely off while returning success.
  Reading the live ``user.hashed_password`` refuses at least the password the caller
  already has, and is also what covers an account whose history was never seeded.

Everything here runs against the real policy object with its settings published through
the process-level auth cache — no database, no HTTP client. One test drives the real
``verify_password``/``get_password_hash`` pair, at bcrypt's unhardened test work factor,
because the wiring at the real call site is part of the control.
"""

from __future__ import annotations

import logging
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from typing import cast

import pytest

from app.auth import password_aging as aging_module
from app.auth import password_history as history_module
from app.auth import password_history as history_service
from app.auth import password_policy as policy_module

#: A password that satisfies every default requirement and trips no weak-pattern rule.
#: Exactly 12 characters — the default ``password_min_length`` — so it doubles as the
#: on-the-boundary case.
AT_MIN_LENGTH = "Tr0ub4dor&3x"

#: The same password one character short.
BELOW_MIN_LENGTH = "Tr0ub4dor&3"


def _publish(**values: Any) -> None:
    """Make the policy see *values* without a database.

    Every requirement is a property resolved through ``get_process_auth_settings()``
    (DB ``auth_config`` > ``.env`` > coded default), so publishing the effective value
    is the supported way to stand a deployment's policy up in a test. The autouse
    ``_clear_process_auth_cache`` fixture in ``tests/conftest.py`` tears it down.

    Published explicitly rather than relying on the coded defaults, because the ambient
    ``.env`` is free to change any of them and a test that only passes at one operator's
    settings is not a control.
    """
    from app.core.process_auth_settings import publish_process_auth_setting

    for key, value in values.items():
        publish_process_auth_setting(key, value)


class _Verifier:
    """A real callable stand-in for ``verify_password`` that records what it was asked.

    Structural, like ``test_account_lifecycle.py``'s fakes: the policy declares
    ``Callable[[str, str], bool]`` and cares about nothing else. Recording the calls is
    the only way to assert the verifier is *consulted* — a history check that never
    calls it cannot detect reuse no matter what it returns.
    """

    def __init__(self, raises: bool = False):
        self.calls: list[tuple[str, str]] = []
        self._raises = raises

    def __call__(self, plain: str, hashed: str) -> bool:
        self.calls.append((plain, hashed))
        if self._raises:
            raise ValueError("hash written under a scheme this build cannot verify")
        return hashed == _fake_hash(plain)


def _fake_hash(plain: str) -> str:
    """The stand-in hash format ``_Verifier`` recognises."""
    return f"hash::{plain}"


def _check(plain: str, history: list[str], verifier: _Verifier) -> bool:
    """Call the reuse check the way ``password_history.py`` does (by keyword)."""
    return history_module.check_password_history(
        plain_password=plain,
        password_history=history,
        verify_func=verifier,
    )


@pytest.fixture
def reuse_enforced():
    """A deployment that enforces the policy and remembers the last 5 passwords."""
    _publish(password_policy_enabled=True, password_history_count=5)


@pytest.fixture
def complexity_enforced():
    """The documented FedRAMP defaults, published so the ambient .env cannot move them."""
    _publish(
        password_policy_enabled=True,
        password_min_length=12,
        password_require_uppercase=True,
        password_require_lowercase=True,
        password_require_digit=True,
        password_require_special=True,
    )


# ── CONTROL 1: password reuse is refused ─────────────────────────────────────────


class TestPasswordReuseIsRefused:
    """Consequence prevented: a user (or an admin-forced change) re-setting a password
    that is already in the last N, which is how a forced reset becomes a no-op."""

    def test_a_password_still_in_history_is_refused(self, reuse_enforced):
        verifier = _Verifier()

        assert _check("Reused-Pass-9", [_fake_hash("Reused-Pass-9")], verifier) is False

    def test_a_genuinely_new_password_is_allowed(self, reuse_enforced):
        """The control that makes the refusal above mean something."""
        verifier = _Verifier()

        assert _check("Brand-New-Pass-9", [_fake_hash("Something-Else-1")], verifier) is True

    def test_the_verifier_is_consulted_for_every_stored_hash(self, reuse_enforced):
        """A check that never calls the verifier cannot detect reuse at all."""
        history = [_fake_hash(f"Old-Pass-{n}") for n in range(3)]
        verifier = _Verifier()

        _check("Brand-New-Pass-9", history, verifier)

        assert [hashed for _plain, hashed in verifier.calls] == history

    def test_it_stops_at_the_first_match(self, reuse_enforced):
        """Reuse is refused on evidence, not after exhausting the list."""
        verifier = _Verifier()

        _check("Reused-Pass-9", [_fake_hash("Reused-Pass-9"), _fake_hash("Older-1")], verifier)

        assert verifier.calls == [("Reused-Pass-9", _fake_hash("Reused-Pass-9"))]

    def test_a_disabled_policy_permits_reuse_without_consulting_the_verifier(self):
        """Turning the policy off must turn the check off — in both directions."""
        _publish(password_policy_enabled=False, password_history_count=5)
        verifier = _Verifier()

        allowed = _check("Reused-Pass-9", [_fake_hash("Reused-Pass-9")], verifier)

        assert allowed is True
        assert verifier.calls == []

    def test_a_history_count_of_zero_disables_the_check(self):
        """``0`` is the documented "remember nothing"; the policy stays on for length etc."""
        _publish(password_policy_enabled=True, password_history_count=0)
        verifier = _Verifier()

        allowed = _check("Reused-Pass-9", [_fake_hash("Reused-Pass-9")], verifier)

        assert allowed is True
        assert verifier.calls == []

    def test_an_empty_history_allows_anything(self, reuse_enforced):
        verifier = _Verifier()

        assert _check("Reused-Pass-9", [], verifier) is True

    def test_a_blank_history_entry_is_skipped_not_verified(self, reuse_enforced):
        """A NULL/empty stored hash is not evidence either way, and must not be verified."""
        verifier = _Verifier()

        allowed = _check("Brand-New-Pass-9", ["", _fake_hash("Older-1")], verifier)

        assert allowed is True
        assert verifier.calls == [("Brand-New-Pass-9", _fake_hash("Older-1"))]

    def test_the_module_level_wrapper_refuses_reuse_too(self, reuse_enforced):
        """A positional call refuses reuse too: plain password, history, verifier."""
        verifier = _Verifier()

        allowed = history_module.check_password_history(
            "Reused-Pass-9", [_fake_hash("Reused-Pass-9")], verifier
        )

        assert allowed is False


class TestOnlyTheConfiguredWindowIsChecked:
    """Consequence prevented: ``password_history[: self.history_count]`` losing its
    bound — either checking nothing (reuse permitted) or checking forever (a user can
    run out of passwords they are allowed to choose)."""

    def test_a_hash_inside_the_window_is_refused(self):
        _publish(password_policy_enabled=True, password_history_count=2)
        history = [_fake_hash("Older-1"), _fake_hash("Reused-Pass-9"), _fake_hash("Ancient-3")]

        assert _check("Reused-Pass-9", history, _Verifier()) is False

    def test_a_hash_beyond_the_window_is_allowed_again(self):
        """The whole point of a bounded history: old enough is reusable."""
        _publish(password_policy_enabled=True, password_history_count=2)
        history = [_fake_hash("Older-1"), _fake_hash("Older-2"), _fake_hash("Reused-Pass-9")]

        assert _check("Reused-Pass-9", history, _Verifier()) is True

    def test_nothing_beyond_the_window_is_even_verified(self):
        _publish(password_policy_enabled=True, password_history_count=2)
        history = [_fake_hash("Older-1"), _fake_hash("Older-2"), _fake_hash("Ancient-3")]
        verifier = _Verifier()

        _check("Brand-New-Pass-9", history, verifier)

        assert [hashed for _plain, hashed in verifier.calls] == history[:2]


class TestAnUnverifiableEntryDoesNotBlockTheChange:
    """Deliberately NOT fail-closed — do not "fix" this into a refusal.

    Refusing the change would leave the user on their CURRENT password, which is a
    guaranteed reuse and strictly worse. The degradation is made loud instead (issue
    #324), so a history that has silently stopped being checked does not look identical
    to one that passed.
    """

    def test_an_entry_that_cannot_be_verified_permits_the_change(self, reuse_enforced):
        verifier = _Verifier(raises=True)

        assert _check("Brand-New-Pass-9", [_fake_hash("Older-1")], verifier) is True

    def test_a_completely_blind_check_is_reported_as_critical(self, reuse_enforced, caplog):
        """``checked == 0`` is "the reuse control is NOT being enforced" — alertable."""
        verifier = _Verifier(raises=True)
        with caplog.at_level(logging.CRITICAL, logger="app.auth.password_history"):
            _check("Brand-New-Pass-9", [_fake_hash("Older-1")], verifier)

        critical = [r for r in caplog.records if r.levelno == logging.CRITICAL]
        assert len(critical) == 1

    def test_a_healthy_history_check_reports_nothing(self, reuse_enforced, caplog):
        """The negative half, and the reason the alert is worth having.

        Found as a surviving mutant: `unverifiable = 0` → `= 1` makes `if unverifiable:`
        always true, so "the reuse control is NOT being enforced" is logged at ERROR or
        CRITICAL on **every** password change. Nothing noticed, because the only assertions
        on that log covered the case where it is supposed to fire.

        An alert that fires on every success is worse than no alert: it trains whoever reads
        it to ignore exactly the message that says a security control has stopped working.
        So the silence is part of the contract, not an absence of behaviour.
        """
        verifier = _Verifier()
        history = [_fake_hash("Older-1"), _fake_hash("Older-2")]

        with caplog.at_level(logging.ERROR, logger="app.auth.password_history"):
            assert _check("Brand-New-Pass-9", history, verifier) is True

        noisy = [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert noisy == [], (
            f"a fully verifiable history logged a degradation: {[r.getMessage() for r in noisy]}"
        )


class TestTheRealCallSiteConsultsTheRealVerifier:
    """Consequence prevented: the service wrapper the endpoints actually call drifting
    away from the policy — passing the wrong hash list, or not passing a verifier at
    all. Uses the app's real bcrypt hasher (rounds=4 while unhardened, ~3 ms)."""

    def test_reuse_is_refused_through_check_password_against_history(self, reuse_enforced):
        from app.core.security import get_password_hash

        password = "Correct-Horse-Battery-9"
        db = _HistoryDB([get_password_hash(password)])

        assert history_service.check_password_against_history(cast(Any, db), 1, password) is False

    def test_a_new_password_is_allowed_through_the_same_path(self, reuse_enforced):
        from app.core.security import get_password_hash

        db = _HistoryDB([get_password_hash("Correct-Horse-Battery-9")])

        assert (
            history_service.check_password_against_history(cast(Any, db), 1, "Totally-Other-1")
            is True
        )


class _HistoryQuery:
    """Chainable ``Query`` stand-in: the filters/ordering are SQL, not logic."""

    def __init__(self, rows: list[Any]):
        self._rows = rows

    def filter(self, *_a: Any, **_k: Any) -> _HistoryQuery:
        return self

    def order_by(self, *_a: Any, **_k: Any) -> _HistoryQuery:
        return self

    def limit(self, _n: int) -> _HistoryQuery:
        return self

    def all(self) -> list[Any]:
        return self._rows

    def first(self) -> Any:
        return self._rows[0] if self._rows else None


class _HistoryDB:
    """Minimal ``Session`` stand-in returning canned ``PasswordHistory`` rows.

    Keyed by model, unlike the other fakes in this suite, because
    ``check_password_against_history`` reads **two** tables: the history rows and
    the account's live ``user.hashed_password``. A model-blind fake would hand the
    current-password lookup a ``PasswordHistory`` row and the distinction under
    test would disappear.
    """

    def __init__(self, hashes: list[str], current_hash: str | None = None):
        self._rows: list[Any] = [SimpleNamespace(password_hash=h) for h in hashes]
        self._user = SimpleNamespace(id=1, hashed_password=current_hash)

    def query(self, model: Any = None, *_a: Any, **_k: Any) -> _HistoryQuery:
        from app.models.user import User

        if model is User:
            return _HistoryQuery([self._user])
        return _HistoryQuery(self._rows)


# ── CONTROL 2: the minimum-length boundary ───────────────────────────────────────


class TestMinimumLengthBoundary:
    """Consequence prevented: ``<`` becoming ``<=``, which rejects a password of exactly
    the advertised minimum — a policy no user can satisfy at the length it states."""

    def test_a_password_of_exactly_min_length_is_accepted(self, complexity_enforced):
        result = policy_module.validate_password(AT_MIN_LENGTH)

        assert result.is_valid is True
        assert result.errors == []

    def test_one_character_short_is_refused(self, complexity_enforced):
        result = policy_module.validate_password(BELOW_MIN_LENGTH)

        assert result.is_valid is False
        assert result.errors == [
            "Password must be at least 12 characters long (currently 11)",
        ]

    def test_the_configured_minimum_is_what_is_enforced(self):
        """Raising the setting must raise the floor — not a hardcoded 12."""
        _publish(
            password_policy_enabled=True,
            password_min_length=16,
            password_require_uppercase=True,
            password_require_lowercase=True,
            password_require_digit=True,
            password_require_special=True,
        )

        assert policy_module.validate_password(AT_MIN_LENGTH).is_valid is False

    def test_an_empty_password_is_refused_with_one_error(self, complexity_enforced):
        result = policy_module.validate_password("")

        assert result.errors == ["Password cannot be empty"]

    def test_a_disabled_policy_accepts_anything(self):
        _publish(password_policy_enabled=False)

        assert policy_module.validate_password("a").is_valid is True


# ── CONTROL 3: the personal-information thresholds ───────────────────────────────


class TestPersonalInformationThresholds:
    """Consequence prevented, in both directions: losing the check (a password that is
    the user's own email name), and losing the FLOOR (a two-letter name or a
    three-letter mailbox making every password containing those letters illegal)."""

    def test_a_four_character_email_local_part_is_refused(self, complexity_enforced):
        result = policy_module.validate_password("Q-Abcd-9zmklp", email="abcd@example.com")

        assert result.errors == ["Password cannot contain your email username"]

    def test_a_three_character_email_local_part_is_below_the_floor(self, complexity_enforced):
        """``len(email_username) >= 4``: ``abc@`` must not outlaw every password with "abc"."""
        result = policy_module.validate_password("Q-Abc-9zmklp", email="abc@example.com")

        assert result.is_valid is True
        assert result.errors == []

    def test_only_the_local_part_matters_not_the_domain(self, complexity_enforced):
        """Otherwise every password containing "example" would be refused deployment-wide."""
        result = policy_module.validate_password("Q-example-91", email="person@example.com")

        assert result.is_valid is True

    def test_a_three_character_name_part_is_refused(self, complexity_enforced):
        result = policy_module.validate_password("Q-Bob-9zmklp", full_name="Bob Smith")

        assert result.errors == ["Password cannot contain parts of your name"]

    def test_a_two_character_name_part_is_below_the_floor(self, complexity_enforced):
        """``len(part) >= 3``: initials and two-letter given names outlaw nothing."""
        result = policy_module.validate_password("Q-Jo-99zmklp", full_name="Jo Nakamura")

        assert result.is_valid is True
        assert result.errors == []

    def test_the_name_check_is_case_insensitive(self, complexity_enforced):
        result = policy_module.validate_password("Q-BOB-9zmklp", full_name="bob smith")

        assert result.errors == ["Password cannot contain parts of your name"]

    def test_only_one_name_error_is_reported(self, complexity_enforced):
        """Two matching parts is still one problem; the loop breaks on the first."""
        result = policy_module.validate_password("Q-BobSmith-91", full_name="Bob Smith")

        assert result.errors == ["Password cannot contain parts of your name"]

    def test_absent_identity_details_are_not_treated_as_a_match(self, complexity_enforced):
        result = policy_module.validate_password(AT_MIN_LENGTH, email=None, full_name=None)

        assert result.is_valid is True


# ── CONTROL 4: weak-pattern warnings are produced, and are non-blocking ──────────


class TestWeakPatternWarnings:
    """Consequence prevented: the pattern list producing nothing (so the advice never
    reaches the user), or producing a warning unconditionally (so it means nothing).
    Nothing in the suite asserted ``result.warnings`` at all before this."""

    WARNING = "Password contains common patterns that may be easily guessed"

    def test_a_password_starting_with_password_warns(self, complexity_enforced):
        result = policy_module.validate_password("Password-1234")

        assert result.warnings == [self.WARNING]

    def test_four_repeated_characters_warn(self, complexity_enforced):
        result = policy_module.validate_password("Xy-Zzzz-91mk")

        assert result.warnings == [self.WARNING]

    def test_sequential_digits_warn(self, complexity_enforced):
        result = policy_module.validate_password("Qk-123456-x!")

        assert result.warnings == [self.WARNING]

    def test_a_strong_password_produces_no_warning(self, complexity_enforced):
        """The control: same code path, opposite outcome."""
        result = policy_module.validate_password(AT_MIN_LENGTH)

        assert result.warnings == []

    def test_a_warning_does_not_block_the_password(self, complexity_enforced):
        """Warnings are advice. Making them blocking would refuse compliant passwords."""
        result = policy_module.validate_password("Password-1234")

        assert result.is_valid is True
        assert result.errors == []

    def test_at_most_one_warning_is_reported(self, complexity_enforced):
        """Several patterns match "password1234"; the user gets one message, not four."""
        result = policy_module.validate_password("Password-123456")

        assert len(result.warnings) == 1


# ── CONTROL 5: max_age_days == 0 means "never expires" ───────────────────────────


class TestMaxAgeZeroNeverExpires:
    """Consequence prevented: narrowing ``max_age_days <= 0`` to ``< 0`` makes the
    cutoff ``now``, so every ``password_changed_at`` in the deployment reads as expired
    and every user is forced through a reset on their next login."""

    def test_zero_disables_the_cutoff_entirely(self):
        _publish(password_policy_enabled=True, password_max_age_days=0)

        assert aging_module.password_expiry_cutoff() is None

    def test_zero_expires_nothing_however_old(self):
        _publish(password_policy_enabled=True, password_max_age_days=0)
        ancient = datetime.now(UTC) - timedelta(days=5000)

        assert aging_module.is_password_expired(ancient) is False

    def test_zero_reports_no_days_until_expiration(self):
        _publish(password_policy_enabled=True, password_max_age_days=0)
        ancient = datetime.now(UTC) - timedelta(days=5000)

        assert aging_module.get_days_until_expiration(ancient) is None

    def test_zero_does_not_expire_an_unknown_change_date(self):
        """``None`` is "treat as expired" only while expiry is actually enforced."""
        _publish(password_policy_enabled=True, password_max_age_days=0)

        assert aging_module.is_password_expired(None) is False

    def test_a_positive_max_age_still_expires(self):
        """The control: with expiry configured, the same inputs expire."""
        _publish(password_policy_enabled=True, password_max_age_days=60)
        old = datetime.now(UTC) - timedelta(days=61)

        assert aging_module.password_expiry_cutoff() is not None
        assert aging_module.is_password_expired(old) is True

    def test_a_positive_max_age_leaves_a_fresh_password_alone(self):
        _publish(password_policy_enabled=True, password_max_age_days=60)
        fresh = datetime.now(UTC) - timedelta(days=1)

        assert aging_module.is_password_expired(fresh) is False


# ── CONTROL 6: a minimum password age, so the bounded history cannot be flushed ──


class TestMinimumPasswordAge:
    """Consequence prevented: the bounded history defeating itself.

    ``_cleanup_old_history`` is a pure keep-newest-N prune and ``PUT /api/users/me``
    carries no rate limit, so with no minimum age an ordinary user could issue
    ``password_history_count`` sequential changes with throwaway passwords — the last
    of which prunes the row holding their original — and then set the original again.
    FedRAMP IA-5(1)(e) defeated with no privilege at all, in one uninterrupted minute.

    ``None`` means "permitted now" throughout, deliberately: the zero case is falsy
    while the last second of the window is a truthy ``timedelta``, so a caller testing
    truthiness rather than ``is not None`` would be right by accident and wrong at the
    boundary.
    """

    def test_a_change_inside_the_window_is_refused(self):
        _publish(password_policy_enabled=True, password_min_age_hours=24)
        just_now = datetime.now(UTC) - timedelta(hours=1)

        remaining = aging_module.password_min_age_remaining(just_now)

        assert remaining is not None
        assert timedelta(hours=22) < remaining <= timedelta(hours=23)

    def test_a_change_after_the_window_is_permitted(self):
        _publish(password_policy_enabled=True, password_min_age_hours=24)
        yesterday = datetime.now(UTC) - timedelta(hours=25)

        assert aging_module.password_min_age_remaining(yesterday) is None

    def test_the_boundary_itself_is_permitted(self):
        """Exactly ``min_age_hours`` old is old enough — ``>`` not ``>=``.

        Pins the comparison that decides whether the advertised "24 hours" actually
        means 24 or silently means 25.
        """
        _publish(password_policy_enabled=True, password_min_age_hours=24)
        now = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)

        assert (
            aging_module.password_min_age_remaining(now - timedelta(hours=24), current_time=now)
            is None
        )
        assert (
            aging_module.password_min_age_remaining(
                now - timedelta(hours=24) + timedelta(seconds=1), current_time=now
            )
            is not None
        )

    def test_zero_disables_the_control(self):
        """The documented off switch, matching ``max_age_days`` == 0."""
        _publish(password_policy_enabled=True, password_min_age_hours=0)

        assert aging_module.password_min_age_remaining(datetime.now(UTC)) is None

    def test_zero_short_circuits_rather_than_falling_through_to_the_arithmetic(self):
        """``<= 0`` is the guard, not ``< 0`` — and the difference is observable.

        Narrowed to ``< 0``, a zero-hour floor stops short-circuiting and starts
        answering from ``(changed_at + 0h) - now`` instead. That agrees for every
        past timestamp, which is why the case above cannot see it, and disagrees
        the moment ``password_changed_at`` is in the future — ordinary clock skew
        between an app node and the database that stamps the column. A control the
        operator switched off would then report a wait.
        """
        _publish(password_policy_enabled=True, password_min_age_hours=0)
        now = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)

        assert (
            aging_module.password_min_age_remaining(now + timedelta(minutes=5), current_time=now)
            is None
        )

    def test_the_smallest_nonzero_floor_still_bites(self):
        """Only ``0`` disables; ``1`` is a one-hour floor, not a second off switch.

        Every other case here configures 24 or 72 hours, and all of them survive a
        guard widened to ``min_age_hours <= 1``. The smallest configurable nonzero
        value is the only one that separates "0 disables" from "anything under two
        hours disables" — the shape an operator setting a deliberately short floor
        would hit.
        """
        _publish(password_policy_enabled=True, password_min_age_hours=1)
        now = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)

        assert aging_module.password_min_age_remaining(
            now - timedelta(minutes=30), current_time=now
        ) == timedelta(minutes=30)

    def test_a_disabled_policy_disables_the_control(self):
        _publish(password_policy_enabled=False, password_min_age_hours=24)

        assert aging_module.password_min_age_remaining(datetime.now(UTC)) is None

    def test_an_unknown_change_date_is_permitted_not_refused(self):
        """NULL is "no recorded change", and it is the ONLY state that can populate it.

        Reading absent data as a fresh password would refuse the change forever on
        every row seeded before the column was maintained.
        """
        _publish(password_policy_enabled=True, password_min_age_hours=24)

        assert aging_module.password_min_age_remaining(None) is None

    def test_a_naive_timestamp_is_treated_as_utc(self):
        """The column is tz-aware, but a naive value must not crash the compare."""
        _publish(password_policy_enabled=True, password_min_age_hours=24)
        naive = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=1)

        remaining = aging_module.password_min_age_remaining(naive)

        # The value, not just "not None": a naive value silently read as a
        # different offset would still be truthy but off by hours.
        assert remaining is not None
        assert timedelta(hours=22) < remaining <= timedelta(hours=23)

    def test_a_naive_current_time_is_treated_as_utc(self):
        """The OTHER side of the subtraction, and it has its own normalisation.

        The case above passes a naive ``password_changed_at``; ``current_time``
        reaches a separate branch that nothing exercised. Callers pass one in from
        a frozen clock or a caller-supplied "as of" time, and a naive value that is
        not normalised does not answer wrongly — it raises ``TypeError`` from
        subtracting an aware datetime from a naive one, turning a policy question
        into a 500 on the password-change path.
        """
        _publish(password_policy_enabled=True, password_min_age_hours=24)
        naive_now = datetime(2026, 8, 13, 12, 0)  # deliberately no tzinfo
        changed_at = datetime(2026, 8, 13, 11, 0, tzinfo=UTC)

        assert aging_module.password_min_age_remaining(
            changed_at, current_time=naive_now
        ) == timedelta(hours=23)

    def test_the_configured_value_is_what_is_enforced(self):
        """Not a hardcoded 24: raising the setting must raise the floor."""
        _publish(password_policy_enabled=True, password_min_age_hours=72)
        now = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)

        # 48 h old against a 72 h floor leaves exactly 24 h — a hardcoded 24 would
        # report None here, and any other multiplier would report a different span.
        assert aging_module.password_min_age_remaining(
            now - timedelta(hours=48), current_time=now
        ) == timedelta(hours=24)

    def test_the_coded_default_is_nonzero(self):
        """A control whose default is "off" would leave the defect unfixed everywhere.

        The layered accessor resolves DB > .env > this default, and there is no
        ``PASSWORD_MIN_AGE_HOURS`` in ``Settings``, so the coded default is what an
        unconfigured deployment enforces.
        """
        _publish(password_policy_enabled=True)

        assert policy_module.password_policy.min_age_hours == (
            policy_module.DEFAULT_PASSWORD_MIN_AGE_HOURS
        )
        assert policy_module.DEFAULT_PASSWORD_MIN_AGE_HOURS > 0


# ── CONTROL 7: the current password is refused even when history says nothing ────


class TestTheCurrentPasswordIsRefusedFromTheLiveColumn:
    """The floor under ``check_password_history``'s deliberate fail-open.

    Two states leave the history rows silent: an account whose history was never
    seeded (the bootstrap super_admin was exactly this), and a history whose entries
    this build cannot verify — which the policy layer treats as fail-OPEN and merely
    logs. In both, re-setting the password you are already using was accepted and
    audited as a successful change.

    Reading ``user.hashed_password`` closes that without stranding anyone: the only
    password it refuses is the one the caller already has.
    """

    def test_the_current_password_is_refused_with_an_empty_history(self, reuse_enforced):
        from app.core.security import get_password_hash

        password = "Correct-Horse-Battery-9"
        db = _HistoryDB([], current_hash=get_password_hash(password))

        assert history_service.check_password_against_history(cast(Any, db), 1, password) is False

    def test_a_different_password_is_still_allowed_with_an_empty_history(self, reuse_enforced):
        """The control: the floor refuses one password, not every password."""
        from app.core.security import get_password_hash

        db = _HistoryDB([], current_hash=get_password_hash("Correct-Horse-Battery-9"))

        assert (
            history_service.check_password_against_history(cast(Any, db), 1, "Totally-Other-1")
            is True
        )

    def test_the_current_password_is_refused_when_every_history_row_is_unreadable(
        self, reuse_enforced
    ):
        """The fail-open case, which is the whole reason this floor exists."""
        from app.core.security import get_password_hash

        password = "Correct-Horse-Battery-9"
        db = _HistoryDB(["not-a-passlib-hash"], current_hash=get_password_hash(password))

        assert history_service.check_password_against_history(cast(Any, db), 1, password) is False

    def test_an_external_identity_placeholder_does_not_raise(self, reuse_enforced):
        """``EXTERNAL_AUTH_NO_PASSWORD`` is not a hash; comparing must not 500."""
        from app.auth.constants import EXTERNAL_AUTH_NO_PASSWORD

        db = _HistoryDB([], current_hash=EXTERNAL_AUTH_NO_PASSWORD)

        assert (
            history_service.check_password_against_history(cast(Any, db), 1, "Totally-Other-1")
            is True
        )

    def test_a_disabled_policy_still_disables_the_floor(
        self,
    ):
        """An operator who turned reuse prevention off has it off, floor included."""
        from app.core.security import get_password_hash

        _publish(password_policy_enabled=False, password_history_count=5)
        password = "Correct-Horse-Battery-9"
        db = _HistoryDB([], current_hash=get_password_hash(password))

        assert history_service.check_password_against_history(cast(Any, db), 1, password) is True


class TestTheDegradationReportTellsTheOperatorWhatToDo:
    """The reuse control going blind is alertable only if the line says so (issue #324, #1373).

    Pinned by level, logger name and stable key phrases, never the full sentence: a reword
    that keeps the meaning must not break these, a blanked or case-mangled fragment must.
    """

    LOGGER = "app.auth.password_history"

    @staticmethod
    def _flaky(fail_for: str):
        """Raises for one stored hash, answers normally for the rest."""

        def verify(plain: str, hashed: str) -> bool:
            if hashed == fail_for:
                raise ValueError("unreadable")
            return hashed == _fake_hash(plain)

        return verify

    def _report(self, caplog, level: int):
        recs = [
            r
            for r in caplog.records
            if r.name == self.LOGGER
            and r.levelno == level
            and "Password-history check was" in r.getMessage()
        ]
        assert len(recs) == 1, [r.getMessage() for r in caplog.records]
        return recs[0].getMessage()

    def test_a_blind_check_says_so_and_how_to_investigate(self, reuse_enforced, caplog):
        caplog.set_level(logging.DEBUG, logger=self.LOGGER)
        _check("Brand-New-Pass-9", [_fake_hash("Older-1")], _Verifier(raises=True))

        msg = self._report(caplog, logging.CRITICAL)
        assert "Password-history check was completely blind" in msg
        assert "1 of 1 entries could not be verified" in msg
        assert "The reuse control is NOT being enforced" in msg
        assert "Inspect those password_history rows" in msg
        assert "something is stored there that this build's password context cannot parse" in msg
        assert "non-passlib sentinel" in msg
        assert "Changing FIPS_MODE is NOT a cause" in msg
        assert "every scheme is registered for verification in both modes" in msg

    def test_a_partly_readable_history_is_an_error_not_a_blind_spot(self, reuse_enforced, caplog):
        caplog.set_level(logging.DEBUG, logger=self.LOGGER)
        unreadable, readable = _fake_hash("Older-1"), _fake_hash("Older-2")

        assert _check("Brand-New-Pass-9", [unreadable, readable], self._flaky(unreadable)) is True

        msg = self._report(caplog, logging.ERROR)
        assert "Password-history check was degraded" in msg
        assert "1 of 2 entries could not be verified" in msg
        assert "The reuse control is partially enforced" in msg
        assert "completely blind" not in msg
        assert not [r for r in caplog.records if r.levelno == logging.CRITICAL]

    def test_each_unreadable_entry_logs_its_traceback_by_name(self, reuse_enforced, caplog):
        caplog.set_level(logging.DEBUG, logger=self.LOGGER)
        _check("Brand-New-Pass-9", [_fake_hash("Older-1")], _Verifier(raises=True))

        entry = [
            r
            for r in caplog.records
            if "Could not verify a password-history entry" in r.getMessage()
        ]
        assert len(entry) == 1
        assert entry[0].getMessage().startswith("Could not verify")
        assert entry[0].getMessage().endswith("password-history entry")
        assert entry[0].name == self.LOGGER
        assert entry[0].levelno == logging.ERROR
        assert entry[0].exc_info and entry[0].exc_info[0] is ValueError

    @staticmethod
    def _unreadable_for(*fail_for: str):
        """Raises for every listed stored hash, answers normally for the rest."""

        def verify(plain: str, hashed: str) -> bool:
            if hashed in fail_for:
                raise ValueError("unreadable")
            return hashed == _fake_hash(plain)

        return verify

    def test_every_unreadable_entry_is_counted(self, reuse_enforced, caplog):
        """The count is how the operator learns the whole window is corrupt, not one stray row."""
        caplog.set_level(logging.DEBUG, logger=self.LOGGER)
        first, second = _fake_hash("Older-1"), _fake_hash("Older-2")

        _check("Brand-New-Pass-9", [first, second], self._unreadable_for(first, second))

        assert "2 of 2 entries could not be verified" in self._report(caplog, logging.CRITICAL)

    def test_every_readable_entry_is_counted(self, reuse_enforced, caplog):
        """The total is every entry examined: a counter stuck at one under-reports the window."""
        caplog.set_level(logging.DEBUG, logger=self.LOGGER)
        unreadable = _fake_hash("Older-1")
        history = [unreadable, _fake_hash("Older-2"), _fake_hash("Older-3")]

        _check("Brand-New-Pass-9", history, self._unreadable_for(unreadable))

        assert "1 of 3 entries could not be verified" in self._report(caplog, logging.ERROR)


class TestAReuseAttemptIsLogged:
    """A refused reuse is a security event (FedRAMP IA-5): the operator's only record of it is
    this WARNING. Pinned by level, logger name and the start and end of the line."""

    def test_a_refused_reuse_logs_a_warning_by_name(self, reuse_enforced, caplog):
        caplog.set_level(logging.DEBUG, logger="app.auth.password_history")

        assert _check("Reused-Pass-9", [_fake_hash("Reused-Pass-9")], _Verifier()) is False

        (rec,) = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert rec.name == "app.auth.password_history"
        assert rec.getMessage().startswith("Password reuse detected")
        assert rec.getMessage().endswith("in history check")
        assert "Reused-Pass-9" not in rec.getMessage()
