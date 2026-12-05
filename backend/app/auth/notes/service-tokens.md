# Service tokens (issue #1393)

Machine-to-machine credentials: a super_admin creates a **service account** (`user.auth_type =
'service'`) and issues it `otst_<uuid hex>_<secret>` bearer tokens. Design and rationale:
`docs/design/1393_service_tokens_plan.md`. User docs: `docs-site/docs/authentication/service-tokens.md`.

## Where things live

| Concern | Home |
|---|---|
| Wire format, digest, constant-time compare (pure) | `auth/service_token_format.py`, `auth/bearer_secret.py` (SCIM shares it) |
| "A service account never becomes a person" predicates | `auth/service_accounts.py` |
| Verify, issue, rotate, revoke (no FastAPI) | `services/service_token_service.py` |
| SQL, each query naming its index | `services/service_token_queries.py` |
| The resolver: 401 -> 429 rate -> 403 scope -> 429 in-flight | `api/endpoints/auth/service_token_auth.py` |
| Opening a route (aliases) | `api/service_scopes.py` + one row in `tests/fixtures/service_token_routes.py` |
| Admin API (super_admin) | `api/endpoints/admin_service_accounts.py` |
| Scope set, CHECK bodies | `core/service_scopes.py`, `core/auth_types.py`, `models/service_token.py` |

## Rules

- **Closed by default.** `get_current_user` passes `SecurityScopes.scopes` to the resolver, which
  refuses an empty list. A route is open only when EVERY auth path declares the same
  `Security(..., scopes=[...])`; `tests/unit/test_service_token_scope_declarations.py` fails when
  a route and the table disagree or only some paths were converted.
- **Three short-circuits before the external-verifier seam:** `get_current_user` (header only;
  a cookie-borne `otst_` value is a 401), `get_optional_current_user` (anonymous), the WebSocket
  handshake (4003). A cloud verifier must never receive the secret.
- **No session, ever:** `_load_token_user` refuses a JWT naming a service account,
  `create_refresh_token` refuses to mint a new session for one, login completion refuses too.
- **Guards** (409 `service_account_not_editable`): admin link-identity, external-email, MFA
  reset, password reset, role, `PUT /users/{uuid}` beyond `full_name`/`is_active`, collection and
  tag shares, group membership. Excluded from directory search and SCIM; mail to `.invalid` is
  skipped in `EmailService._send_email`; `get_file_by_uuid_with_permission` and
  `trash_access.get_trashed_file` give a service account only its own files.
- **Lifecycle gates:** the banner and forced-password-change gates exempt service accounts
  inside the gate predicates; inactive, approval and expiry still apply.
- Never log a token. `core/logging_config.ServiceTokenRedactionFilter` masks one anyway.
- The future Rust media service must NOT authenticate with service tokens: a token is one
  owner's identity, the internal hop is not (v0.8.0 governance plan, section 6.1).
