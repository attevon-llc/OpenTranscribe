---
title: "SCIM provisioning"
description: "SCIM provisioning"
---

Part of [Authentication Overview](./overview.md).

## SCIM 2.0 provisioning

For deployments that want their IdP to create, update and deactivate accounts directly (rather
than relying on JIT provisioning at login), OpenTranscribe exposes a SCIM 2.0 (RFC 7643/7644)
endpoint at **`/scim/v2`** — mounted at the application root, not under `/api`, because RFC 7644
§3.1 fixes the base path and every connector appends `/Users` / `/Groups` to it itself.

Authentication is a bearer token (`scim_token`, hashed at rest) issued and revoked by a
super_admin at **Settings → Authentication → SCIM provisioning** (`/api/admin/scim-tokens`). A SCIM connector
cannot create or touch a `super_admin`, and cannot write a role; group membership it creates is
tagged `source='scim'`, which is shielded from directory-sync reconciliation and vice versa.

### Service tokens for API clients

SCIM tokens provision accounts. A program that needs to *use* the API (upload media, read
transcripts, delete them) authenticates instead with a scoped, expiring, revocable **service
token** that belongs to a non-person service account. See
[Service tokens for API clients](./service-tokens.md).

### Filter support

Only `<attribute> eq "<value>"` is implemented (`userName` or `externalId` for `/Users`,
`displayName` for `/Groups`); any other filter is refused with `400 invalidFilter`.

### Rate limiting

`/scim/v2` carries no per-IP rate limit: the bearer token is 256 random bits and a directory sync
legitimately bursts from a few egress IPs.

### Soft-disable semantics

Both `PATCH .../Users/{id}` with `active: false` and `DELETE .../Users/{id}` **disable the
account and revoke its sessions** — neither one deletes it. `DELETE` is a soft-disable, not a
hard delete: a connector dropping someone from its assignment scope (removed from an Okta app
group, for example) must not erase their transcripts, only their access. Re-adding the same
identity to the connector's scope re-enables the same account rather than minting a duplicate.

See `backend/app/auth/CLAUDE.md` for the exact `PATCH` surface that is supported — it is a
closed, explicitly documented list; an unsupported path is `400 invalidPath`, never a silent
200 for a change that did not happen.

### SCIM Provisioning

The **SCIM** tab manages the bearer tokens that authenticate an identity provider's SCIM 2.0
push provisioning against `/scim/v2` — this is the only place tokens are created, viewed, or
revoked. See [SCIM 2.0 provisioning](./scim.md) for the
protocol-level detail.

| Field | Description |
|-------|--------------|
| **Name** | A label to tell tokens apart (e.g. "Okta production") |
| **Expires** | Optional expiry date; leave blank for a token that never expires |
| **Status** | Active or Revoked |
| **Last used** | Timestamp of the most recent SCIM request authenticated with this token |

Click **Add Token** to create one. The plaintext token is shown exactly once, immediately after
creation — only its SHA-256 digest is stored, so if it's lost there is no way to retrieve it,
only to revoke it and create a replacement.

**Rotating a token** means creating a new one, updating the directory's SCIM connector to use
it, and then revoking the old one — there is no in-place "regenerate" that keeps the same token
row. Revocation is one-way and immediate: every SCIM request bearing that token is refused from
that point on.

A SCIM connector authenticated this way can create, update, and deactivate user accounts, but it
can never create or modify a `super_admin`, and it can never write a role directly — group
membership it creates is tagged `source='scim'`, kept separate from LDAP/OIDC directory-sync
reconciliation. Deactivating a user (`active: false` or `DELETE`) disables the account and
revokes its sessions without deleting it or its transcripts.
