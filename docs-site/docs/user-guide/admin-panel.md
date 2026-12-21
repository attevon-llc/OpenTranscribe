---
title: Admin Panel
description: Roles, system statistics, user management and where each administrator setting lives
---

The Admin Panel is the set of administrator sections in the **Settings** modal. This page covers roles, System Statistics, user management and the engine, redaction, AI-limit and privacy settings. The rest is split by topic:

- [Authentication, audit and quarantine settings](./admin-authentication-settings.md): sign-in sources, SCIM, MFA, the audit log, quarantine.
- [Search, data and retention settings](./admin-search-and-data.md): search index, data integrity, speaker embeddings, file retention and the Trash window, failed-task retries, task health.
- [Legal holds](./legal-holds.md): placing and releasing holds.

Organizations and Scheduled erasures are managed-edition features. A community install does not show them.

## Access Requirements

The Admin Panel is role-gated. The dividing rule is:

> **Anything that changes how the deployment runs, or that stores infrastructure credentials,
> is `super_admin`. Anything that manages users and their content is `admin`.**

| Role | Access |
|------|--------|
| **User** | Profile & Security (own MFA and active sessions), transcription and speaker-identification preferences, chat, AI prompts, watch sources, recording, System Statistics, File status |
| **Admin** | All user sections plus **User Management**, **Quarantine**, **Takedown notices**, the **Recovery** tab of File status (task health and retry settings), and **Data & Storage** (retention, media cache, data integrity, search index, speaker embeddings) |
| **Super Admin** | All admin sections plus **Authentication**, **Audit Logs**, role changes, and the controls that change how the deployment runs: the **Backup** tab of Data & Storage (with media mirror), the **Speaker Engine** and **Maintenance** tabs of Speaker Identification, pinning the local transcription model, the watch-source global settings and email configurations, and the **Redaction Policy** (redaction floor) tab of Privacy & Redaction |

To access admin features, open the user menu (top right of the navigation bar), choose **Settings**, and use the **Administration** and **System** groups in the sidebar. Rows above your role stay visible but are greyed out with a tooltip naming the role they need.

## System Statistics

The **System Statistics** section provides a real-time dashboard of your OpenTranscribe deployment.

### Metrics Displayed

- **Users** -- Total registered users and recent signups
- **Files** -- Total media files, recent uploads, total audio duration, and transcript segment count
- **Tasks** -- Pending, running, completed, and failed task counts with success rate and average processing time
- **Speakers** -- Total detected speakers and average speakers per file
- **Models** -- Active Whisper and diarization model names
- **System Resources** -- CPU usage (per-core and aggregate), memory usage, disk usage
- **GPU** -- GPU name, VRAM usage (used/total/free), GPU utilization percentage, and temperature

![System statistics dashboard showing users, files, tasks, and GPU metrics](/img/screenshots/settings/admin-system-stats.png)

### GPU Monitoring

Each engine publishes the card it runs on (name, VRAM, utilization and temperature) to a registry in Redis, and the panel reads those records. No Python service runs `nvidia-smi`. An engine on a CPU-only host shows no GPU, and an engine that has not yet published its first sample shows as waiting. A value the card does not report is left blank.

In multi-GPU scaling mode (`--gpu-scale`), stats are reported per engine.

## User Management

The **Users** section manages all user accounts, pending invitations, and per-account
authentication settings.

### Inviting users

**Invite User** is the supported way to onboard when self-registration is off. You name:

- **Email**
- **Full name** (optional)
- **Role** -- `user`, `admin`, or `super_admin`
- **Auth type** -- `local`, `ldap`, `oidc`, or `pki`
- **Expiry** in hours

The invitee receives an emailed link, proves control of the address, and chooses their own
credential. For an external **auth type** no password is set at all — the account is handed to
the identity provider. Invitation tokens are hashed at rest, single-use, and expiring.

Pending invitations are listed with a pre-computed status (`pending`, `accepted`, `revoked`,
`expired`) and can be revoked.

:::note
Inviting or creating a `super_admin` raises a confirmation dialog. Invitations require a working
transactional-mail transport — see [auth email designation](./admin-authentication-settings.md#auth-email-designation).
:::

### Pending approvals

When a super admin turns on **Authentication → Local Auth → Require administrator approval for new accounts**, every newly
provisioned account — self-registered *or* created just-in-time by an external identity
provider — lands in a pending state instead of becoming usable. Administrators approve or reject
them.

Approval is not the same as activation: deactivation revokes an account that was once usable,
approval gates one that never has been. Turning the setting off releases everything still
pending; **rejected accounts stay rejected**, and rejecting never deletes the row.

### Creating users directly

**Add User** creates an account immediately. Fields: full name, email (unique), role, **auth
type**, and — for `auth_type: local` only — a password. Choosing an external auth type omits the
password field entirely rather than storing a credential the account will never accept.

### User table

Columns for name, email, role, auth type and creation date, with badges for **inactive** and
**unverified** accounts. A search bar filters by name or email on the server, so it covers every user, not only the rows loaded.

### Available actions

For each user (except yourself):

| Action | Description |
|--------|-------------|
| **Change role** | Super admin only (a plain admin's attempt to set a role is ignored). `user` / `admin` / **`super_admin`**; audited, ends the account's sessions, and the super_admin option raises a confirmation dialog |
| **Reset password** | Super admin only. Applies the password policy and the reuse history, revokes every session, and optionally flags the account for a forced change on next sign-in. Refused for an account whose identity lives in a directory |
| **Lock account / Clear login lockout** | Lock deactivates the account and revokes its sessions; the unlock action (**Clear login lockout**) is its true inverse — it clears **both** the deactivation and any failed-login lockout |
| **Force sign-out** | Revokes every session for the account |
| **Reset MFA** | Super admin only. Clears the user's TOTP enrolment and backup codes so they can re-enrol |
| **Toggle local fallback** | Super admin only — allows an external (`pki` / `oidc`) account to also sign in with a local password. Rejected for `ldap` accounts, which never have one |
| **Recover stuck files** | Triggers file recovery for the user |
| **Delete user** | Permanently deletes the account (confirmation required) |

:::note
You cannot change your own role or delete your own account here; your row shows "Current User".
**The last remaining super admin cannot be demoted or deleted.**
:::

## Speaker Engine

The **Speaker Engine** tab of **Settings → Speaker Identification** is visible to admins but locked; only a super admin can change it. Nothing on it affects the transcribed words.

Admin-tunable, runtime-safe engine settings. All changes apply from the next file processed, with no restart. Settings are DB-backed with environment-variable fallback.

The tab opens with one line saying what it controls; **How it works** expands the longer explanation. A badge and a **Reset** button appear beside a setting only when its value is overridden (in the database or by an environment variable); a value left at the server default shows neither.

### Diarization Boundary Correction

- **Boundary smoothing** (default **on**): collapses 1--3 word "wrong-speaker islands" at speaker turn boundaries (pure-CPU, runs at finalize)
- **Acoustic backchannel re-check** (default **off**, experimental, GPU): re-embeds short disputed/overlap words and reassigns them by voiceprint cosine
  - Under **Advanced re-check tuning** (closed by default):
    - **Re-check Cosine Margin**: minimum cosine advantage required to relabel a word (default 0.05)
    - **Re-check Max Word Duration (s)**: only words shorter than this are eligible for re-check (default 1.0 s)

### Word timing

- **Forced alignment** (default **off** for every language): lists the languages whose word times are re-timed after transcription with a speech-alignment model (wav2vec2 CTC) on this server's GPU. A language you leave off keeps the transcription model's own word times. Editing a segment re-aligns that segment's words whatever you choose here.

### Engine families

- **Allowed engine families**: **Parakeet (fast transcription)**, **Whisper (100+ languages)** and **External (speaker detection and cloud-hosted models)**. Turn a family off to stop this server using it; a file that needs a family you turned off is refused instead of run elsewhere. Nothing is installed or restarted.

Where speakers are detected is each user's choice under **Settings → Speaker Identification → Speaker Detection** (this server, the transcription provider, the pyannote.ai cloud service, or off). On this server, speaker detection is the engine's own implementation; there is no second engine to pick, no speaker-count setting, and nothing to fall back to.

:::note[Lite deployments]
The lite (cloud-only) image has no local speaker detection, so saving the local-engine settings there is refused with *"This deployment has no local speaker detection. Choose pyannote.ai or a provider that returns speakers."* Boundary correction stays editable there.
:::

## Redaction Policy

The admin enforcement floor for content redaction, on the **Redaction Policy** tab of **Settings → Privacy & Redaction** (super admin; the tab is locked for admins). While per-user redaction preferences live on the **Content Redaction** tab, this admin policy is the floor that **overrides** those preferences for all users.

- **Forced categories**: **Force PII redaction for all users**, **Force toxic-speech redaction for all users** (with a **Toxicity threshold**) and **Force profanity redaction for all users** (users cannot turn a forced category off, only add more)
- **Mandate censored exports**: no user can export the unredacted transcript
- **Mandate masking before every LLM provider (including self-hosted)**: by default only remote providers receive masked text and a local model receives the transcript unmasked; this switch masks it for local models too
- **Re-scan all files**: recompute detection across existing transcripts, for example after a detection-model upgrade. One re-scan starts at a time: pressing it again while one is still queuing files says a re-scan is already running and queues nothing

## AI usage and token limits

**Settings > AI & Chat > AI usage** shows each person the tokens they used today (UTC) and over the last days, by feature (chat, summaries, topics and tags, speaker identification, AI redaction), with an estimated cost.

Admins also see **Token limits** on the same screen:

- **Tokens per user per day (UTC)** and **Tokens for this server per month (UTC)**. `0` means unlimited.
- **Do not limit models that run on this server** exempts local models.
- A request that would go over a limit is refused before it is sent, so set the daily limit higher than one long summary. When the server limit is reached, AI features pause until it resets or you raise it.
- **Spend per user** lists each person's tokens today and this month.

Limits count tokens, not money; costs are estimates from published prices. See [Usage tracking](../features/usage-tracking.md).

## Self-service account erasure

On the **Redaction Policy** tab of **Settings > Privacy & Redaction** (super admin), **Self-service account erasure** lets people request erasure of their own account. It is off by default. **Waiting period (days)** runs from 0 to 21 and defaults to 14; it counts toward the one-month deadline for handling the request. Users see [Erase my account](./erase-my-account.md). See also [GDPR erasure](../operations/gdpr-erasure.md).

## Anonymous usage report

The same tab has the **Anonymous usage report** card. It is off unless you turn it on: about once a day it tells the project that the install exists, its version and roughly how many files were added last week. **Exactly what would be sent** shows the payload. A server can force it off (shown as **Forced off** with the reason). See [Telemetry](../operations/telemetry.md).

## First-run setup wizard

A new super admin is guided through a password check, deployment type, security defaults and a summary. If you skipped it, **Settings > Authentication > Re-run setup wizard** opens it again.

![First-run setup wizard on its password step, with the stepper showing five steps](/img/screenshots/auth/auth-first-run-wizard.png)

## Interface language

Every user picks **Interface Language** under **Settings > Profile & Security**. The change applies immediately. Machine-translated languages are labelled as such.

![Interface Language setting under Profile and Security](/img/screenshots/settings/settings-interface-language.png)
