---
title: Public demo
description: Run a public, read-only OpenTranscribe demo that visitors cannot change, that starts no background work, and that a published release upgrades on its own.
---

A public demo lets people try OpenTranscribe without installing it. Visitors sign in to a shared
account and browse a library of pre-processed recordings: transcripts, speakers, search and
summaries. They cannot upload, edit, delete or start any processing, and nothing one visitor
does is visible to the next.

This page is for whoever operates a demo. It assumes a host with Docker and a normal installed
deployment (`setup-opentranscribe.sh`).

## What makes it read-only

Four independent layers, each enough to stop a change on its own:

| Layer | What it does |
|---|---|
| The API refuses writes | With `DEMO_MODE=true`, every request that is not `GET`, `HEAD` or `OPTIONS` gets `403` with `{"detail": {"code": "demo_read_only"}}` before it reaches any handler. Only sign-in, token refresh and sign-out are allowed. Live-update connections (WebSockets) are refused too. |
| No background work can be queued | With `DEMO_MODE=true`, the app refuses to publish any background task, so a page view cannot start a scan, a download preparation or anything else. |
| Nothing exists to run work | The demo overlay runs no worker, no scheduler and no Flower. `/flower/` answers 502 on the demo. |
| The image cannot transcribe | The demo uses the CPU-only lite image, which has no local speech recognition. |

Every route of the application is checked against the first layer by an automated test, so a
new feature is refused on the demo as soon as it is added.

`DEMO_MODE=true` is the read-only switch. It does not set `OPENTRANSCRIBE_DEMO_MODE`, the separate
variable that marks a deployment as a demo for the anonymous usage report (see
[Telemetry](./telemetry.md)). The report is off by default (`DO_NOT_TRACK=1` ships in the images), so
a demo reports nothing unless someone opts in.

Asking new questions in chat is turned off on the demo: it would call a language model, which costs money and compute. Instead the demo user finds a few finished conversations in the chat sidebar, generated once with a real model (see [Pre-generated chat conversations](./public-demo-seed-bundle.md#pre-generated-chat-conversations)).

## Runbook order

A separate team can deploy and run the demo from this page alone. Work through it in this
order; each step names the section that has the detail.

1. [Prerequisites](#prerequisites)
2. [Instance and security group](#why-a-separate-instance) and [sizing](./public-demo-aws.md#instance-size-and-cost)
3. [Cloudflare DNS, SSL mode and Origin CA](#behind-cloudflare-on-aws-demoopentranscribeapp)
4. [Install with the demo and Cloudflare overlays](#set-up-the-host)
5. [Place the seed bundle and run the first reset](./public-demo-seed-bundle.md#building-the-seed-bundle)
6. [The nightly reset timer](#nightly-reset)
7. [Auto-upgrade on release and the status file](#upgrades)
8. [Billing and disk alarms](./public-demo-aws.md#billing-and-disk-alarms)
9. [Verification checklist](#verification-checklist)
10. [Rollback](#rollback)
11. [Troubleshooting](#troubleshooting)

## Prerequisites

- An AWS account you can create an EC2 instance, an Elastic IP, a managed prefix list, a budget
  and CloudWatch alarms in.
- A domain on Cloudflare (the demo uses `demo.opentranscribe.app`) and permission to add a DNS
  record and an Origin CA certificate.
- An email address (or SNS topic) for alarms, and someone who reads it.
- A seed bundle built by the project (see [Building the seed bundle](./public-demo-seed-bundle.md#building-the-seed-bundle))
  and its path on the host. The demo host never builds one.
- Outbound internet from the host to Docker Hub and `api.github.com` (release lookups and image
  pulls). The host stores no credential.
- A decision about which release the demo runs. By default it follows the latest published
  release; set `DEMO_TARGET_TAG` to pin a pre-release.

## Why a separate instance

Run the demo on its own low-cost instance, never on staging or production, for three reasons:

- **Passwordless public sign-in.** "Try the demo" signs anyone on the internet in without a
  password (`POST /api/auth/demo/session`). That must never share a database, object store or
  network with real users' data.
- **Nightly reset.** Every night at 04:00 UTC the reset deletes all data (`down -v`) and
  reseeds it, and every upgrade does the same. On a shared host that would wipe real data.
- **Isolation.** A public, anonymous audience is a different abuse and capacity profile.
  Its own security group (Cloudflare only), its own budget and its own alarms mean a problem on
  the demo cannot take down, or run up the bill of, anything else.

The demo is inert by design: no worker, no scheduler, no GPU and no language model, so it needs
a small CPU instance, and chat is limited to the canned conversations in the bundle.

Instance size and cost, Billing and disk alarms: see [Host the public demo on AWS behind Cloudflare](./public-demo-aws.md).

## Set up the host

1. Install OpenTranscribe as usual, choosing the lite (CPU-only) deployment.
2. In `.env`, set:

   ```bash
   DEPLOYMENT_MODE=lite
   DEMO_MODE=true
   DEMO_USER_EMAIL=demo@example.com      # shown on your website
   DEMO_USER_PASSWORD=<generate one: openssl rand -base64 18>
   OT_IMAGE_TAG=v0.7.0                    # a released version, never latest
   NGINX_SERVER_NAME=demo.example.org
   ```

   Both account values are required. The overlay passes them to the API, and `demo-reset.sh`
   stops before changing anything if the password is missing. Without the email, "Try the
   demo" answers 503 and the API log names `DEMO_USER_EMAIL`. There is no built-in password.

3. Put the seed bundle on the host (see below), for example in
   `/opt/opentranscribe-demo-seed/current`.
4. Run the first reset, which seeds the library and opens the site:

   ```bash
   DEMO_SEED_BUNDLE=/opt/opentranscribe-demo-seed/current scripts/ops/demo/demo-reset.sh
   ```

5. Install the timers (both units ship in `scripts/ops/demo/systemd/`; edit the paths first):

   ```bash
   sudo cp scripts/ops/demo/systemd/opentranscribe-demo-*.{service,timer} /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now opentranscribe-demo-reset.timer opentranscribe-demo-upgrade.timer
   ```

With `DEMO_MODE=true` in `.env`, `./opentranscribe.sh` adds `deploy/compose/docker-compose.demo.yml` to the
compose files by itself. From a repository checkout, `./opentr.sh start prod --build --demo`
does the same (`--demo` implies `--lite`).

### Behind Cloudflare on AWS (demo.opentranscribe.app)

The demo runs on a small AWS instance, with DNS and TLS through Cloudflare (proxied, orange
cloud). Visitors reach Cloudflare, Cloudflare reaches nginx on the instance.

1. **DNS.** In Cloudflare, add an `A` (and `AAAA` if the instance has IPv6) record for
   `demo` pointing at the instance's Elastic IP, with the proxy status **Proxied**.
2. **Origin certificate.** In Cloudflare, SSL/TLS, Origin Server, create an Origin CA
   certificate for `demo.opentranscribe.app`. Save the certificate and key on the instance as
   `nginx/ssl/server.crt` and `nginx/ssl/server.key` (key mode 600, never committed). The
   installer picks them up and loads the nginx overlay.
3. **SSL mode.** In Cloudflare, SSL/TLS, Overview, choose **Full (strict)**, so Cloudflare
   validates the origin certificate instead of accepting any. (Flexible would send visitor
   traffic to the instance in clear text.) See
   [Encryption modes](https://developers.cloudflare.com/ssl/origin-configuration/ssl-modes/) and
   [Origin CA certificates](https://developers.cloudflare.com/ssl/origin-configuration/origin-ca/).
4. **Lock the AWS security group** so only Cloudflare can reach the web ports: allow inbound
   TCP 443 (and 80 only if you want the redirect) from
   [Cloudflare's published ranges](https://developers.cloudflare.com/fundamentals/concepts/cloudflare-ip-addresses/)
   (`https://www.cloudflare.com/ips-v4` and `/ips-v6`) and nothing else; keep SSH to your own
   address. A security group holds 60 rules by default, so put the ranges in a managed prefix
   list ([AWS: managed prefix lists](https://docs.aws.amazon.com/vpc/latest/userguide/managed-prefix-lists.html))
   and refer to it from the rule. With the group locked, nobody can bypass Cloudflare's rate
   limiting and firewall by hitting the instance directly.
5. **Per-visitor limits.** Cloudflare connects from its own addresses, so without more every
   visitor would share one rate-limit bucket. `deploy/compose/docker-compose.demo-cloudflare.yml` (added
   automatically when `DEMO_MODE=true` and the nginx overlay is in use) makes nginx follow
   Cloudflare's guidance in
   [Restoring original visitor IPs](https://developers.cloudflare.com/support/troubleshooting/restoring-visitor-ips/restoring-original-visitor-ips/):
   `set_real_ip_from` for each Cloudflare range and `real_ip_header CF-Connecting-IP`, from
   `nginx/cloudflare-real-ip.conf`
   ([nginx realip module](https://nginx.org/en/docs/http/ngx_http_realip_module.html)). nginx
   uses the header only when the connecting peer is a Cloudflare address; from anyone else it
   is ignored, so it cannot be forged. The backend never reads `CF-Connecting-IP` itself, and
   `RATE_LIMIT_TRUSTED_PROXIES` stays at its default (nginx only). Do not add Cloudflare's
   ranges there.
6. **Keep the ranges current.** The committed file is a pinned snapshot. Refresh it, review
   the diff and commit:

   ```bash
   scripts/ops/demo/refresh-cloudflare-ips.sh           # rewrite from Cloudflare's lists
   scripts/ops/demo/refresh-cloudflare-ips.sh --check   # exit 1 when the snapshot is stale
   ```

   Run the same lists into the security-group prefix list when they change. Cloudflare rarely
   changes them, and announces changes on its IP ranges page.

**Live check.** From any machine, `curl -sI https://demo.opentranscribe.app/health` returns 200
through Cloudflare. Then, from your own address (not Cloudflare):
`curl -sk --resolve demo.opentranscribe.app:443:<instance ip> https://demo.opentranscribe.app/`
must time out (the security group refuses it). To prove the header handling, temporarily open
the group to your address, then send `CF-Connecting-IP: 198.51.100.7` directly: the nginx
access log must show your own address, not `198.51.100.7`. Through Cloudflare, the log must
show the visitor's real address (compare with `curl -s https://www.cloudflare.com/cdn-cgi/trace`
from the same machine). Finally, hit `POST /api/auth/login` with a nonexistent account from two
different networks until one is limited: the other must still get a normal 401.

nginx then passes the backend exactly one `X-Forwarded-For` address, the visitor it resolved: it
**replaces** the header rather than appending to it, so whatever a visitor typed there never
reaches the rate limiter. To check it, send `POST /api/auth/login` for a nonexistent account 60
times from one machine, each with a different made-up `X-Forwarded-For`: it must be limited
after `RATE_LIMIT_AUTH_PER_MINUTE` attempts exactly as it is without the header.

Other TLS terminators (an AWS load balancer, CloudFront) are not covered by this overlay: give
nginx their subnet with `set_real_ip_from`, `real_ip_header X-Forwarded-For` and
`real_ip_recursive on` in a file mounted into `/etc/nginx/conf.d/` (the same way this overlay
mounts `nginx/cloudflare-real-ip.conf`), never a range covering the whole internet, since anyone
could then pick their own address with an `X-Forwarded-For` header.

`DEMO_RATE_LIMIT_PER_MINUTE` (default 120) is the per-visitor ceiling on every route.

## Nightly reset

`scripts/ops/demo/demo-reset.sh` puts the demo back to its seed every night at 04:00 UTC and after
every upgrade:

1. stops nginx, so the site is closed while it works;
2. deletes all data (`down -v`): database, files, search index and cache together;
3. starts the services without nginx, with one of each worker, and seeds the library;
4. restarts without workers and opens the site again.

If any step fails, the script stops with the site still closed. A half-seeded demo is never
public: the seed fails unless the demo account ends up with exactly the recordings the seed
bundle's `manifest.json` lists. Before it stops or deletes anything, the script checks that nginx
is part of the stack (`NGINX_SERVER_NAME` and its certificate configured); without nginx there
is nothing to close, so it refuses and changes nothing. The reset takes 10 to 20 minutes, mostly waiting for the search model to load.

## Upgrades

`scripts/ops/demo/demo-upgrade.sh` runs every 15 minutes. It reads the latest published release
from GitHub (or `DEMO_TARGET_TAG`, to run a pre-release), and when it differs from
`OT_IMAGE_TAG` it:

1. runs `./opentranscribe.sh update --version <tag>` and `update-full`;
2. resets the demo from the seed;
3. checks that `/health` answers with the new version.

If the check fails it rolls back with `./opentranscribe.sh update --rollback`, resets again and
exits with an error. Across a release that added a service or moved a data service forward (0.6.x
to 0.7.0), that rollback refuses before stopping anything; see
[Rolling back to 0.6.x](./upgrading-to-0-7-0.md#rolling-back-to-06x). It writes the outcome to `demo-status.json` in the install directory; the API reads it (mounted read-only) to show the last upgrade time on the login page. To have `./scripts/release/release.sh finish` wait for the demo to reach the new tag, set `DEMO_STATUS_CMD` (for example `ssh demo cat /opt/opentranscribe/demo-status.json`) or `DEMO_STATUS_FILE` in the releaser's environment.
`--dry-run` prints every command without running any. Exit codes: `0` upgraded or already
current, `1` upgrade failed and rolled back, `2` bad input, `3` another reset or upgrade is
running, `4` the rollback failed too.

The host stores no credential: it reads public release information and pulls public images.

Building the seed bundle: see [Build the public demo seed bundle](./public-demo-seed-bundle.md).

## Verification checklist

Run every item once before the demo is public, and again after the first upgrade.

- [ ] `curl -sI https://demo.opentranscribe.app/health` answers 200 through Cloudflare.
- [ ] Direct to the instance, bypassing Cloudflare, times out (see the live check above).
- [ ] The login page shows "Try the demo", the version and the last upgrade time; clicking it
      signs in with no password, and the six collections appear in the library with their files.
- [ ] Each seeded file page shows its credit and licence.
- [ ] Every write route answers `403 demo_read_only`, and the WebSocket is refused.
- [ ] `docker compose exec backend python -m app.scripts.assert_inert` (through
      `./opentr.sh shell backend` in a checkout) exits 0. It reports NOT MEASURED (exit 3) when
      fewer than 300 routes were modelled or an import could not be resolved, and it is only
      INERT on a demo when it has probed that `DEMO_MODE` refuses every publish. `demo-reset.sh`
      runs it before nginx starts, so a reset (and an upgrade, which resets) that is not
      provably inert leaves the site closed.
- [ ] Database row counts do not change after browsing, apart from sign-in sessions.
- [ ] Two visitors behind the proxy are limited separately (the Cloudflare live check above).
- [ ] The finished conversations open in the chat sidebar, with citations; sending a message
      is refused.
- [ ] `systemctl list-timers 'opentranscribe-demo-*'` shows both timers, and
      `scripts/ops/demo/demo-reset.sh --dry-run` and `scripts/ops/demo/demo-upgrade.sh --dry-run`
      print their plans.
- [ ] After a reset (run it once by hand), the site is open again and the library is seeded.
- [ ] `demo-status.json` exists after the first upgrade and has the contract below.
- [ ] Both alarms and the budget exist, and a test alarm (`aws cloudwatch set-alarm-state`)
      reaches the mailbox.
- [ ] An upgrade from one pre-release to the next succeeds, and a broken one rolls back.

### The `demo-status.json` contract

`demo-upgrade.sh` writes it, in the install directory (or `DEMO_STATUS_FILE`), after each
upgrade attempt, and the API reads it (mounted read-only) for the login page. The release
`finish` stage can poll it through `DEMO_STATUS_CMD` or `DEMO_STATUS_FILE`.

```json
{"tag": "v0.7.0", "previous_tag": "v0.6.1", "result": "upgraded", "at": "2026-11-20T04:12:09+00:00"}
```

`result` is `upgraded`, `rolled-back` (then `tag` is the version now running and `previous_tag`
the one that failed) or `rollback-failed` (the demo is down; nginx stays stopped).

## Rollback

An upgrade rolls itself back when the new version's `/health` does not answer, then reseeds.
To roll back by hand (for example after a bad release that passed `/health`):

```bash
sudo systemctl stop opentranscribe-demo-upgrade.timer     # stop it re-upgrading
cd /opt/opentranscribe
./opentranscribe.sh update --rollback && ./opentranscribe.sh update-full
DEMO_SEED_BUNDLE=/opt/opentranscribe-demo-seed/current scripts/ops/demo/demo-reset.sh
```

Pin the good release with `DEMO_TARGET_TAG=<tag>` in the service environment before enabling the
timer again. Because every upgrade ends in a reset from the seed, the one-way migration chain
never blocks a rollback. Exit code 4 from the upgrade script means the rollback also failed:
the site is closed on purpose, so fix the cause and run the reset.

## Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| Site closed after a reset, nginx stopped | A reset step failed on purpose. Read `journalctl -u opentranscribe-demo-reset.service`, fix, rerun `demo-reset.sh`. |
| Reset takes more than 20 minutes | The search model is still loading; the `up --wait` allows `DEMO_UP_TIMEOUT` (900 s). If it times out, check memory (`free -m`): resize to `t4g.xlarge`. |
| `demo-reset.sh` exits 3 | Another reset or upgrade holds the lock. Wait; do not delete the lock while one runs. |
| All visitors share one rate limit | The Cloudflare overlay is not in use: `DEMO_MODE=true`, the nginx overlay and `nginx/cloudflare-real-ip.conf` must all be present. Run `./opentranscribe.sh update-full`, refresh with `scripts/ops/demo/refresh-cloudflare-ips.sh`. |
| Cloudflare 525 or 526 | Origin certificate missing or wrong: `nginx/ssl/server.crt` and `.key` must be the Origin CA pair for the hostname, SSL mode Full (strict). |
| Cloudflare 522 | The security group does not allow Cloudflare's ranges (refresh the prefix list), or nginx is stopped. |
| Seeder refuses | `DEMO_USER_EMAIL` or `DEMO_USER_PASSWORD` is not set, or the bundle fails `demo_seed validate`; the message names the item. |
| Upgrade never fires | `systemctl list-timers`; the host needs outbound access to `api.github.com`; a `DEMO_TARGET_TAG` pin stops following latest. |
| Disk alarm | Old images: `docker image prune -f`. |

## Checks before going public

- Every write route answers `403 demo_read_only` and the WebSocket is refused.
- `python -m app.scripts.assert_inert` reports no task published after browsing every page.
- Database row counts do not change after browsing, apart from sign-in sessions.
- Two visitors behind the proxy are limited separately.
- An upgrade from one pre-release to the next succeeds, and a broken one rolls back.
