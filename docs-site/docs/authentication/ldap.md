---
sidebar_label: LDAP / Active Directory
---

# LDAP / Active Directory

OpenTranscribe authenticates against LDAP or Active Directory alongside its other identity
sources. A directory account is created on first successful login with `auth_type='ldap'`.

Configure it at **Settings → Authentication → LDAP/AD** (super_admin). Values are stored in the
`auth_config` table with the bind password encrypted (AES-256-GCM) and take effect without a
restart; the `LDAP_*` environment variables remain a bootstrap seed and fallback.

## Configuration reference

| Field | Config key | Environment variable | Default |
|---|---|---|---|
| Enabled | `ldap_enabled` | `LDAP_ENABLED` | `false` |
| Server | `ldap_server` | `LDAP_SERVER` | — (`ldaps://ad.example.com`) |
| Port | `ldap_port` | `LDAP_PORT` | `636` |
| Use SSL (LDAPS) | `ldap_use_ssl` | `LDAP_USE_SSL` | `true` |
| Use StartTLS | `ldap_use_tls` | `LDAP_USE_TLS` | `false` |
| CA certificate file | `ldap_ca_cert_file` | `LDAP_CA_CERT_FILE` | — |
| TLS server name | `ldap_tls_server_name` | `LDAP_TLS_SERVER_NAME` | — |
| Skip certificate verification *(insecure)* | `ldap_tls_skip_verify` | `LDAP_TLS_SKIP_VERIFY` | `false` |
| Bind DN | `ldap_bind_dn` | `LDAP_BIND_DN` | — |
| Bind password *(sensitive)* | `ldap_bind_password` | `LDAP_BIND_PASSWORD` | — |
| Search base | `ldap_search_base` | `LDAP_SEARCH_BASE` | — |
| Username attribute | `ldap_username_attr` | `LDAP_USERNAME_ATTR` | `sAMAccountName` |
| Email attribute | `ldap_email_attr` | `LDAP_EMAIL_ATTR` | `mail` |
| Name attribute | `ldap_name_attr` | `LDAP_NAME_ATTR` | `cn` |
| User search filter | `ldap_user_search_filter` | `LDAP_USER_SEARCH_FILTER` | `({username_attr}={username})` |
| Timeout (s) | `ldap_timeout` | `LDAP_TIMEOUT` | `10` |
| Admin usernames | `ldap_admin_users` | `LDAP_ADMIN_USERS` | — |
| Admin groups | `ldap_admin_groups` | `LDAP_ADMIN_GROUPS` | — |
| Required user groups | `ldap_user_groups` | `LDAP_USER_GROUPS` | — |
| Recursive group lookup | `ldap_recursive_groups` | `LDAP_RECURSIVE_GROUPS` | `false` |
| Group attribute | `ldap_group_attr` | `LDAP_GROUP_ATTR` | `memberOf` |

`{username_attr}` in the filter is replaced with `ldap_username_attr`, so the filter stays
correct across directory types:

| Directory | `ldap_username_attr` | Resulting filter |
|---|---|---|
| Active Directory | `sAMAccountName` | `(sAMAccountName={username})` |
| OpenLDAP | `uid` | `(uid={username})` |
| Custom | `employeeId` | `(employeeId={username})` |

Use **Test Connection** before saving.

## Admission control and privilege

Two separate questions, two separate settings:

- **`ldap_user_groups`** (`LDAP_USER_GROUPS`) — a **semicolon-separated** list of group DNs (a DN
  itself contains commas, so `,` cannot delimit entries). When set, a user must be a
  member of at least one of them to sign in at all. Empty means "admit everyone the directory
  authenticates". With `ldap_recursive_groups` on, nested-group membership counts too.
- **`ldap_admin_users`** (`LDAP_ADMIN_USERS`, comma-separated usernames) / **`ldap_admin_groups`**
  (`LDAP_ADMIN_GROUPS`, semicolon-separated group DNs, like `ldap_user_groups`) — who becomes
  `admin`.

Group DNs are compared case-insensitively, which is what LDAP itself does.

`require_account_approval` (Authentication → Local Auth) applies here too: with it on, a
directory user provisioned for the first time lands `approval_status = pending` and needs an
administrator to release them from the queue.

Beyond those, [IdP group mapping](./groups) turns any directory group into an in-app group
and/or a role grant, applied at login *and* on the directory-sync sweep. An identity provider
can grant at most `admin`; `super_admin` is local-only.

## Login inputs

Users can sign in with either their directory username or their email address; the login form
is the same one local accounts use, which is why turning off `local_enabled` does not hide it.

```bash
# Directory username
curl -X POST https://yourdomain.com/api/auth/token \
  -d "username=john.doe&password=<directory-password>"

# Email address
curl -X POST https://yourdomain.com/api/auth/token \
  -d "username=john.doe@example.com&password=<directory-password>"
```

Account lockout is keyed on a **canonical identifier per account**, so a user reachable by both
spellings has one lockout budget rather than two.

## Directory accounts never have a local password

`auth_type='ldap'` is in the "no local fallback" set, and `allow_local_fallback` does **not**
override it — the flag is rejected at write time for LDAP accounts. There is exactly one
implementation of that rule, used by every authentication path.

Consequently LDAP users cannot change their password in OpenTranscribe; that happens in the
directory. The admin password-reset endpoint will not plant a hash on a directory account either.

## Account linking

When a directory login finds no account by `ldap_uid` but *does* find one by email address,
that link is only made when the directory asserts the address is verified, and **never** for a
`super_admin`. A refusal fails the login with the same generic error as a bad credential and is
audited with `error_code ACCOUNT_LINK_REFUSED`. See
[Account linking](./overview#account-linking) for the operator remedy.

To join a directory identity to an existing account, an administrator links it explicitly with
the link-identity action (`PUT /api/admin/users/{user_uuid}/link-identity`). A local account
linked this way becomes an LDAP account at its next directory login, and its local password is
removed at that moment.

## Directory sync and deprovisioning

A periodic sweep probes every active `auth_type='ldap'` account against the directory:

- **Present** → reconcile [group mappings](./groups) and role.
- **Absent / disabled / no longer in a required group** → set `is_active = false` **and revoke
  every session**. Revocation is the half that actually closes the hole; disabling alone would
  leave the refresh token rotating.

Four rules shape it:

1. **Fail closed on ambiguity, not on error.** "The directory says this user is gone" and "I
   could not ask the directory" are different answers. Only the first one acts; the second
   aborts the pass.
2. **`super_admin` and `local` accounts are never touched** — the first is the break-glass
   account, the second has no upstream identity.
3. **Disable, never delete.**
4. **Bounded and opt-in.**

### Settings

There are **no directory-sync environment variables** — all of it is `SystemSettings`,
configurable in the admin panel's Directory sync tab (`Settings → Authentication →
Directory sync`; `GET/PUT /admin/directory-sync`, `/status`, `POST /run`). The sweep reads six
`SystemSettings` rows; the directory connection itself reuses the LDAP auth config above.

| Key | Default | Meaning |
|---|---|---|
| `directory_sync.enabled` | `false` | Master switch |
| `directory_sync.schedule` | `0 4 * * *` | Cron (UTC), daily at 04:00 — after backups |
| `directory_sync.dry_run` | `true` | Report what *would* be disabled, change nothing |
| `directory_sync.max_disables_per_run` | `10` | Blast radius per pass |
| `directory_sync.last_run_at` | — | Written by the scheduler |
| `directory_sync.last_result` | — | JSON report of the last pass |

The defaults are deliberately timid: **an operator has to opt in twice**, once to run the sweep
and once to let it act. A directory that answers "gone" for everybody — wrong search base,
wrong group DN — is indistinguishable from mass offboarding, and `max_disables_per_run` is what
stops one bad configuration from disabling the deployment in a single pass. Group-membership
changes are *not* counted against that cap: it bounds deactivation, and a membership change is
recoverable by re-adding the row.

Celery beat runs `directory.sync_check_schedule` every 15 minutes on the CPU queue; when the
cron is due it dispatches `directory.sync_run`. Changing the schedule needs no beat restart.
A Redis lock prevents overlapping passes.

**Recommended rollout**: enable with `dry_run=true`, read `directory_sync.last_result` for a
few days, then set `dry_run=false`.

### Scope

LDAP only. OIDC and PKI have no "list users" primitive without provider-specific admin APIs, so
OIDC group mappings are applied **at login only** — the one genuine capability difference
between the two directory paths.

## Development / testing

```bash
./opentr.sh start dev --with-ldap-test
```

- LDAPS server `localhost:6360` (from the backend: `lldap-test`, port `6360`, **Use SSL** on)
- Plain LDAP `localhost:3890` is for host-side seeding only; the backend refuses plaintext binds
- CA certificate file for the backend: `/etc/opentranscribe/ldap-test-ca.crt` (mounted by the
  overlay; the certificate is verified, never skipped)
- Web UI `http://localhost:17170`
- Admin `admin` / `admin_password`
- Base DN `dc=example,dc=com`

## Security

- **A plain `ldap://` address needs StartTLS.** Transport security is decided from the
  effective connection: a bind that would be unencrypted is refused, and **Test connection** reports a
  mismatch between the server address and the TLS settings. Enable **Use StartTLS** or use an
  `ldaps://` address.
- **Use LDAPS** (port 636, `ldap_use_ssl=true`) or StartTLS in production. Verify with
  `openssl s_client -connect ad-server:636`.
- The directory's TLS certificate is **verified by default**, for LDAPS and StartTLS, on logins,
  directory sync and **Test Connection**. For a private CA, set `ldap_ca_cert_file` to a PEM file
  readable inside the backend container (it replaces the system CA list, so include every CA you
  need). `ldap_server` may be a host name or an IP address; the certificate must list that name
  or address. If you connect by IP address but the certificate lists only a host name, set
  `ldap_tls_server_name` to that name and the certificate is checked against it instead.
  A missing or unreadable CA file refuses the connection. `ldap_tls_skip_verify` turns the check
  off and logs a warning per connection; it lets anyone on the network path impersonate the
  directory, so use it only for testing.
- Use a **read-only** service account for the bind DN.
- Filter values are escaped against LDAP injection (`(`, `)`, `*`, `\`, NUL).
- The bind password is encrypted at rest and **never returned by the API** — a sensitive key
  comes back as `null` with an `is_set` flag, so saving the panel cannot overwrite the stored
  secret with a placeholder.

## Troubleshooting

| Symptom | Check |
|---|---|
| Log: `LDAP service account bind was refused: check the bind DN, its password and the TLS settings` | Server, port, TLS settings and service-account credentials |
| Log: `certificate verify failed` (`unable to get local issuer certificate`, `Hostname mismatch` or `IP address mismatch`) | The directory's certificate is not trusted (set `ldap_ca_cert_file`) or does not list the host name or IP address in `ldap_server` (or the name in `ldap_tls_server_name`) |
| Log: `The LDAP CA certificate file ... cannot be used` | `ldap_ca_cert_file` is missing, unreadable or not PEM; the path is inside the backend container |
| Log: `The LDAP server did not answer within <N> s; bind refused` | The server accepted the connection and then went silent past `ldap_timeout` (default 10 s, 1-300), which bounds the TCP connect and each read; the login is refused instead of hanging |
| Log: `LDAP user not found: <name>` | `ldap_search_base` and `ldap_user_search_filter` |
| Log: `LDAP login refused for <name>: email attribute ... is missing or invalid` | `ldap_email_attr` is populated, with a valid address, for that account |
| User authenticates but is refused | `ldap_user_groups` — they are not in a required group. Turn on `ldap_recursive_groups` if membership is nested |
| Nobody becomes admin | `ldap_admin_users` / `ldap_admin_groups`, or use a [group mapping](./groups) and dry-run it with `POST /api/admin/group-mappings/test` |
| Password change refused | Directory accounts have no local password; change it in AD/LDAP |

## Production checklist

- [ ] LDAPS (or StartTLS) with a valid certificate
- [ ] Read-only bind account
- [ ] Configuration saved through the admin UI, **Test Connection** green
- [ ] `ldap_user_groups` set if the directory should also control *admission*
- [ ] Admin privilege granted through `ldap_admin_groups` or a group mapping, verified with the
      mapping test endpoint
- [ ] Firewall allows outbound LDAP from the backend container
- [ ] Directory sync enabled in dry-run, reviewed, then armed
- [ ] `local_enabled` / `allow_registration` set to match "the directory owns identity" — see
      [the identity-source model](./overview#the-identity-source-model)
