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
limits nginx enforces (see [Cloudflare per-visitor limits](./public-demo.md#behind-cloudflare-on-aws-demoopentranscribeapp)).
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
