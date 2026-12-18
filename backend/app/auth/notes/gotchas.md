# Auth gotchas and test setup

Detail moved out of `backend/app/auth/CLAUDE.md`.

## Gotchas

- **`cookies.py`'s `_SECURE` is computed once at import** from `settings.is_hardened` then
  `settings.ALLOW_INSECURE_COOKIES`. A hardened deployment (`ENVIRONMENT` unset or `production`)
  sets `Secure` on every auth cookie, which a browser silently drops over plain HTTP to anything
  but `localhost`/`127.0.0.1`: a LAN-IP login answers 200 with a real token and then holds no
  session, which looks exactly like a wrong password. `ALLOW_INSECURE_COOKIES` (default `false`,
  `core/config.py`) is the one narrow opt-out; enabling it on a hardened deployment logs a warning
  at import. A test needing another combination must `importlib.reload(cookies)` after
  monkeypatching (see `tests/unit/api/test_cookie_secure_flag.py`). Self-signed HTTPS and real reverse
  proxies work under the default: `Secure` needs the `https:` scheme, not a trusted CA.
  `stores/auth.ts:login()` treats a failed `/auth/me` right after a 200 `/auth/login` as this
  failure and reports `auth.error.sessionCookieRejected`; safe to be specific there because the
  password was already verified.
- **Every token carries a `type` claim and every consumer verifies it.** Access, refresh and MFA
  tokens share one key; without the check the MFA half-token (issued BEFORE the second factor) was
  a full session, a complete MFA bypass. Never widen `get_current_user` to accept another type;
  forced enrolment uses the narrow `api/endpoints/auth/mfa_enrollment.py:get_user_for_enrollment`
  (scoped to `/mfa/setup` + `/mfa/verify-setup`, distinguishing `enroll` from `verify` half-tokens).
- **"May this account use a local password?" has one implementation**:
  `auth/utils.py:local_password_allowed`, keyed off `AUTH_TYPES_SUPPORT_LOCAL_FALLBACK` /
  `AUTH_TYPES_NO_LOCAL_FALLBACK`. It existed twice and disagreed (an LDAP account with
  `allow_local_fallback` authenticated against a local hash via the ORM path). The write side is
  guarded in `services/accounts/account_security_service.py`.
- **PKI/OIDC users bypass MFA only when they used their native method.** A local-password
  fallback still triggers MFA (`api/endpoints/auth/login_completion.py`, the `actual_auth_method`
  check). `AUTH_TYPES_SUPPORT_LOCAL_FALLBACK = [pki, oidc]`; LDAP never has a local password.
- **PKI header trust fails closed.** With `PKI_ENABLED` and no `PKI_TRUSTED_PROXIES`, header-sourced
  authentication is refused (and `main.py` refuses to start when hardened). A DN header is trusted
  only from a configured proxy or alongside a validated certificate.
- **`pki_mode` is `header` | `mutual_tls`, and `pki_auth.py` reads it.** The schema once said
  `direct`/`broker`/`hybrid` while the UI said `header`/`mutual_tls`, so every save of the PKI tab
  was rejected. `mutual_tls` refuses a DN-header-only assertion even from a trusted proxy.
  `pki_support_cac` / `pki_support_piv` were deleted; CAC and PIV CN formats are parsed always.
- **The login banner is enforced, not just displayed** (AC-8). `get_current_active_user` refuses
  with `detail.code == "banner_acknowledgment_required"` while `login_banner_enabled` and the user
  has no `banner_acknowledged_at` or theirs predates the last edit of `login_banner_text` (compared
  to that config row's `updated_at`). `BANNER_EXEMPT_PATHS` keeps `/auth/banner`,
  `/auth/banner/acknowledge` and both logout routes reachable. Deliberately not audited per
  request; the acknowledgment is the audit artefact.
- **Secrets never leave the auth-config API.** `config_value` is `None` for a sensitive key and
  `is_set` carries the signal. Never return a placeholder such as `***REDACTED***`: the admin
  panel bound it into the password field and the next Save encrypted it over the real LDAP bind
  password.
- **Optional-auth parity** (⚠️): `get_optional_current_user` must stay in step with
  `get_current_user` on the revocation check (both pass `iat` as `issued_at`;
  `tests/api/test_optional_auth_revocation_epoch.py`) and asks every account-lifecycle gate
  through `lifecycle_gates.admitted_on_optional_auth`, serving a refused account as anonymous
  (never 403/500). `tests/unit/auth/test_optional_auth_lifecycle_gates.py::TestNoGateIsLeftOut` fails
  when a new `_enforce_*` gate lacks a predicate on this path. The WebSocket handshake asks the
  same function and closes with 4003.
- **Registry providers and the `auth_type` CHECK (#866):** see `auth/notes/auth-type-checks.md`.
- **No admin-UI surface:** say so when documenting it. IdP group mappings
  (`GroupMappingSettings.svelte`) offer only `ldap`/`oidc` as the source, so a `proxy`-sourced
  mapping must be created through the API.

## Tests and local IdPs

- **Negative login tests MUST use a nonexistent account**, never a wrong password for
  `admin@example.com`: lockout is progressive per account and poisons the suite.
- Dev relaxes auth limits in `deploy/compose/dev/docker-compose.dev.yml`
  (`RATE_LIMIT_AUTH_PER_MINUTE` 120, `ACCOUNT_LOCKOUT_THRESHOLD` 100, lockout 1 minute,
  `MAX_CONCURRENT_SESSIONS` 1000 = the `le=1000` ceiling in `auth_config.py`; all `DEV_*` tunable in
  `.env`). Prod keeps strict values. Env changes need a container recreate, not `restart-backend`.
  `MAX_CONCURRENT_SESSIONS` sits on the `x-dev-environment` anchor, not `backend` alone, because
  `celery-cpu-worker` runs the nightly `session.cap_sweep`; if the two disagreed the sweep would
  evict dev sessions down to 5.
- Local IdPs: `--with-ldap-test` (LDAPS :6360 with a test CA the backend verifies via
  `ldap_ca_cert_file=/etc/opentranscribe/ldap-test-ca.crt`; plain LDAP :3890 is host-side seeding
  only; UI :17170), `--with-keycloak-test` (:8180), `--with-authentik-test` (:9022), and
  `./opentr.sh start prod --build --with-pki` (mTLS at https://localhost:5182, prod-only; client
  certs under `scripts/ops/pki/test-certs/clients/`). There is no `--with-saml-test` container yet
  (deferred scope).
- Setup docs: `docs-site/docs/authentication/{overview,ldap,oidc,saml,pki,proxy,groups}.md` are
  the one home.
