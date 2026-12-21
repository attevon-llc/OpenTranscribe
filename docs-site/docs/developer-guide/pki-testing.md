---
title: Testing PKI sign-in
description: Test certificates, browser import and API-level checks for mutual-TLS PKI authentication in a development stack
---

## API-level (no browser)

```bash
./scripts/ops/pki/setup-test-pki.sh
```

Creates a root CA at `scripts/ops/pki/test-certs/ca/ca.crt`, client certificates for `testuser`,
`pkiadmin` (plus `admin`, `john.doe` and `jane.smith`), and `.p12` files for browser import
(password `changeit`). `./scripts/ops/pki/generate-test-env.sh` wraps this and derives a full
test-env fragment (`PKI_ENABLED`, `PKI_TRUSTED_PROXIES`, `PKI_ADMIN_DNS`, ports) from whatever
certificates already exist — see "No-`.env` PKI testing" below, the fastest path for either
testing style.

```bash
./scripts/ops/pki/test-pki-auth.sh pkiadmin   # gets admin
./scripts/ops/pki/test-pki-auth.sh testuser   # gets user

# or by hand, presenting the client certificate to the mTLS nginx
curl -k -X POST https://localhost:5182/api/auth/pki/authenticate \
  --cert scripts/ops/pki/test-certs/clients/pkiadmin.crt \
  --key scripts/ops/pki/test-certs/clients/pkiadmin.key
```

Both need a running `--with-pki` stack: nginx verifies the certificate and forwards its DN. A
DN header sent straight to the backend port (5174) is refused, because from the host it arrives
from the Docker gateway (see the trust note above).
`POST /api/auth/pki/authenticate` is rate-limited and lockout-tracked like every other auth
route — it mints real access and refresh tokens.

## Browser-based (requires nginx mTLS)

Browser PKI needs nginx to verify the client certificate — the Vite dev server can't do mTLS.
`--with-pki` works in **both** modes: dev loads `deploy/compose/dev/docker-compose.pki-dev.yml` (a built nginx in
front of the normal bind-mounted, hot-reloading dev backend — only the PKI frontend is a built
image, so a *frontend* change still needs `./opentr.sh rebuild-frontend`), prod loads
`deploy/compose/docker-compose.pki.yml`.

```bash
./opentr.sh start dev --with-pki            # dev, real mTLS, bind-mounted backend
./opentr.sh start prod --build --with-pki   # prod, build local code first
./opentr.sh start prod --with-pki           # prod, use published images
```

Import a `.p12` from `scripts/ops/pki/test-certs/clients/` (password `changeit`) and open
**https://localhost:5182**.

- **macOS**:
  `security import scripts/ops/pki/test-certs/clients/pkiadmin.p12 -k ~/Library/Keychains/login.keychain-db -P changeit -A`,
  then in Keychain Access set the private key's Access Control to allow all applications.
- **Chrome (Windows/Linux)**: in the browser's own preferences, open Privacy and security →
  Security → Manage certificates → Import.
- **Firefox**: in the browser's own preferences, open Privacy & Security → Certificates → View
  Certificates → Your Certificates → Import.

| Certificate | Email | Role |
|---|---|---|
| `pkiadmin.p12` | pkiadmin@example.com | admin |
| `testuser.p12` | testuser@example.com | user |
| `john.doe.p12` | john.doe@example.com | user |
| `jane.smith.p12` | jane.smith@example.com | user |

`admin.p12` (admin@example.com) also exists but is not usable for admin-role testing: its email
collides with the seeded dev `super_admin`, and [account linking](../authentication/pki.md#account-linking) refuses any
email-matched link onto a super_admin unconditionally.

## No-`.env` PKI testing

`scripts/ops/pki/generate-test-env.sh` generates a gitignored fragment
(`scripts/ops/pki/test-certs/pki-test.env` + `pki-test.compose.yml`) that `--with-pki` loads
automatically — `.env` is never opened, read, or written by any of it. This is what
`RUN_PKI_E2E=true pytest backend/tests/e2e/test_pki.py` runs against.

```bash
./scripts/ops/pki/generate-test-env.sh --print   # inspect the resolved values first; writes nothing
./scripts/ops/pki/generate-test-env.sh           # write the fragment
./opentr.sh start dev --with-pki             # (or start prod --build --with-pki)
```

## The release test leg (`3-pki`)

`scripts/ops/pki/run-pki-e2e-leg.sh` runs the PKI e2e suite against an isolated prod stack: the
`otfresh-pki` fresh deployment on the `pki` port block of `scripts/lib/port_blocks.py`
(`./opentr.sh start prod --fresh pki --port-offset <block> --with-pki --local-images <tag>`). The
fresh machinery moves every port it publishes, the mTLS listener (`PKI_HTTPS_PORT`) and the nginx
ports included, and renames every container, so the leg needs neither the stock names nor ports
5173-5183 and runs beside the live stack and the rehearsal. The suite is pointed at the block's
mTLS port through `PKI_E2E_URL`; a busy block is exit 3 before anything starts; every exit removes
the deployment with `./opentr.sh fresh-destroy pki` (the release images are kept).

The stack runs on its own configuration, never the operator's `.env`: a production chain boots
hardened, and containers read their secrets only through `env_file: .env`, which `opentr.sh` also
sources over the environment, so no export can replace a weak dev value. The leg therefore starts
from a tree `scripts/release-tests/isolated-prod-env.sh prepare pki` builds under `.claude/tmp`: a
clone of HEAD (uncommitted tracked changes are exit 3) whose `.env` is `.env.example` with every
secret the backend's startup checks refuse (`FLOWER_PASSWORD`, `JWT_SECRET_KEY`, `ENCRYPTION_KEY`,
`REDIS_PASSWORD`, the MinIO KMS key with auto-encryption on, and the Postgres, MinIO and OpenSearch
passwords) generated fresh and `ENVIRONMENT=production`, plus its own test CA and nginx
certificate. The tree is removed with the deployment. The engine runs on the pipeline's granted
card (`GPU_DEVICE_ID`, passed as `--gpu-device`), or on a standalone run on the card the operator's
`.env` names. Leftover `otfresh-pki` volumes (they hold an earlier run's secrets) are exit 3.

The operator documentation is in [PKI authentication](../authentication/pki.md).
