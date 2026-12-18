---
title: Run it for a team
description: The path for an administrator who runs OpenTranscribe for other people, with one line and one link for each job
---

This page is the route for an administrator who keeps OpenTranscribe running for a team or an
organization. Each line says what the job is and where to do it.

- **Size it.** Work out the hardware and the number of concurrent jobs before you install:
  [Hardware requirements](../installation/hardware-requirements.md) and
  [Scaling and sizing](./scaling-and-sizing.md).
- **Install it for production.** Pick a deployment shape, then follow
  [Production deployment](./production-deployment.md); on a cluster, use [Kubernetes](./kubernetes.md).
- **Sign people in with your directory.** Single sign-on through LDAP, OIDC, SAML or client
  certificates: [Authentication overview](../authentication/overview.md).
- **Back it up and test the restore.** Scheduled backups, retention of the copies and recovery:
  [Backup and restore](./backup-restore.md) and [Storage recovery](./storage-recovery.md).
- **Set retention and legal holds.** How long data stays, and how to freeze a file under a hold:
  [Retention schedule template](../compliance/templates/retention-schedule-template.md) and
  [Legal holds](../user-guide/legal-holds.md).
- **Meet your compliance duties.** Privacy presets, the data inventory and requests from people:
  [Compliance overview](../compliance/index.md).
- **Upgrade it.** Back up first, then read [Upgrading](./upgrading.md) before every version change.
