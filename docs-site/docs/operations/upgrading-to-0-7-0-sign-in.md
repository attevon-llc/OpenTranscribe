---
title: "Upgrading to 0.7.0: sign-in, network and stored secrets"
description: "Upgrading to 0.7.0: sign-in, network and stored secrets"
---

Part of [Upgrading to 0.7.0](./upgrading-to-0-7-0.md).

## Check this if you sign in with LDAP, PKI or a proxy, or use a load balancer

### LDAP certificate verification

**Check this if...** you sign in through LDAP over `ldaps://` or StartTLS.

The directory's TLS certificate is now verified by default. A directory that presents a
private or self-signed certificate stops accepting sign-ins after the upgrade until you tell
OpenTranscribe how to trust it, in Settings, Authentication or in `.env`:

| Setting | `.env` variable | Use it when |
|---|---|---|
| `ldap_ca_cert_file` | `LDAP_CA_CERT_FILE` | The certificate comes from a private CA. Point it at the CA bundle (PEM). |
| `ldap_tls_server_name` | `LDAP_TLS_SERVER_NAME` | You connect by IP address or an alias, but the certificate lists a different name. |
| `ldap_tls_skip_verify` | `LDAP_TLS_SKIP_VERIFY` | Last resort: turns verification off and logs a warning on every connection. |

A value set in the Settings panel wins over the `.env` variable. A setting left empty in the
panel keeps the `.env` value, and saving other LDAP fields no longer clears it.

LDAP referrals are no longer followed. See [LDAP authentication](../authentication/ldap.md)
for the full setting list.

### PKI and trusted-header sign-in

**Check this if...** you use PKI / mTLS sign-in, or header-based sign-in behind your own
authenticating proxy (`PROXY_ENABLED`), and the proxy does not run as a container on the same
Docker network as the backend.

The backend no longer accepts identity headers from its own default gateway, even when
`PKI_TRUSTED_PROXIES` or `PROXY_TRUSTED_PROXIES` covers that address. On Docker the gateway is the
host itself and every client the Docker userland proxy relays to a published port, so a header
sent to the backend port from the host could sign in as any user, an administrator included. After
the upgrade:

- **PKI:** the proxy that verifies client certificates must be a container on the backend's
  network, as the shipped `--with-pki` setup is. PKI has no shared secret, so a PKI proxy on the
  host is refused.
- **Trusted-header sign-in:** a proxy on the host that reaches the published backend port keeps
  working only when `PROXY_SHARED_SECRET` is set; the proxy sends it in
  `X-OpenTranscribe-Proxy-Secret` (see [Proxy authentication](../authentication/proxy.md)).
  Without a secret it is refused.

A refused request is logged by the backend with the words `this container's default gateway`;
sign-in then fails or falls through to the other methods until you fix the proxy.

### MediaCMS sources and plain HTTP

**Check this if...** you import from a MediaCMS server that is served over plain `http://`.

A media source now records its scheme, and sign-in credentials are only ever sent to the
scheme, host and port you configured. An address without a scheme means `https`. A source that
was saved without a scheme and is really served over plain HTTP stops signing in after the
upgrade: edit it in Settings, Media Sources and enter the address as `http://host[:port]`. The
form warns while you type an `http://` address, and the saved source shows an
"Unencrypted (http)" badge.

If two older sources point at the same server, the address of either can only be changed after
one of them is deleted. Their other fields stay editable.

### Which network addresses the ports listen on

**Check this if...** another machine reaches OpenTranscribe through port 5174 (the API),
5183 (the docs) or 5173 (the web UI) instead of the HTTPS address.

In production, the API and docs ports now listen on the server itself (`127.0.0.1`). Browsers
are not affected: they reach both through the web UI's `/api` and `/docs/` paths. When the
HTTPS proxy is set up (`NGINX_SERVER_NAME`), the plain web UI port 5173 also listens on the
server only, so the HTTPS address is the one way in. Without HTTPS, port 5173 keeps listening
on every interface.

| You need, from another machine | Set in `.env` |
|---|---|
| Scripts or tools calling the API port 5174 directly | `BACKEND_BIND_HOST=0.0.0.0` |
| The docs port 5183 directly | `DOCS_BIND_HOST=0.0.0.0` |
| Plain HTTP on port 5173 while HTTPS is also set up | `FRONTEND_BIND_HOST=0.0.0.0` |

Then restart with `./opentranscribe.sh restart`. Only open what you need: these ports skip the
HTTPS proxy, and over plain HTTP sign-in passwords cross the network unencrypted.

An `.env` created from an older template carries `BACKEND_BIND_HOST=0.0.0.0`, which keeps the
API port open on the network. `./opentranscribe.sh update` lists it as a stale value; change
it to `127.0.0.1` unless you need the access above.

New installs ask "Expose directly on your LAN without HTTPS?" when HTTPS is not set up. The
answer defaults to no, which keeps the web UI on the server only; answer yes, or set
`FRONTEND_BIND_HOST=0.0.0.0` later, to use plain HTTP from other devices.

### A load balancer in front of nginx

**Check this if...** a load balancer, CDN or another reverse proxy sits in front of
OpenTranscribe's own nginx, and you listed it in `RATE_LIMIT_TRUSTED_PROXIES`.

nginx now replaces `X-Forwarded-For` with the one address it saw instead of adding to what the
client sent: a client could otherwise type a new address on every request and never be rate
limited. Behind a load balancer that address is the load balancer, so every user would share one
rate-limit address. Tell nginx about the load balancer instead, in a file mounted into
`/etc/nginx/conf.d/` (example in Configuration > Environment variables, rate limits note), and
remove it from `RATE_LIMIT_TRUSTED_PROXIES`. Cloudflare in front of the public demo is already
handled by `deploy/compose/docker-compose.demo-cloudflare.yml`.

The API server now believes forwarding headers (`X-Forwarded-For`, `X-Forwarded-Proto`) only from
`RATE_LIMIT_TRUSTED_PROXIES`, where it used to believe every private network range. If you
changed Docker's address pool (`default-address-pools`) so nginx is not in `172.16.0.0/12`, set
`RATE_LIMIT_TRUSTED_PROXIES` to nginx's network in `.env`.

### Stored secrets that cannot be decrypted

If `ENCRYPTION_KEY` was rotated or a stored secret is corrupt, reading it now fails with
`SecretDecryptionError` instead of acting as if no secret was set. Provider screens list the
entry without its credential; re-enter the key. Back up `ENCRYPTION_KEY` with the rest of `.env`.

#### Stored secrets use a faster key derivation

Secrets you save from 0.7.0 on (provider API keys, MFA secrets, watch-source and backup
credentials) are stored as `v4:`, with the key derived by HKDF-SHA256. Secrets saved by 0.6.x
(`v3:`, PBKDF2-SHA256) still decrypt and need nothing from you; each one turns into `v4:` the
next time you save it. Nothing is rewritten in the background.

**If you roll back to 0.6.x**, a secret saved under 0.7.0 cannot be decrypted by the older
version: it answers as an unreadable stored secret. Re-enter that credential after the
rollback. Secrets you did not save under 0.7.0 are unaffected.
