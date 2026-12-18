---
title: "Host the public demo on AWS behind Cloudflare"
description: "Host the public demo on AWS behind Cloudflare"
---

Part of [Public demo](./public-demo.md).

## Instance size and cost

Target an AWS Graviton (arm64) `t4g.large` (2 vCPU, 8 GiB). The lite image is multi-arch
(`./scripts/build/docker-build-push.sh list-platforms` prints `lite  cpu  linux/amd64,linux/arm64`),
so it runs natively on Graviton. Move to `t4g.xlarge` (4 vCPU, 16 GiB) only if OpenSearch (the
largest consumer) runs short of memory: watch `docker stats` and `free -m` after a reset and
under a few visitors. Resize **vertically** (stop, change instance type, start); do not add
autoscaling, since the demo is one stateful host that resets itself.

On-demand Linux prices in us-east-1, read on 2026-11-08 (a mirror of the AWS price list, as the
EC2 pricing page is JavaScript-rendered; confirm on the
[EC2 on-demand pricing page](https://aws.amazon.com/ec2/pricing/on-demand/) before you commit):

| Instance | vCPU / memory | Per hour | About per month (730 h) |
|---|---|---|---|
| `t4g.large` (Graviton2) | 2 / 8 GiB | $0.0672 | $49 |
| `t3.large` (Intel) | 2 / 8 GiB | $0.0832 | $61 |
| `t4g.xlarge` (Graviton2) | 4 / 16 GiB | $0.1344 | $98 |
| `t3.xlarge` (Intel) | 4 / 16 GiB | $0.1664 | $121 |

The t4g is 19 to 20% cheaper than the matching t3. AWS's own claim, on the
[Graviton page](https://aws.amazon.com/ec2/graviton/), is that Graviton instances cost "up to
20% less than comparable x86-based" instances, and it describes Graviton as "the best price
performance for a broad range of workloads" (no benchmark figure is given there).

Budget about **$50 to $100 per month** for compute, plus roughly $4 for a 50 GiB `gp3` volume
and $3.65 for the public IPv4 address, so about $57 on `t4g.large` and about $106 on
`t4g.xlarge`. Cloudflare's free plan is enough. Caching and limits at Cloudflare keep traffic
off the instance: cache the static frontend assets (the `/assets/` path), never cache `/api/`,
and add a Cloudflare rate-limiting rule on `/api/auth/demo/session` in addition to the per-visitor
limits nginx enforces (see [Cloudflare per-visitor limits](#behind-cloudflare-on-aws-demoopentranscribeapp)).
T4g instances launch in "unlimited" CPU-credit mode, so sustained bursts bill surplus credits:
alarm on `CPUSurplusCreditsCharged` too, or choose standard mode.

## Billing and disk alarms

Create both before the demo is public. Alarm mail goes to a monitored address.

**Monthly cost budget** ([AWS Budgets, Creating a budget](https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-create.html)):

1. Open the Billing and Cost Management console, then **Budgets**, **Create budget**.
2. Choose the **Customize (advanced)** template and **Cost budget**. Next.
3. Name it `opentranscribe-demo`, period **Monthly**, **Recurring**, **Fixed** amount `$100`
   (or $120 for `t4g.xlarge`). Under filters, scope it to the demo's account, or to a cost
   allocation tag `project=opentranscribe-demo` set on the instance and volume.
4. Add alert thresholds: **Actual** at 80% and 100%, and **Forecasted** at 100%, each with the
   alarm email as recipient (see
   [Adding email recipients](https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-email-recipients.html)).
5. Create budget. Budgets updates about three times a day, so it is a safety net, not a meter.

**Disk-full alarm.** EC2 does not publish disk use; the CloudWatch agent does
([Collect metrics with the CloudWatch agent](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/Install-CloudWatch-Agent.html)).

1. Attach an instance role with the `CloudWatchAgentServerPolicy` managed policy.
2. Install the agent and a config that collects `disk` `used_percent` for `/` and the Docker
   data path (it publishes `disk_used_percent` in the `CWAgent` namespace; see
   [Metrics collected by the CloudWatch agent](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/metrics-collected-by-CloudWatch-agent.html)).
   Start it with `amazon-cloudwatch-agent-ctl -a fetch-config -m ec2 -s -c file:<config>`.
3. In CloudWatch, **Alarms**, **Create alarm**, select metric `CWAgent` > `disk_used_percent`
   for the instance and path `/`; statistic Maximum, period 5 minutes; threshold greater than
   or equal to `80`, 2 of 2 datapoints. Notification: an SNS topic that emails the alarm
   address ([Alarm that sends email](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/AlarmThatSendsEmail.html)).
4. Add a second alarm at `90` for escalation, and one on the built-in `StatusCheckFailed`
   metric, which needs no agent.

The nightly reset empties every store, so a rising disk almost always means old Docker images
from upgrades: `docker image prune -f` (never `-a` on a shared daemon).

## Behind Cloudflare on AWS (demo.opentranscribe.app)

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
