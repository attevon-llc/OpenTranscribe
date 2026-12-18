"""The settings registry: every setting that moved from ``.env`` to the admin tier (D5, C8).

Each entry names the environment variable a deployment may already set, where the admin tier
stores the value (``store`` and ``key``) and the admin page that edits it. The one resolver
(``settings_resolver.resolve_setting``) reads every entry the same way: the stored value, then the
value ``.env`` (or the process environment) set, then the coded default of the settings classes.

The 197 entries are the class (b) rows of the ENV-0 inventory
(``docs/design/repo-hardening/inventory/env-classification.tsv``, column ``target``). Stores:

* ``auth_config``: a row of ``auth_config`` (``AuthConfigService``), typed by its
  ``DATA_TYPE_MAPPING``; the key's env name is ``AuthConfigService.env_var_for(key)``.
* ``system_settings``: a ``system_settings`` row; the value is typed like the settings field.
* ``auth_mail``: a column of the ``email_notification_config`` row designated for auth mail
  (``system_settings`` ``email.auth_config_uuid``). A designation replaces the env SMTP
  transport as a whole, so every ``SMTP_*`` name reads from it while it resolves.
* ``none``: no system-level row exists (the LLM and ASR provider defaults; per-user and shared
  connections live in their own tables). The page shows the source; the value is ``.env`` or
  the default.

No Alembic revision may seed a row for a key here: a seeded default would hide a ``.env`` value
(``tests/unit/settings_sources/test_settings_registry.py``).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class SettingStore(StrEnum):
    """Where the admin tier keeps a registry setting."""

    AUTH_CONFIG = "auth_config"
    SYSTEM_SETTINGS = "system_settings"
    AUTH_MAIL = "auth_mail"
    NONE = "none"


@dataclass(frozen=True)
class SettingSpec:
    """One registry entry.

    Attributes:
        env_name: The environment variable (and settings field) a deployment may set.
        store: Where the admin tier stores the value.
        key: The stored key (``auth_config`` key, ``system_settings`` key or mail column);
            ``None`` for the ``none`` store.
        page: The admin page that shows it, a stable slug (``authentication/ldap``).
        sensitive: A secret: its value never leaves the server, only whether it is set.
    """

    env_name: str
    store: SettingStore
    key: str | None
    page: str
    sensitive: bool

    @property
    def area(self) -> str:
        """The page's top-level area (``authentication``, ``llm``, ``search``, ...)."""
        return self.page.split("/", 1)[0]

    @property
    def editable(self) -> bool:
        """Whether an admin can store a value for it (every store but ``none``)."""
        return self.store is not SettingStore.NONE


#: Secrets: the API reports only whether one is set.
SENSITIVE_NAMES = frozenset(
    {
        "ANTHROPIC_API_KEY",
        "ASSEMBLYAI_API_KEY",
        "AZURE_SPEECH_KEY",
        "DEEPGRAM_API_KEY",
        "GEMINI_API_KEY",
        "GLADIA_API_KEY",
        "GOOGLE_CLOUD_CREDENTIALS",
        "GROQ_API_KEY",
        "LDAP_BIND_PASSWORD",
        "OIDC_CLIENT_SECRET",
        "OPENAI_API_KEY",
        "OPENROUTER_API_KEY",
        "PROXY_SHARED_SECRET",
        "PYANNOTE_API_KEY",
        "SAML_SP_PRIVATE_KEY",
        "SMTP_PASSWORD",
        "SPEECHMATICS_API_KEY",
        "TINFOIL_API_KEY",
        "VLLM_API_KEY",
    }
)

#: (env name, ``auth_config`` key, page)
_AUTH_CONFIG: tuple[tuple[str, str | None, str], ...] = (
    ("LDAP_ADMIN_GROUPS", "ldap_admin_groups", "authentication/ldap"),
    ("LDAP_ADMIN_USERS", "ldap_admin_users", "authentication/ldap"),
    ("LDAP_BIND_DN", "ldap_bind_dn", "authentication/ldap"),
    ("LDAP_BIND_PASSWORD", "ldap_bind_password", "authentication/ldap"),
    ("LDAP_CA_CERT_FILE", "ldap_ca_cert_file", "authentication/ldap"),
    ("LDAP_EMAIL_ATTR", "ldap_email_attr", "authentication/ldap"),
    ("LDAP_ENABLED", "ldap_enabled", "authentication/ldap"),
    ("LDAP_GROUP_ATTR", "ldap_group_attr", "authentication/ldap"),
    ("LDAP_NAME_ATTR", "ldap_name_attr", "authentication/ldap"),
    ("LDAP_PORT", "ldap_port", "authentication/ldap"),
    ("LDAP_RECURSIVE_GROUPS", "ldap_recursive_groups", "authentication/ldap"),
    ("LDAP_SEARCH_BASE", "ldap_search_base", "authentication/ldap"),
    ("LDAP_SERVER", "ldap_server", "authentication/ldap"),
    ("LDAP_TIMEOUT", "ldap_timeout", "authentication/ldap"),
    ("LDAP_TLS_SERVER_NAME", "ldap_tls_server_name", "authentication/ldap"),
    ("LDAP_TLS_SKIP_VERIFY", "ldap_tls_skip_verify", "authentication/ldap"),
    ("LDAP_USERNAME_ATTR", "ldap_username_attr", "authentication/ldap"),
    ("LDAP_USER_GROUPS", "ldap_user_groups", "authentication/ldap"),
    ("LDAP_USER_SEARCH_FILTER", "ldap_user_search_filter", "authentication/ldap"),
    ("LDAP_USE_SSL", "ldap_use_ssl", "authentication/ldap"),
    ("LDAP_USE_TLS", "ldap_use_tls", "authentication/ldap"),
    ("ALLOW_OPEN_REGISTRATION", "allow_registration", "authentication/local"),
    ("LOCAL_AUTH_ENABLED", "local_enabled", "authentication/local"),
    ("REQUIRE_ACCOUNT_APPROVAL", "require_account_approval", "authentication/local"),
    (
        "ACCOUNT_LOCKOUT_DURATION_MINUTES",
        "account_lockout_duration_minutes",
        "authentication/lockout",
    ),
    ("ACCOUNT_LOCKOUT_ENABLED", "account_lockout_enabled", "authentication/lockout"),
    (
        "ACCOUNT_LOCKOUT_MAX_DURATION_MINUTES",
        "account_lockout_max_duration_minutes",
        "authentication/lockout",
    ),
    ("ACCOUNT_LOCKOUT_PROGRESSIVE", "account_lockout_progressive", "authentication/lockout"),
    ("ACCOUNT_LOCKOUT_THRESHOLD", "account_lockout_threshold", "authentication/lockout"),
    ("RATE_LIMIT_AUTH_PER_MINUTE", "rate_limit_auth_per_minute", "authentication/lockout"),
    ("RATE_LIMIT_ENABLED", "rate_limit_enabled", "authentication/lockout"),
    ("LOGIN_BANNER_CLASSIFICATION", "login_banner_classification", "authentication/login-banner"),
    ("LOGIN_BANNER_ENABLED", "login_banner_enabled", "authentication/login-banner"),
    ("LOGIN_BANNER_TEXT", "login_banner_text", "authentication/login-banner"),
    ("MFA_BACKUP_CODE_COUNT", "mfa_backup_code_count", "authentication/mfa"),
    ("MFA_ENABLED", "mfa_enabled", "authentication/mfa"),
    ("MFA_ISSUER_NAME", "mfa_issuer_name", "authentication/mfa"),
    ("MFA_REQUIRED", "mfa_required", "authentication/mfa"),
    ("MFA_REQUIRED_FOR_ADMINS", "mfa_required_for_admins", "authentication/mfa"),
    ("MFA_TOKEN_EXPIRE_MINUTES", "mfa_token_expire_minutes", "authentication/mfa"),
    ("OIDC_ADMIN_ROLE", "oidc_admin_role", "authentication/oidc"),
    ("OIDC_ALLOWED_GROUPS", "oidc_allowed_groups", "authentication/oidc"),
    ("OIDC_AUDIENCE", "oidc_audience", "authentication/oidc"),
    ("OIDC_BLOCKED_GROUPS", "oidc_blocked_groups", "authentication/oidc"),
    ("OIDC_CALLBACK_URL", "oidc_callback_url", "authentication/oidc"),
    ("OIDC_CLIENT_ID", "oidc_client_id", "authentication/oidc"),
    ("OIDC_CLIENT_SECRET", "oidc_client_secret", "authentication/oidc"),
    ("OIDC_DISCOVERY_URL", "oidc_discovery_url", "authentication/oidc"),
    ("OIDC_ENABLED", "oidc_enabled", "authentication/oidc"),
    ("OIDC_INTERNAL_URL", "oidc_internal_url", "authentication/oidc"),
    ("OIDC_ISSUER", "oidc_issuer", "authentication/oidc"),
    ("OIDC_REALM", "oidc_realm", "authentication/oidc"),
    ("OIDC_ROLES_CLAIM", "oidc_roles_claim", "authentication/oidc"),
    ("OIDC_SCOPES", "oidc_scopes", "authentication/oidc"),
    ("OIDC_SERVER_URL", "oidc_server_url", "authentication/oidc"),
    ("OIDC_TIMEOUT", "oidc_timeout", "authentication/oidc"),
    ("OIDC_USE_PKCE", "oidc_use_pkce", "authentication/oidc"),
    ("OIDC_VERIFY_AUDIENCE", "oidc_verify_audience", "authentication/oidc"),
    ("OIDC_VERIFY_ISSUER", "oidc_verify_issuer", "authentication/oidc"),
    ("PASSWORD_BLOCKLIST_ENABLED", "password_blocklist_enabled", "authentication/password-policy"),
    ("PASSWORD_CONTEXT_WORDS", "password_context_words", "authentication/password-policy"),
    ("PASSWORD_HIBP_ENABLED", "password_hibp_enabled", "authentication/password-policy"),
    ("PASSWORD_HISTORY_COUNT", "password_history_count", "authentication/password-policy"),
    ("PASSWORD_MAX_AGE_DAYS", "password_max_age_days", "authentication/password-policy"),
    ("PASSWORD_MAX_LENGTH", "password_max_length", "authentication/password-policy"),
    ("PASSWORD_MIN_LENGTH", "password_min_length", "authentication/password-policy"),
    ("PASSWORD_POLICY_ENABLED", "password_policy_enabled", "authentication/password-policy"),
    ("PASSWORD_POLICY_PROFILE", "password_policy_profile", "authentication/password-policy"),
    ("PASSWORD_REQUIRE_DIGIT", "password_require_digit", "authentication/password-policy"),
    ("PASSWORD_REQUIRE_LOWERCASE", "password_require_lowercase", "authentication/password-policy"),
    ("PASSWORD_REQUIRE_SPECIAL", "password_require_special", "authentication/password-policy"),
    ("PASSWORD_REQUIRE_UPPERCASE", "password_require_uppercase", "authentication/password-policy"),
    ("PKI_ADMIN_DNS", "pki_admin_dns", "authentication/pki"),
    ("PKI_CA_CERT_PATH", "pki_ca_cert_path", "authentication/pki"),
    ("PKI_CERT_DN_HEADER", "pki_cert_dn_header", "authentication/pki"),
    ("PKI_CERT_HEADER", "pki_cert_header", "authentication/pki"),
    ("PKI_CRL_CACHE_SECONDS", "pki_crl_cache_seconds", "authentication/pki"),
    ("PKI_ENABLED", "pki_enabled", "authentication/pki"),
    ("PKI_OCSP_TIMEOUT_SECONDS", "pki_ocsp_timeout_seconds", "authentication/pki"),
    ("PKI_REVOCATION_SOFT_FAIL", "pki_revocation_soft_fail", "authentication/pki"),
    ("PKI_TRUSTED_PROXIES", "pki_trusted_proxies", "authentication/pki"),
    ("PKI_VERIFY_REVOCATION", "pki_verify_revocation", "authentication/pki"),
    ("PROXY_ALLOWED_DOMAINS", "proxy_allowed_domains", "authentication/proxy"),
    ("PROXY_EMAIL_HEADER", "proxy_email_header", "authentication/proxy"),
    ("PROXY_ENABLED", "proxy_enabled", "authentication/proxy"),
    ("PROXY_GROUPS_HEADER", "proxy_groups_header", "authentication/proxy"),
    ("PROXY_GROUPS_SEPARATOR", "proxy_groups_separator", "authentication/proxy"),
    ("PROXY_JIT_PROVISIONING", "proxy_jit_provisioning", "authentication/proxy"),
    ("PROXY_NAME_HEADER", "proxy_name_header", "authentication/proxy"),
    ("PROXY_ROLE_HEADER", "proxy_role_header", "authentication/proxy"),
    ("PROXY_SHARED_SECRET", "proxy_shared_secret", "authentication/proxy"),
    ("PROXY_TRUSTED_PROXIES", "proxy_trusted_proxies", "authentication/proxy"),
    ("SAML_ADMIN_GROUP", "saml_admin_group", "authentication/saml"),
    ("SAML_ALLOWED_GROUPS", "saml_allowed_groups", "authentication/saml"),
    ("SAML_BLOCKED_GROUPS", "saml_blocked_groups", "authentication/saml"),
    ("SAML_EMAIL_ATTRIBUTE", "saml_email_attribute", "authentication/saml"),
    ("SAML_ENABLED", "saml_enabled", "authentication/saml"),
    ("SAML_GROUPS_ATTRIBUTE", "saml_groups_attribute", "authentication/saml"),
    ("SAML_IDP_ENTITY_ID", "saml_idp_entity_id", "authentication/saml"),
    ("SAML_IDP_SLO_URL", "saml_idp_slo_url", "authentication/saml"),
    ("SAML_IDP_SSO_URL", "saml_idp_sso_url", "authentication/saml"),
    ("SAML_IDP_X509_CERT", "saml_idp_x509_cert", "authentication/saml"),
    ("SAML_NAME_ATTRIBUTE", "saml_name_attribute", "authentication/saml"),
    ("SAML_SIGN_AUTHN_REQUESTS", "saml_sign_authn_requests", "authentication/saml"),
    ("SAML_SP_ACS_URL", "saml_sp_acs_url", "authentication/saml"),
    ("SAML_SP_ENTITY_ID", "saml_sp_entity_id", "authentication/saml"),
    ("SAML_SP_PRIVATE_KEY", "saml_sp_private_key", "authentication/saml"),
    ("SAML_SP_SLS_URL", "saml_sp_sls_url", "authentication/saml"),
    ("SAML_SP_X509_CERT", "saml_sp_x509_cert", "authentication/saml"),
    ("SAML_WANT_ASSERTIONS_SIGNED", "saml_want_assertions_signed", "authentication/saml"),
    ("SAML_WANT_MESSAGES_SIGNED", "saml_want_messages_signed", "authentication/saml"),
    ("CONCURRENT_SESSION_POLICY", "concurrent_session_policy", "authentication/session"),
    (
        "JWT_ACCESS_TOKEN_EXPIRE_MINUTES",
        "jwt_access_token_expire_minutes",
        "authentication/session",
    ),
    ("JWT_REFRESH_TOKEN_EXPIRE_DAYS", "jwt_refresh_token_expire_days", "authentication/session"),
    ("MAX_CONCURRENT_SESSIONS", "max_concurrent_sessions", "authentication/session"),
    (
        "SESSION_ABSOLUTE_TIMEOUT_MINUTES",
        "session_absolute_timeout_minutes",
        "authentication/session",
    ),
    ("SESSION_IDLE_TIMEOUT_MINUTES", "session_idle_timeout_minutes", "authentication/session"),
)

#: (env name, ``system_settings`` key, page)
_SYSTEM_SETTINGS: tuple[tuple[str, str | None, str], ...] = (
    ("AUDIT_LOG_RETENTION_DAYS", "audit.log_retention_days", "audit-log"),
    (
        "EXTERNAL_SESSION_ABSOLUTE_TIMEOUT_ENFORCED",
        "auth.external_session_absolute_timeout_enforced",
        "authentication/session",
    ),
    ("DERIVED_CACHE_RETENTION_DAYS", "cache.derived_retention_days", "cache"),
    ("ABUSE_CONTACT_EMAIL", "legal.abuse_contact_email", "legal"),
    ("SEARCH_COMBINATION_TECHNIQUE", "search.combination_technique", "search"),
    ("SEARCH_COMBINATION_WEIGHTS", "search.combination_weights", "search"),
    ("SEARCH_FUSION_STRATEGY", "search.fusion_strategy", "search"),
    ("SEARCH_HYBRID_MIN_SCORE", "search.hybrid_min_score", "search"),
    ("SEARCH_NORMALIZATION_TECHNIQUE", "search.normalization_technique", "search"),
    ("SEARCH_RRF_RANK_CONSTANT", "search.rrf_rank_constant", "search"),
    ("SEARCH_RRF_WINDOW_SIZE", "search.rrf_window_size", "search"),
    ("SEARCH_SEMANTIC_HIGH_CONFIDENCE", "search.semantic_high_confidence", "search"),
    ("SEARCH_SEMANTIC_SUPPRESS_RATIO", "search.semantic_suppress_ratio", "search"),
    ("YOUTUBE_DOWNLOAD_RATE_LIMIT", "youtube.download_rate_limit", "task-health/youtube-policy"),
    (
        "YOUTUBE_PLAYLIST_STAGGER_ENABLED",
        "youtube.playlist_stagger_enabled",
        "task-health/youtube-policy",
    ),
    (
        "YOUTUBE_PLAYLIST_STAGGER_INCREMENT",
        "youtube.playlist_stagger_increment",
        "task-health/youtube-policy",
    ),
    (
        "YOUTUBE_PLAYLIST_STAGGER_MAX_SECONDS",
        "youtube.playlist_stagger_max_seconds",
        "task-health/youtube-policy",
    ),
    (
        "YOUTUBE_PLAYLIST_STAGGER_MIN_SECONDS",
        "youtube.playlist_stagger_min_seconds",
        "task-health/youtube-policy",
    ),
    (
        "YOUTUBE_PRE_DOWNLOAD_JITTER_ENABLED",
        "youtube.pre_download_jitter_enabled",
        "task-health/youtube-policy",
    ),
    (
        "YOUTUBE_PRE_DOWNLOAD_JITTER_MAX_SECONDS",
        "youtube.pre_download_jitter_max_seconds",
        "task-health/youtube-policy",
    ),
    (
        "YOUTUBE_PRE_DOWNLOAD_JITTER_MIN_SECONDS",
        "youtube.pre_download_jitter_min_seconds",
        "task-health/youtube-policy",
    ),
    ("ACCOUNT_EXPIRATION_ENABLED", "accounts.expiration_enabled", "users/account-status"),
    ("ACCOUNT_INACTIVE_DAYS", "accounts.inactive_days", "users/account-status"),
)

#: (env name, ``email_notification_config`` column, page)
_AUTH_MAIL: tuple[tuple[str, str | None, str], ...] = (
    ("SMTP_FROM", "from_address", "authentication/mail"),
    ("SMTP_HOST", "smtp_host", "authentication/mail"),
    ("SMTP_PASSWORD", "encrypted_smtp_password", "authentication/mail"),
    ("SMTP_PORT", "smtp_port", "authentication/mail"),
    ("SMTP_USER", "smtp_username", "authentication/mail"),
    ("SMTP_USE_TLS", "smtp_use_tls", "authentication/mail"),
)

#: (env name, no key, page)
_NO_STORE: tuple[tuple[str, str | None, str], ...] = (
    ("ASR_PROVIDER", None, "asr-providers"),
    ("ASSEMBLYAI_API_KEY", None, "asr-providers"),
    ("ASSEMBLYAI_MODEL", None, "asr-providers"),
    ("AWS_ASR_MODEL", None, "asr-providers"),
    ("AWS_TRANSCRIBE_BUCKET", None, "asr-providers"),
    ("AWS_TRANSCRIBE_BUCKET_OWNER", None, "asr-providers"),
    ("AZURE_ASR_MODEL", None, "asr-providers"),
    ("AZURE_SPEECH_KEY", None, "asr-providers"),
    ("AZURE_SPEECH_REGION", None, "asr-providers"),
    ("DEEPGRAM_API_KEY", None, "asr-providers"),
    ("DEEPGRAM_MODEL", None, "asr-providers"),
    ("GLADIA_API_BASE_URL", None, "asr-providers"),
    ("GLADIA_API_KEY", None, "asr-providers"),
    ("GLADIA_MODEL", None, "asr-providers"),
    ("GOOGLE_ASR_MODEL", None, "asr-providers"),
    ("GOOGLE_CLOUD_CREDENTIALS", None, "asr-providers"),
    ("OPENAI_ASR_MODEL", None, "asr-providers"),
    ("PYANNOTE_API_KEY", None, "asr-providers"),
    ("PYANNOTE_MODEL", None, "asr-providers"),
    ("SPEECHMATICS_API_KEY", None, "asr-providers"),
    ("SPEECHMATICS_MODEL", None, "asr-providers"),
    ("ANTHROPIC_API_KEY", None, "llm"),
    ("ANTHROPIC_BASE_URL", None, "llm"),
    ("ANTHROPIC_MODEL_NAME", None, "llm"),
    ("BEDROCK_MODEL_NAME", None, "llm"),
    ("BEDROCK_REGION", None, "llm"),
    ("GEMINI_API_KEY", None, "llm"),
    ("GEMINI_BASE_URL", None, "llm"),
    ("GEMINI_MODEL_NAME", None, "llm"),
    ("GROQ_API_KEY", None, "llm"),
    ("GROQ_BASE_URL", None, "llm"),
    ("GROQ_MODEL_NAME", None, "llm"),
    ("LLM_PROVIDER", None, "llm"),
    ("OLLAMA_BASE_URL", None, "llm"),
    ("OLLAMA_MODEL_NAME", None, "llm"),
    ("OPENAI_API_KEY", None, "llm"),
    ("OPENAI_BASE_URL", None, "llm"),
    ("OPENAI_MODEL_NAME", None, "llm"),
    ("OPENROUTER_API_KEY", None, "llm"),
    ("OPENROUTER_BASE_URL", None, "llm"),
    ("OPENROUTER_HTTP_REFERER", None, "llm"),
    ("OPENROUTER_MODEL_NAME", None, "llm"),
    ("TINFOIL_API_KEY", None, "llm"),
    ("TINFOIL_BASE_URL", None, "llm"),
    ("TINFOIL_MODEL_NAME", None, "llm"),
    ("VERTEX_MODEL_NAME", None, "llm"),
    ("VERTEX_PROJECT_ID", None, "llm"),
    ("VERTEX_REGION", None, "llm"),
    ("VLLM_API_KEY", None, "llm"),
    ("VLLM_BASE_URL", None, "llm"),
    ("VLLM_MODEL_NAME", None, "llm"),
)


def _build() -> dict[str, SettingSpec]:
    tables = (
        (SettingStore.AUTH_CONFIG, _AUTH_CONFIG),
        (SettingStore.SYSTEM_SETTINGS, _SYSTEM_SETTINGS),
        (SettingStore.AUTH_MAIL, _AUTH_MAIL),
        (SettingStore.NONE, _NO_STORE),
    )
    built: dict[str, SettingSpec] = {}
    for store, rows in tables:
        for env_name, key, page in rows:
            if env_name in built:
                raise ValueError(f"{env_name} is registered twice")
            built[env_name] = SettingSpec(env_name, store, key, page, env_name in SENSITIVE_NAMES)
    return built


#: Every registry entry, by environment variable name.
REGISTRY: dict[str, SettingSpec] = _build()
