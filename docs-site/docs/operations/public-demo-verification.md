---
title: Public demo verification and rollback
description: The public demo verification checklist, the demo-status.json contract, rollback, troubleshooting and the checks before going public.
---

Part of [Public demo](./public-demo.md).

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
