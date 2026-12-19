---
sidebar_label: PKI / X.509 Certificates
---

# PKI / X.509 certificate authentication

Users authenticate with an X.509 client certificate instead of a password. Common in
government and military deployments (CAC/PIV), and anywhere mutual TLS is already in place.

Configure it at **Settings → Authentication → PKI/Certificate** (super_admin); values are stored in
`auth_config` and take effect without a restart, with the `PKI_*` environment variables as a
bootstrap seed and fallback.

## How it works

![/settings > Authentication > PKI tab: Mode and revocation toggles](/img/screenshots/auth/auth-pki.png)

```text
 Client (with cert)  ──▶  Reverse proxy (mTLS termination)  ──▶  OpenTranscribe backend
        │                          │                                      │
   presents cert            validates against CA,                  re-validates,
                            forwards cert and/or DN                 authenticates
                            in headers                              or provisions
```

The reverse proxy terminates mTLS. It is what vouches for the headers it forwards — which is
why the trust configuration below is not optional.

## Trust configuration — read this first

:::danger[`PKI_TRUSTED_PROXIES` is required whenever PKI is enabled]
Header-sourced PKI authentication is **refused outright** when no trusted proxy is allow-listed.
A hardened deployment additionally refuses to *start*.

Set `pki_trusted_proxies` to
the address the backend sees the reverse proxy arrive from. Single addresses and CIDR ranges
are both accepted.

**Use the narrowest range that covers the proxy** — its own `/32`, or the container network it
runs on (`docker network inspect <project>_default --format '{{range .IPAM.Config}}{{.Subnet}}{{end}}'`).

The backend **never** accepts identity headers from its own default gateway, even inside that
range. On a Docker bridge the gateway is the host itself: every request a host process sends to
the backend's published port arrives from it, and so does every client Docker's userland proxy
relays. The reverse proxy must therefore run as a container on the backend's network (the
`--with-pki` overlays do this). A proxy installed on the host and pointed at the published
backend port is refused, and the backend logs `this container's default gateway`.
Do **not** paste a whole private range. This setting gates *identity assertion*, not just
`X-Forwarded-For`: with `pki_mode: header` (the default) a DN with no certificate at all is
accepted from any peer in the list, so `10.0.0.0/8` or `192.168.0.0/16` — the ranges ordinary
LAN routers hand out — let any device on that LAN sign in as any DN, including an admin one
(issue #620). If the backend's own port is published, keep it off the LAN too
(`BACKEND_BIND_HOST=127.0.0.1`), or a client can bypass the proxy entirely.
:::

:::note[First `--with-pki` start on a new project]
`./opentr.sh start ... --with-pki` derives `PKI_TRUSTED_PROXIES` from the project's Docker network, but that network does not exist until the first `up` finishes. The first start therefore falls back to `172.16.0.0/12`, and if Docker gave the project a subnet outside that range (for example `10.200.2.0/24` on a `--fresh` stack) every certificate login is refused with 401 and the backend logs `no configured trusted proxy can vouch`. Start once more (the network now exists and the real subnet is used), or pass `--trusted-proxies <cidr>` to `scripts/ops/pki/generate-test-env.sh`.
:::

A DN header is trusted **only** when it arrives from a configured proxy, or alongside a
certificate this process has itself validated.

`pki_mode` decides how much the proxy is trusted to do:

| `pki_mode` | Meaning |
|---|---|
| `header` *(default)* | A trusted proxy terminates mTLS and forwards the certificate and/or its DN |
| `mutual_tls` | Same transport, but a bare DN assertion is **refused** even from a trusted proxy — the full certificate must be forwarded so this application validates it itself |

## Configuration reference

| Field | Config key | Environment variable | Default |
|---|---|---|---|
| Enabled | `pki_enabled` | `PKI_ENABLED` | `false` |
| CA certificate path | `pki_ca_cert_path` | `PKI_CA_CERT_PATH` | — |
| Certificate header | `pki_cert_header` | `PKI_CERT_HEADER` | `X-Client-Cert` |
| DN header | `pki_cert_dn_header` | `PKI_CERT_DN_HEADER` | `X-Client-Cert-DN` |
| Trusted proxies | `pki_trusted_proxies` | `PKI_TRUSTED_PROXIES` | — (**required when enabled**) |
| Mode | `pki_mode` | — (Admin UI only) | `header` |
| Admin DNs | `pki_admin_dns` | `PKI_ADMIN_DNS` | — |
| Verify revocation | `pki_verify_revocation` | `PKI_VERIFY_REVOCATION` | `false` |
| Revocation soft-fail | `pki_revocation_soft_fail` | `PKI_REVOCATION_SOFT_FAIL` | `false` |
| OCSP timeout (s) | `pki_ocsp_timeout_seconds` | `PKI_OCSP_TIMEOUT_SECONDS` | `5` (1–120) |
| CRL cache (s) | `pki_crl_cache_seconds` | `PKI_CRL_CACHE_SECONDS` | `3600` (1–604800) |
| OCSP cache size | — | `PKI_OCSP_CACHE_MAX_SIZE` | `1000` (LRU) |
| CRL cache size | — | `PKI_CRL_CACHE_MAX_SIZE` | `1000` (LRU) |
| Allow password fallback | `pki_allow_password_fallback` | — (Admin UI only) | `true` |

`pki_admin_dns` is a `;`-separated list of full subject DNs that should receive `admin` — a DN
itself contains commas, so `,` cannot delimit multiple entries. DN matching is exact and
case-sensitive — copy the string straight out of the certificate.

### Revocation checking

Turn on `pki_verify_revocation` and OpenTranscribe checks each presented certificate:

- **OCSP** first, using the responder URL from the certificate's own Authority Information
  Access extension. Real-time; results are cached per serial with LRU eviction.
- **CRL** as the cross-check, downloaded from the certificate's CRL distribution points and
  cached for `pki_crl_cache_seconds`.

There is no separate "OCSP responder URL" or "CRL endpoint" setting — both come from the
certificate, which is what those extensions are for.

**`pki_revocation_soft_fail` decides what happens when revocation status cannot be
determined** (responder unreachable, no CRL published). It defaults to `false` — *hard fail*,
reject the certificate. Set it to `true` only if you accept that an outage at your CA makes
revoked certificates usable.

### Password fallback

`pki_allow_password_fallback` is a **deployment ceiling** over the per-user
`User.allow_local_fallback` flag: effective permission is *per-user AND this*. It defaults to
`true`, so it adds no restriction on upgrade — the per-user flag already defaults to off and
remains the precise control. Setting it to `false` turns password fallback off for every `pki`
account at once without editing them individually.

**An active `super_admin` is exempt from both.** Auth configuration is super_admin-gated, so
the account that could undo a misconfiguration must not be locked out by it. Note the exemption
only helps if that account actually *has* a password path: `auth_type='local'`, or `pki` with
`allow_local_fallback` set. Document that credential somewhere safe — in a PKI-only deployment
it is the only non-certificate way in.

### MFA

A PKI user bypasses local MFA **only when they authenticated with their certificate**. If they
fall back to a local password, MFA still applies.

## Development and testing

`./opentr.sh start dev --with-pki` (or `./opentr.sh start prod --build --with-pki`) serves
`https://localhost:5182` and requires a client certificate. Test certificates, browser import and
API-level checks are in [Testing PKI sign-in](../developer-guide/pki-testing.md).

## Smart cards (CAC / PIV)

1. Install the card-reader drivers.
2. Configure the browser's PKCS#11 module.
3. Insert the card before navigating to the login page.

```bash
# Chrome on Linux
sudo apt install opensc opensc-pkcs11
# Settings → Privacy → Security → Manage certificates → Security Devices
# Add: /usr/lib/x86_64-linux-gnu/opensc-pkcs11.so
```

Both the DoD CAC and PIV common-name formats are parsed for every certificate; there is nothing
to enable.

## Account linking

A certificate whose subject DN matches no account, but whose email matches an existing one, is
only linked when the source asserts that address is verified — and **never** to a `super_admin`.
See [Account linking](./overview#account-linking).

## Production checklist

- [ ] `pki_trusted_proxies` set to the proxy address the backend sees
- [ ] `pki_mode` chosen deliberately (`mutual_tls` if a bare DN must never be enough)
- [ ] `pki_ca_cert_path` points at your enterprise CA, mounted into the backend container
- [ ] `pki_verify_revocation=true` with `pki_revocation_soft_fail=false`
- [ ] `pki_admin_dns` populated with exact subject DNs
- [ ] A documented break-glass `super_admin` credential
- [ ] Certificate renewal planned before expiry
- [ ] CA private key protected — its compromise means fraudulent certificates

## Troubleshooting

| Symptom | Check |
|---|---|
| "PKI authentication is not enabled" | Settings → Authentication → PKI/Certificate. Database configuration overrides `.env` |
| Every certificate is refused with no parse attempt | `pki_trusted_proxies` is empty, so header-sourced auth is refused |
| A DN header alone is refused from a trusted proxy | `pki_mode` is `mutual_tls`; forward the full certificate |
| "Invalid or missing client certificate" | Certificate imported in the browser, proxy forwarding the headers, certificate not expired |
| "Certificate not accepted" | CA matches the issuer, validity dates, key-usage extensions |
| Valid certificate refused when the CA is unreachable | `pki_verify_revocation` is on and `pki_revocation_soft_fail` is `false` — that is the intended behaviour |

```bash
openssl verify -CAfile ca.crt user.crt   # chain
openssl x509 -in user.crt -text -noout   # details
openssl x509 -in user.crt -subject -noout # DN, for pki_admin_dns
```
