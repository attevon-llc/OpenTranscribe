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
3. [Cloudflare DNS, SSL mode and Origin CA](./public-demo-aws.md#behind-cloudflare-on-aws-demoopentranscribeapp)
4. [Install with the demo and Cloudflare overlays](#set-up-the-host)
5. [Place the seed bundle and run the first reset](./public-demo-seed-bundle.md#building-the-seed-bundle)
6. [The nightly reset timer](#nightly-reset)
7. [Auto-upgrade on release and the status file](#upgrades)
8. [Billing and disk alarms](./public-demo-aws.md#billing-and-disk-alarms)
9. [Verification checklist](./public-demo-verification.md#verification-checklist)
10. [Rollback](./public-demo-verification.md#rollback)
11. [Troubleshooting](./public-demo-verification.md#troubleshooting)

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
