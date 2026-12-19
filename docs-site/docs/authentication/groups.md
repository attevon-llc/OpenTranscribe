---
sidebar_label: IdP group mapping
---

# IdP group mapping

Both directory paths carry the caller's full group list: `memberOf` for LDAP, the configured
roles claim for OIDC. A **group mapping** binds one claim value to an in-app group, to a role
grant, or to both.

:::note[Admin panel covers LDAP and OIDC]
Settings → Authentication → **Group mappings** (`GroupMappingSettings`) lets a super_admin
create, edit, delete and dry-run-test LDAP and OIDC mappings without touching the API. It offers
only `ldap`/`oidc` as the source, so a **`proxy`-sourced mapping still has to be created through
the API** below — everything else on this page (the login-time and sweep-time application, the
role cap, the manual-membership protection) is live regardless of how a row was created.
:::

## What a mapping is

![/settings > Authentication > Group mappings: An LDAP and an OIDC mapping, test dialog](/img/screenshots/auth/auth-group-mappings.png)

| Field | Meaning |
|---|---|
| `source` | `ldap`, `oidc` or `proxy` — which directory's/assertion's claims this mapping matches |
| `claim_value` | The group DN or role/group name the provider asserts (max 1024 chars) |
| `group_uuid` | An existing in-app `UserGroup` to place the user in (optional) |
| `grants_role` | `user` or `admin` (optional) |
| `description` | Free text (optional) |

A mapping must grant *something* — a group, a role, or both. That is checked in the Pydantic
schema, in the service, and by a database CHECK constraint, because each layer is reachable
without the others.

### `super_admin` is unreachable from any identity provider

`grants_role` is capped at `admin`. This is enforced three times over: a regex on the wire
contract, `assert_grantable_role()` before anything is persisted, and the
`ck_group_mapping_role_capped` CHECK constraint on the table.

A `super_admin` account is also **never demoted** by directory reconciliation, in either
direction. It is the break-glass account for the directory that might be the thing that is
broken.

### Claim comparison

- **LDAP** distinguished names are compared **case-insensitively**, and a partial unique index
  (`uq_group_mapping_ldap_claim_ci`) keeps the table from holding two mappings that differ only
  in case.
- **OIDC and proxy** role/group strings are opaque, case-sensitive identifiers and are compared
  verbatim. Folding them would silently merge `Legal` and `legal`.

## How mappings are applied

One implementation, two callers — there is deliberately no second copy, because a login-only
version would never revoke and a sweep-only version would leave a freshly-promoted user waiting
a day for their groups.

| Caller | When | Sources |
|---|---|---|
| Login | Every LDAP, OIDC and trusted-header (proxy) sign-in | `ldap`, `oidc`, `proxy` |
| [Directory sync](./ldap#directory-sync-and-deprovisioning) | On the configured schedule | `ldap` only |

A proxy sign-in only reconciles membership when the proxy actually forwards a groups header
(`PROXY_GROUPS_HEADER`) — an **absent** header means "I do not manage your groups" and skips
reconciliation entirely, while an **empty** one reconciles to empty. See
[Trusted-header setup](./proxy).

For each pass:

1. Resolve the user's asserted claim list against the mappings for that source.
2. **Add** membership in every mapped group the user is not already in, marked
   `source = <directory>`.
3. **Remove** every directory-sourced membership whose group is no longer in the resolved set —
   including when the mapping itself was deleted.
4. Apply the role: promote to `admin` if any matched mapping grants it (OR-ed with the legacy
   `ldap_admin_users` / `ldap_admin_groups` / `oidc_admin_role` signal), demote `admin` → `user`
   if nothing does.

**A privilege change revokes that user's sessions** and is audited as an `ADMIN_ROLE_CHANGE`
whose actor is the directory (`idp_login` or `directory_sync`) rather than a person.

### Hand-added memberships are untouchable

Only rows whose `source` is a directory are ever removed. A `manual` membership survives every
pass, is never removed, and is never converted — a mapping that would duplicate one leaves it
manual. If an admin put someone in a group by hand, that decision outlives the directory.

### OIDC is login-time only

There is no provider-neutral "list all users" primitive for OIDC, so there is no periodic OIDC
sweep. An OIDC user's groups and role are reconciled when they sign in. LDAP gets both.

## API

All routes are `super_admin`, under `/api/admin/group-mappings`: `GET` (optional `?source=`), `POST`,
`PUT /{uuid}` (all fields optional), `DELETE /{uuid}` and `POST /test`. Request and response shapes
are in the OpenAPI contract at `/docs`. A `proxy`-sourced mapping must be created this way, for
example `{"source": "oidc", "claim_value": "opentranscribe-admins", "grants_role": "admin"}`.

### Testing a mapping before you rely on it

`POST /api/admin/group-mappings/test` dry-runs a resolution and writes nothing. Send either
`{"source": "oidc", "claim_values": [...]}` (both sources) or `{"source": "ldap", "username": "john.doe"}`
(a real directory account, **LDAP only**: an OIDC provider asserts groups inside a token issued to
that user, so paste the values it emits). The response carries `matched_claims`, `unmatched_claims`
(usually a typo or a case-sensitivity difference), the resolved `groups`, `grants_role`,
`legacy_admin` and the combined `effective_role`.

## Related

- [Authentication overview → Privilege tiers](./overview#privilege-tiers)
- [LDAP setup](./ldap)
- [OIDC setup](./oidc)
- [Trusted-header (reverse proxy) setup](./proxy)
