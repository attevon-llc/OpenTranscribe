"""Password policy enforcement module (FedRAMP IA-5 compliant).

Implements NIST SP 800-63B password requirements:
- Minimum length enforcement (default: 12 characters)
- Character complexity requirements (uppercase, lowercase, digits, special)
- The blocklist and the optional breach-count check

The settings of the two other password concerns are read here too (the
``PasswordPolicy`` properties), but their rules live beside it: expiry and minimum
age in ``password_aging.py``, the reuse check in ``password_history.py``.

Every setting is admin-editable at runtime (Settings -> Authentication ->
Password Policy) and resolves DB ``auth_config`` > ``.env`` > coded default, the
same rule as the rest of the auth plane. The policy can be turned off entirely
for non-FedRAMP environments with ``password_policy_enabled``.
"""

import logging
import re
import unicodedata
from dataclasses import dataclass
from dataclasses import field

from app.auth import password_blocklist
from app.core.config import settings
from app.core.env import is_truthy
from app.core.process_auth_settings import get_process_auth_settings

logger = logging.getLogger(__name__)


# Special characters allowed in passwords (OWASP recommended set)
SPECIAL_CHARACTERS = r"""!@#$%^&*()_+\-=\[\]{};':"\\|,.<>\/?`~"""
SPECIAL_CHARS_DISPLAY = "!@#$%^&*()_+-=[]{}|;':\",./<>?`~"

#: The four tiers an admin can pick. ``basic`` is a light opt-in preset, ``standard`` is
#: NIST SP 800-63B-4, ``hardened`` is DISA STIG style (the individual values, forced
#: rotation, history), ``custom`` is exactly the individual values as set.
PROFILE_BASIC = "basic"
PROFILE_STANDARD = "standard"
PROFILE_HARDENED = "hardened"
PROFILE_CUSTOM = "custom"
VALID_PROFILES = (PROFILE_BASIC, PROFILE_STANDARD, PROFILE_HARDENED, PROFILE_CUSTOM)
#: Earlier spellings, still accepted from ``.env`` and from rows already in ``auth_config``.
PROFILE_ALIASES = {"nist": PROFILE_STANDARD, "stig": PROFILE_HARDENED}


def canonical_profile(value: object) -> str | None:
    """Map a profile spelling (case/whitespace-insensitive, aliases included) to its tier."""
    name = str(value).strip().lower()
    name = PROFILE_ALIASES.get(name, name)
    return name if name in VALID_PROFILES else None


#: NIST SP 800-63B-4 section 3.1.1.2: 15 when the password is the only factor, 8 when it
#: is used together with MFA; verifiers SHALL accept at least 64 characters.
NIST_MIN_LENGTH = 15
NIST_MIN_LENGTH_WITH_MFA = 8
#: ``basic`` asks for 8 characters whether or not MFA is on.
BASIC_MIN_LENGTH = 8
NIST_MIN_ACCEPTED_MAX_LENGTH = 64
NIST_DEFAULT_MAX_LENGTH = 128

#: Always a context word: a password built from the product's own name is guessable.
PRODUCT_CONTEXT_WORDS = ("opentranscribe",)

#: Coded default for ``password_min_age_hours`` — FedRAMP IA-5(1)(d)'s "minimum
#: lifetime restriction", whose baseline value is one day.
#:
#: Nonzero by default on purpose. With no minimum age, the bounded history is
#: self-defeating: ``_cleanup_old_history`` keeps only the newest
#: ``password_history_count`` rows, so any user can issue that many back-to-back
#: changes with throwaway passwords, flush the row holding their original, and set
#: the original again. At 24 h that attack costs ``password_history_count`` days
#: (24 by default) instead of one uninterrupted minute.
DEFAULT_PASSWORD_MIN_AGE_HOURS = 24


@dataclass
class PasswordValidationResult:
    """Result of password validation.

    Attributes:
        is_valid: Whether the password meets all requirements
        errors: List of specific validation errors
        warnings: List of warnings (non-blocking issues)
    """

    is_valid: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def add_error(self, error: str) -> None:
        """Add a validation error."""
        self.errors.append(error)
        self.is_valid = False

    def add_warning(self, warning: str) -> None:
        """Add a validation warning."""
        self.warnings.append(warning)


class PasswordPolicy:
    """Password policy enforcement following FedRAMP IA-5 controls.

    This class validates passwords against configurable requirements and
    manages password history to prevent reuse.

    Every requirement below is a **property**, read through
    ``get_process_auth_settings()`` at the moment it is checked, so it resolves
    DB ``auth_config`` > ``.env`` > coded default. They used to be plain
    attributes assigned from ``settings.*`` in ``__init__``, and the module-level
    ``password_policy`` singleton is built at import — so all eight admin
    controls were frozen at the value the process started with and saving any of
    them changed nothing.

    Properties rather than a ``reload()`` because the enforcement points are
    reached without a session (``schemas/user.py`` validates inside a Pydantic
    model) and because a second cached copy here would be a second thing to
    invalidate; ``_ProcessAuthSettings`` already owns exactly one cache.

    Configuration keys (category ``password_policy``):
        password_policy_enabled, password_min_length, password_require_uppercase,
        password_require_lowercase, password_require_digit,
        password_require_special, password_history_count, password_max_age_days,
        password_min_age_hours.

    The tier (``password_policy_profile``) decides which of these apply; see
    ``docs-site/docs/configuration/password-policy.md``.
    """

    # Common password patterns to avoid (compiled for performance)
    _COMMON_PATTERNS = [
        r"^password",  # starts with "password"
        r"^qwerty",  # starts with "qwerty"
        r"^123456",  # starts with "123456"
        r"(.)\1{3,}",  # 4+ repeated characters
        r"(012|123|234|345|456|567|678|789|890){2,}",  # sequential numbers
        r"(abc|bcd|cde|def|efg|fgh|ghi|hij|ijk|jkl|klm|lmn|mno|nop|opq|pqr|qrs|rst|stu|tuv|uvw|vwx|wxy|xyz){2,}",  # sequential letters
    ]

    @property
    def enabled(self) -> bool:
        """Whether the policy is enforced at all."""
        return get_process_auth_settings().password_policy_enabled

    @property
    def profile(self) -> str:
        """The active tier: ``basic``, ``standard``, ``hardened`` or ``custom``.

        ``nist`` and ``stig`` are accepted as aliases of ``standard`` and ``hardened``.
        An unrecognised value (a typo) resolves to ``hardened`` - the strictest rule set -
        and is logged, rather than raising: a bad setting must not turn every
        registration into a 500, and it must not silently weaken the policy either.
        """
        raw = get_process_auth_settings().password_policy_profile
        value = canonical_profile(raw)
        if value is not None:
            return value
        logger.warning(
            "Unknown PASSWORD_POLICY_PROFILE %r (expected one of %s, or the aliases %s); using %r",
            raw,
            ", ".join(VALID_PROFILES),
            ", ".join(PROFILE_ALIASES),
            PROFILE_HARDENED,
        )
        return PROFILE_HARDENED

    @property
    def is_preset(self) -> bool:
        """True under the ``basic`` and ``standard`` presets.

        Fixed rules, no composition, no expiry, history or minimum age, whatever the individual
        settings say.
        """
        return self.profile in (PROFILE_BASIC, PROFILE_STANDARD)

    @property
    def min_length(self) -> int:
        """Minimum accepted password length (single-factor case under the presets)."""
        if self.profile == PROFILE_BASIC:
            return BASIC_MIN_LENGTH
        if self.profile == PROFILE_STANDARD:
            return NIST_MIN_LENGTH
        return get_process_auth_settings().password_min_length

    def min_length_for(self, mfa_protected: bool = False) -> int:
        """Minimum length for a user who is (or is not) protected by MFA.

        Only ``standard`` distinguishes the two cases (15 vs 8); ``basic`` is 8 for everybody,
        ``hardened`` and ``custom`` use the configured ``PASSWORD_MIN_LENGTH``.
        """
        if self.profile == PROFILE_STANDARD and mfa_protected:
            return NIST_MIN_LENGTH_WITH_MFA
        return self.min_length

    @property
    def max_length(self) -> int:
        """Longest accepted password; 0 = no cap. Under the presets never below 64."""
        configured = get_process_auth_settings().get_int("password_max_length", 0)
        if self.is_preset:
            return (
                max(configured, NIST_MIN_ACCEPTED_MAX_LENGTH)
                if configured > 0
                else (NIST_DEFAULT_MAX_LENGTH)
            )
        return max(configured, 0)

    @property
    def require_uppercase(self) -> bool:
        """Whether an upper-case letter is required (never under the presets)."""
        return not self.is_preset and get_process_auth_settings().password_require_uppercase

    @property
    def require_lowercase(self) -> bool:
        """Whether a lower-case letter is required (never under the presets)."""
        return not self.is_preset and get_process_auth_settings().password_require_lowercase

    @property
    def require_digit(self) -> bool:
        """Whether a digit is required (never under the presets)."""
        return not self.is_preset and get_process_auth_settings().password_require_digit

    @property
    def require_special(self) -> bool:
        """Whether a special character is required (never under the presets)."""
        return not self.is_preset and get_process_auth_settings().password_require_special

    @property
    def history_count(self) -> int:
        """How many previous passwords may not be reused. 0 disables the check."""
        if self.is_preset:
            return 0
        return get_process_auth_settings().password_history_count

    @property
    def max_age_days(self) -> int:
        """Days before a password expires. 0 disables expiry (always, under the presets)."""
        if self.is_preset:
            return 0
        return get_process_auth_settings().password_max_age_days

    @property
    def blocklist_enabled(self) -> bool:
        """Whether new passwords are screened against the breached/common list.

        Profile default: on for ``standard`` (required by SP 800-63B-4) and ``basic`` (used
        when a list is installed, never required), off for ``hardened`` and ``custom``
        (unchanged behaviour). ``PASSWORD_BLOCKLIST_ENABLED`` overrides.
        """
        override = str(get_process_auth_settings().get("password_blocklist_enabled", "")).strip()
        if override:
            return is_truthy(override)
        return self.blocklist_default

    @property
    def blocklist_default(self) -> bool:
        """The tier's own blocklist setting, used when ``PASSWORD_BLOCKLIST_ENABLED`` is unset."""
        return self.is_preset

    @property
    def online_check_enabled(self) -> bool:
        """Whether the optional online k-anonymity breach lookup is on (default off)."""
        return get_process_auth_settings().get_bool(
            "password_hibp_enabled", bool(settings.PASSWORD_HIBP_ENABLED)
        )

    @property
    def context_words(self) -> list[str]:
        """Static context-specific words (product name + operator additions)."""
        configured = str(get_process_auth_settings().get("password_context_words", "") or "")
        extra = [w.strip() for w in configured.split(",") if w.strip()]
        return [*PRODUCT_CONTEXT_WORDS, *extra]

    @property
    def min_age_hours(self) -> int:
        """Hours a password must be kept before it may be changed again. 0 disables.

        Always 0 under the presets (no history to protect, and a lockout on
        voluntary changes is the opposite of the "change on evidence of compromise" rule).

        The other bookend of :attr:`max_age_days`. Read through the same layered
        accessor, but with its coded default here rather than as a
        ``DynamicAuthSettings`` property, because ``get_int`` resolves an unknown
        key the same way — DB ``auth_config`` > ``.env`` > this default.
        """
        if self.is_preset:
            return 0
        return get_process_auth_settings().get_int(
            "password_min_age_hours", DEFAULT_PASSWORD_MIN_AGE_HOURS
        )

    def _check_character_requirements(
        self, password: str, mfa_protected: bool = False
    ) -> list[str]:
        """Check password against character complexity requirements.

        Validates length, uppercase, lowercase, digit, and special character
        requirements based on the configured policy settings.

        Args:
            password: The plaintext password to validate
            mfa_protected: Whether the account has MFA, which selects the minimum length that applies

        Returns:
            List of error messages for failed requirements (empty if all pass)
        """
        errors: list[str] = []

        # Length check
        min_length = self.min_length_for(mfa_protected)
        if len(password) < min_length:
            errors.append(
                f"Password must be at least {min_length} characters long "
                f"(currently {len(password)})"
            )

        max_length = self.max_length
        if max_length and len(password) > max_length:
            errors.append(f"Password must be at most {max_length} characters long")

        # Uppercase check
        if self.require_uppercase and not re.search(r"[A-Z]", password):
            errors.append("Password must contain at least one uppercase letter")

        # Lowercase check
        if self.require_lowercase and not re.search(r"[a-z]", password):
            errors.append("Password must contain at least one lowercase letter")

        # Digit check
        if self.require_digit and not re.search(r"\d", password):
            errors.append("Password must contain at least one digit")

        # Special character check
        if self.require_special and not re.search(
            f"[{re.escape(SPECIAL_CHARS_DISPLAY)}]", password
        ):
            errors.append(
                f"Password must contain at least one special character ({SPECIAL_CHARS_DISPLAY})"
            )

        return errors

    def _check_personal_info(
        self,
        password: str,
        email: str | None,
        full_name: str | None,
    ) -> list[str]:
        """Check that password doesn't contain personal information.

        Validates that the password doesn't contain the user's email username
        or parts of their name to prevent easily guessable passwords.

        Args:
            password: The plaintext password to validate
            email: Optional email to check password doesn't contain
            full_name: Optional full name to check password doesn't contain

        Returns:
            List of error messages for personal info found (empty if none)
        """
        errors: list[str] = []
        password_lower = password.lower()

        # Check if email username is in password (case-insensitive)
        if email:
            email_username = email.split("@")[0].lower()
            if len(email_username) >= 4 and email_username in password_lower:
                errors.append("Password cannot contain your email username")

        # Check if any name part (3+ chars) is in password
        if full_name:
            name_parts = full_name.lower().split()
            for part in name_parts:
                if len(part) >= 3 and part in password_lower:
                    errors.append("Password cannot contain parts of your name")
                    break

        return errors

    def _check_common_patterns(self, password: str) -> list[str]:
        """Check password against common weak patterns.

        Validates that the password doesn't match common patterns that make
        it easily guessable, such as starting with "password", "qwerty",
        sequential numbers/letters, or repeated characters.

        Args:
            password: The plaintext password to validate

        Returns:
            List of warning messages for patterns found (empty if none)
        """
        warnings: list[str] = []
        password_lower = password.lower()

        for pattern in self._COMMON_PATTERNS:
            if re.search(pattern, password_lower):
                warnings.append("Password contains common patterns that may be easily guessed")
                break

        return warnings

    def _check_blocklist(
        self, password: str, email: str | None, full_name: str | None
    ) -> list[str]:
        """Breached/common-password and context-word screening (SP 800-63B-4)."""
        errors: list[str] = []
        if password_blocklist.is_blocklisted(password, str(settings.PASSWORD_BLOCKLIST_PATH)):
            errors.append(
                "Password is too common or appears in a list of known breached passwords; "
                "choose a different one"
            )

        words = list(self.context_words)
        if email:
            words.append(email.split("@")[0])
        if full_name:
            words.extend(full_name.split())
        hit = password_blocklist.find_context_word(password, words)
        if hit is not None:
            errors.append(
                "Password cannot contain the application name or words specific to your account"
            )
        return errors

    def _check_online_breach(self, password: str) -> list[str]:
        """Optional HIBP-style k-anonymity lookup. Fails open (logged) on any error."""
        if not self.online_check_enabled:
            return []
        count = password_blocklist.pwned_count(
            password,
            str(settings.PASSWORD_HIBP_URL),
            float(settings.PASSWORD_HIBP_TIMEOUT_SECONDS),
        )
        if count:
            return ["Password has appeared in a known data breach; choose a different one"]
        return []

    def validate_password(
        self,
        password: str,
        email: str | None = None,
        full_name: str | None = None,
        mfa_protected: bool = False,
    ) -> PasswordValidationResult:
        """Validate a password against the configured policy.

        Performs comprehensive validation including character requirements,
        personal information checks, and common pattern detection.

        Args:
            password: The plaintext password to validate
            email: Optional email to check password doesn't contain
            full_name: Optional full name to check password doesn't contain
            mfa_protected: The account is protected by MFA (enrolled, or MFA is required
                of it). Only the ``standard`` profile reads this: it lowers the minimum from
                15 to 8 characters.

        Returns:
            PasswordValidationResult with validation status and any errors
        """
        result = PasswordValidationResult(is_valid=True)

        if not self.enabled:
            return result

        if not password:
            result.add_error("Password cannot be empty")
            return result

        if self.is_preset:
            # Length is counted in code points after NFKC, and the same form is hashed
            # (core.security.get_password_hash), so what was validated is what is stored.
            password = unicodedata.normalize("NFKC", password)

        # Check character requirements (length, uppercase, lowercase, digit, special)
        for error in self._check_character_requirements(password, mfa_protected):
            result.add_error(error)

        # Check password doesn't contain user information
        for error in self._check_personal_info(password, email, full_name):
            result.add_error(error)

        if self.blocklist_enabled:
            for error in self._check_blocklist(password, email, full_name):
                result.add_error(error)

        # Last: it costs a network round trip, so only spend it on an otherwise-acceptable
        # password.
        if result.is_valid:
            for error in self._check_online_breach(password):
                result.add_error(error)

        # Check for common weak patterns
        for warning in self._check_common_patterns(password):
            result.add_warning(warning)

        return result

    def get_policy_requirements(self) -> dict:
        """Get the current password policy requirements.

        Returns:
            Dictionary describing current policy settings
        """
        return {
            "enabled": self.enabled,
            "profile": self.profile,
            "min_length": self.min_length,
            "min_length_with_mfa": self.min_length_for(True),
            "max_length": self.max_length,
            "blocklist_enabled": self.blocklist_enabled,
            "online_check_enabled": self.online_check_enabled,
            "blocklist_status": password_blocklist.blocklist_status(
                str(settings.PASSWORD_BLOCKLIST_PATH)
            ),
            "require_uppercase": self.require_uppercase,
            "require_lowercase": self.require_lowercase,
            "require_digit": self.require_digit,
            "require_special": self.require_special,
            "special_characters": SPECIAL_CHARS_DISPLAY,
            "history_count": self.history_count,
            "max_age_days": self.max_age_days,
            "min_age_hours": self.min_age_hours,
        }


class _FixedTierPolicy(PasswordPolicy):
    """The policy as it would be under one named tier, every other setting as stored."""

    def __init__(self, profile: str) -> None:
        self._fixed_profile = profile

    @property
    def profile(self) -> str:
        """The tier this view was made for, whatever ``password_policy_profile`` holds."""
        return self._fixed_profile


def tier_rules(profile: str) -> dict[str, int | bool]:
    """The rules ``profile`` enforces with the stored settings: the same properties, one tier.

    The admin panel previews a tier before it is saved from this, so it holds no copy of the
    tier rules.
    """
    view = _FixedTierPolicy(profile)
    return {
        "is_preset": view.is_preset,
        "min_length": view.min_length,
        "min_length_with_mfa": view.min_length_for(True),
        "max_length": view.max_length,
        "require_uppercase": view.require_uppercase,
        "require_lowercase": view.require_lowercase,
        "require_digit": view.require_digit,
        "require_special": view.require_special,
        "history_count": view.history_count,
        "max_age_days": view.max_age_days,
        "min_age_hours": view.min_age_hours,
        "blocklist_enabled": view.blocklist_enabled,
        "blocklist_default": view.blocklist_default,
    }


def tier_presets() -> dict[str, dict[str, int | bool]]:
    """:func:`tier_rules` for every tier, keyed by tier name."""
    return {profile: tier_rules(profile) for profile in VALID_PROFILES}


# Global password policy instance
password_policy = PasswordPolicy()


def validate_password(
    password: str,
    email: str | None = None,
    full_name: str | None = None,
    mfa_protected: bool = False,
) -> PasswordValidationResult:
    """Validate a password against the configured policy.

    Convenience function that uses the global password policy instance.

    Args:
        password: The plaintext password to validate
        email: Optional email to check password doesn't contain
        full_name: Optional full name to check password doesn't contain
        mfa_protected: Account is MFA-protected (lowers the ``standard`` minimum to 8)

    Returns:
        PasswordValidationResult with validation status and any errors
    """
    return password_policy.validate_password(password, email, full_name, mfa_protected)


def get_policy_requirements() -> dict:
    """Get the current password policy requirements.

    Convenience function that uses the global password policy instance.

    Returns:
        Dictionary describing current policy settings
    """
    return password_policy.get_policy_requirements()
