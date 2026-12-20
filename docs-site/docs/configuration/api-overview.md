---
title: API overview
description: "How to call the OpenTranscribe API: where it lives, how to authenticate, how errors, paging and rate limits behave."
---

OpenTranscribe is a JSON API with a web app on top. Everything the app does, it does through
this API, and the API is what an integration should call. This page covers the conventions that
hold across routes. The routes themselves are not listed here: the generated OpenAPI contract is
the one list, so it cannot drift from the code.

## Find the routes

- **Interactive documentation** (Swagger UI at `/api/docs`, ReDoc at `/api/redoc`, schema at
  `/api/openapi.json`) is published by default. A hardened deployment publishes none of the
  three unless `ENABLE_API_DOCS=true`; see [Security hardening](../operations/security-hardening.md).
- **The committed contract** is [`backend/openapi.json`](https://github.com/attevon-llc/OpenTranscribe/blob/master/backend/openapi.json),
  regenerated from the application by `scripts/build/generate-openapi.py` and checked on every commit.
  Use it to generate a client without running a server.
- **Routes the web app does not call** (erasure, maintenance triggers, per-task status) are
  listed on [Operator and integration routes](api-operator-routes.md).

## Where things are mounted

| Surface | Base path |
|---|---|
| The API | `/api` |
| SCIM provisioning ([guide](../authentication/scim.md)) | `/scim/v2`, at the root |
| Health and readiness probes, Prometheus metrics | At the root, outside `/api` |

There is no version in the path. The API changes with the release; the application version is in
the OpenAPI document (`info.version`). Read the release notes before upgrading a client, and
pin your client to the contract of the release you run.

## Authenticate

- **The web app** uses httpOnly cookies. There is no token readable from script. `GET
  /api/auth/session` tells the app whether someone is signed in and answers 200 for anonymous
  callers.
- **A program** uses a [service token](../authentication/service-tokens.md): send
  `Authorization: Bearer <token>`. A token holds scopes, expires and can be revoked. Routes are
  **closed to service tokens by default**; only the routes the contract marks with a scope
  accept one, and a route that is not open answers `403 service_token_route_not_permitted`.
- Sign-in methods (local, LDAP, OIDC, SAML, certificates, trusted proxy) and their MFA step are
  covered in [Authentication](../authentication/overview.md) and
  [Multi-factor authentication](../authentication/mfa.md).

Administration routes need the `admin` or `super_admin` role; the role is checked by the server,
whatever the interface shows.

## Identifiers

Paths and bodies carry UUIDs, never database integers. A file or other object you may not open
answers `404`, not `403`, so a UUID cannot be probed for existence.

## Errors

- Most errors are `{"detail": "<message>"}` or, where a client needs to branch,
  `{"detail": {"code": "<stable_code>", ...}}`. Match on `code`, never on the message.
- A request body or parameter the server cannot accept is `422`, with credentials removed from
  the echoed input.
- A [service token](../authentication/service-tokens.md) failure is `401` or `403` with a
  `service_token_*` code and a `WWW-Authenticate` header on `401`.
- SCIM routes answer with SCIM Error resources instead.
- When the database is overloaded the API answers `503` with `Retry-After`.

## Paging

List routes that can grow without bound use **cursor (keyset) paging**, not page numbers or
offsets. The response carries `next_cursor` and `has_more`. Pass `next_cursor` back as the
`cursor` query parameter for the next page; `next_cursor: null` means the last page. A cursor
is opaque: do not build or edit one. A cursor the server did not issue, or one minted for
another sort order, answers `422` with code `invalid_cursor`.

## Rate limits

Limits are per client address and per window of one minute. The defaults are below; an
operator changes them with the matching `RATE_LIMIT_*` variable
(see the [environment variable reference](./environment-variables.md)), and
`RATE_LIMIT_ENABLED=false` turns them off.

| Group | Default per minute |
|---|---|
| Sign-in and other credential routes | 10 |
| General API | 100 |
| Sign-in method discovery | 60 |
| User directory search | 60 |
| Transcript search | 30 |
| Outbound connection tests (LLM) | 10 |

Over the limit the API answers `429` with `{"detail": ..., "retry_after": ...}`, a `Retry-After`
header in seconds and an `X-RateLimit-Limit` header. Wait for `Retry-After` before retrying.
Service tokens have their own per-token rate and concurrent-job limits
([Service tokens](../authentication/service-tokens.md)). SCIM is deliberately not rate limited.

## WebSocket

Progress and notification events arrive on a WebSocket at `/api/ws`. The handshake refuses an
`Origin` the deployment does not allow. It then authenticates with the sign-in cookie or, with no
cookie, an `authenticate` frame sent as the first message within 10 seconds. A service token
is refused there (close code 4003).
