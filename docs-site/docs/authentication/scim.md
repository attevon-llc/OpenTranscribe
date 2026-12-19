---
title: "SCIM provisioning"
description: "Let your identity provider create, update and deactivate OpenTranscribe accounts over SCIM 2.0."
---

![/settings > Authentication > SCIM: Token panel](/img/screenshots/auth/auth-scim.png)

Part of [Authentication Overview](./overview.md).

SCIM 2.0 (RFC 7643 and RFC 7644) lets your identity provider create, update and deactivate
accounts and groups directly, instead of waiting for each person's first login (JIT
provisioning). Use it when you want offboarding in the directory to take effect in
OpenTranscribe without anyone signing in.

## Endpoint and credential

- **Base URL:** `/scim/v2` on your site address. It is mounted at the application root, not
  under `/api`, because RFC 7644 fixes the base path and every connector appends `/Users` or
  `/Groups` to it.
- **Credential:** a bearer token. Only its SHA-256 digest is stored.
- **Errors** are SCIM Error resources, not the `{"detail": ...}` body the rest of the API uses, so a
  connector log shows a SCIM `scimType` instead of a bare status code.

## Create and rotate a token

A super admin manages tokens at **Settings → Authentication → SCIM provisioning**. This is
the only place tokens are created, viewed or revoked.

| Field | Meaning |
|---|---|
| **Name** | A label to tell tokens apart, for example "Okta production" |
| **Expires** | Optional expiry date; blank means the token never expires |
| **Status** | Active or Revoked |
| **Last used** | When a SCIM request last authenticated with this token |

Choose **Add token**. The plaintext token is shown once, right after creation. If it is lost,
revoke it and create another.

To rotate, create a new token, put it in the connector, then revoke the old one. There is no
in-place regenerate. Revocation is immediate and final: every request bearing that token is
refused from then on.

## What a connector can and cannot do

- It cannot create or modify a `super_admin`.
- It cannot write a role. Roles come from group mappings (see [Groups](./groups.md)).
- Group membership it creates is tagged `source='scim'`. Directory-sync reconciliation
  (LDAP, OIDC) leaves those memberships alone, and SCIM leaves directory-sync's alone.
- Account writes go through the same service as the admin screens, so a change that revokes
  access also revokes sessions.

### Deactivation is a soft disable

`PATCH .../Users/{id}` with `active: false` and `DELETE .../Users/{id}` both **disable the
account and revoke its sessions**. Neither deletes it. A connector that drops someone from its
assignment scope, for example removing a person from an Okta app group, must not erase their
transcripts, only their access. Adding the same identity back to the scope re-enables the same
account rather than creating a duplicate.

### Filters and patch paths

Only `<attribute> eq "<value>"` is implemented: `userName` or `externalId` for `/Users`,
`displayName` for `/Groups`. Any other filter is refused with `400 invalidFilter`, because a
partial filter implementation returns wrong answers that a client then acts on.

The supported `PATCH` paths are a closed list defined in
`backend/app/api/endpoints/scim/patch_ops.py`. An unsupported path is `400 invalidPath`, never a
200 for a change that did not happen.

## Rate limiting

`/scim/v2` has no per-IP rate limit. The token carries 256 random bits, and a directory sync
legitimately sends hundreds of requests in a burst from a few egress addresses; a per-IP limit
would throttle the whole tenant.

## SCIM tokens and service tokens

SCIM tokens provision accounts. A program that needs to use the API (upload media, read or
delete transcripts) uses a scoped, expiring **service token** that belongs to a non-person
service account instead. See [Service tokens for API clients](./service-tokens.md).
