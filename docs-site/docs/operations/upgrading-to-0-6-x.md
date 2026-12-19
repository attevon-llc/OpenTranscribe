---
title: Upgrading to 0.6.x
description: What to expect when you upgrade an existing OpenTranscribe install to 0.6.0 or 0.6.1, the few things that behave differently afterwards, and notes for older releases.
---

A jump from 0.5.x straight to 0.7.0 needs the notes on this page as well as
[Upgrading to 0.7.0](./upgrading-to-0-7-0.md). Upgrading to 0.6.0 is a standard upgrade: no manual
migration step, no required `.env` change and no reindex. Back up, update, and the database is
brought up to date automatically. The one exception: installs that use organizations run a one-off
command afterwards ([Tenancy mode](#tenancy-mode)). The 0.6.1 notes are
[below](#upgrading-from-060-to-061). Items marked **Check this if...** apply only to some installs;
the rest is in the [changelog](https://github.com/davidamacey/OpenTranscribe/blob/master/CHANGELOG.md).

## Before you upgrade: back up

Take a database backup first. It is the only way back (see [Rolling back](#rolling-back)).

```bash
./opentranscribe.sh backup     # an installed deployment
./opentr.sh backup             # a git clone
```

[Backup & Restore](./backup-restore.md) covers encrypted backups and media and search data.

## Upgrade

```bash
./opentranscribe.sh update                    # pull the new images and restart
./opentranscribe.sh update --version v0.6.0   # or pin this release explicitly
```

`update` restarts in phases and waits for the backend's health check, so the migrations can finish.
See [Upgrading](./upgrading.md) for the general procedure and skipping versions.

## Object store: MinIO to Silo

:::warning[Everyone upgrading is affected]
The bundled S3 object store, the `minio` service, now runs **Silo** (a maintained fork of MinIO)
because MinIO's images can no longer be pulled. Your settings, ports, bucket names and data volume do
not change. What runs and how to check it: [Object storage](./object-storage.md).
:::

`./opentranscribe.sh update` pulls the Silo image (pinned by digest) and recreates `minio` on the
**same data volume**; no data is copied or converted. Before upgrading, confirm your media backups
(the last [Media Mirror](./scheduled-backups.md#media-mirror-in-app-incremental) run) and, if you can,
snapshot the media volume. Afterwards `./opentranscribe.sh status` should show `minio` healthy, an
existing recording should play, and a new upload should process. With quarantine, run
[Verify that an issued URL stops working](./s3-quarantine.md#verify-that-an-issued-url-stops-working).

If the pull fails, check that the host reaches `registry-1.docker.io`; do not point the compose file back at MinIO.

**Rollback.** Silo does not promise that a volume it has used can be read by old MinIO. To go back,
stop the stack, restore the volume snapshot you took, then follow [Rolling back](#rolling-back).

## Database migrations

Twenty-three migrations run when the backend starts, `v397` to `v449`; on a populated database the
first start can take a few minutes. Nearly all only add columns or tables, and none touches your
recordings, transcripts, speakers or voiceprints. Three change data:

- `v420`, `v422`, `v430` give tags, collections and speaker, collection and vocabulary names a tenant;
  they move data only on installs that use organizations.
- `v439` and `v449` record which speaker names a voiceprint wrote (see
  [Which existing speaker names count as voiceprint-made](#which-existing-speaker-names-count-as-voiceprint-made)).
- `v448` marks task rows superseded by a newer run as failed (`superseded by <task id>`; none deleted)
  and adds a unique index. It locks the `task` table against writes, so on a very large task history
  run it in a quiet period; it stops after 30 seconds if another transaction holds a conflicting lock,
  and starting the backend again retries it.

:::note[The migration chain is one-way]
Rolling the images back does not roll the database back, and `./opentranscribe.sh update --rollback`
refuses when the older version cannot read the newer schema. See [Rolling back](#rolling-back).
:::

## What behaves differently afterwards

- **Speaker names come from you or a voice match, never from an AI guess.** An AI suggestion is still
  stored and offered with its confidence, and accepting it sets the name, but it no longer becomes the
  displayed name on its own at 75% confidence. Speakers whose label only came from a suggestion return
  to their diarizer label (`SPEAKER_01`) until you accept or type a name; the search-index maintenance
  task re-indexes affected files at startup and every 6 hours, 100 files at a time.
- **`ENABLE_DIARIZATION` is gone** and ignored. Speaker detection follows each user's **Settings >
  Speaker Identification > Speaker Detection** (default **Automatic**). **Check this if** you had it
  `false` (for example CPU-only): choose **Off (one speaker for the whole recording)** to keep it off.
- **Lite is cloud-only for transcription and speaker detection.** **Check this if** you run lite: users
  with a text-only cloud model or no cloud provider see a blocking problem in
  **Settings > Processing pipeline**; choose pyannote.ai or another provider that returns speakers. See
  [Deployment variants](../installation/deployment-variants.md#which-combinations-are-valid).
- **Amazon Transcribe needs `AWS_TRANSCRIBE_BUCKET`.** The guessable built-in bucket fallback is
  removed. Create a private bucket in your account in the `AWS_REGION` region and set the variable, or
  AWS jobs fail at once naming it. See [environment variables](../configuration/environment-variables.md).
- **Password policy:** four levels (`basic`, `standard`, `hardened`, `custom`). An `.env` without
  `PASSWORD_POLICY_PROFILE` keeps the `hardened` rules; see [Password policy levels](../configuration/password-policy.md).
### Privacy controls

Voiceprint matching and inferred gender each have a restrict-only switch at four levels (platform,
deployment, organization, user). See [Privacy controls](../features/privacy-controls.md). The upgrade
rewrites and deletes nothing, and both deployment switches default **on**. It is not neutral for
everyone: a person who had **already turned inferred gender off** (**Settings > Speaker Identification
> Voice Attributes**) now has every stored inferred gender hidden everywhere, collaborators' views
included. A gender someone confirmed by hand stays visible, and turning the setting back on restores
the values.

**Check this afterwards:** confirm the Redaction Policy card shows the switches you intend, and with
organizations run the backfill under [Tenancy mode](#tenancy-mode) before deleting stored voiceprints.

A voiceprint switch change rebuilds the affected recordings' search labels in the background and
writes a `privacy.labels.resync` audit event. If you override the Celery `include=` list, register
`app.tasks.privacy.privacy_label_resync_task`. Deleting stored voiceprints or gender is separate,
needs the switch off, and cannot be undone; backups and snapshots keep their copies until they rotate.

#### Which existing speaker names count as voiceprint-made

Switching voiceprints off hides, and a purge deletes, the names a voiceprint match wrote, never a name
a person typed. Releases before 0.6.0 did not record who wrote a name, so migration `v449` adds
`speaker.identity_source` (NULL unknown, `voiceprint`, `voiceprint_link`, `human`) and fills it only
where there is **positive evidence**: the speaker is verified, linked to a profile, shows a name equal
to both its stored suggestion and the profile's name, the suggestion came from a profile match, the
profile already existed when the speaker was created, and an earlier speaker was linked to it.
Mistaking a person's name for a voiceprint's is the costly error, so every doubtful row stays unknown
and is treated as a person's.

A few rows can still be marked wrongly (for example a person who assigned an existing profile to a
later speaker and whose voiceprint was then re-extracted). Such a name is hidden while voiceprints are
off and a **purge clears it for good**, so check the counts before purging on an install that predates
0.6.0. From 0.7.0, `python -m app.scripts.reverify_identity_sources` re-checks the marks: see
[the voiceprint upgrade](./voiceprint-upgrade.md#re-check-the-speaker-names-the-060-upgrade-marked-as-voiceprint-made).

```sql
-- What the migration recorded (JSON: revision, stamped, shape_left_unmarked, recorded_at)
SELECT value FROM system_settings WHERE key = 'privacy.identity_source_backfill';

-- Now: recognised voiceprint-made names, and legacy rows that look machine-confirmed but are unproven
SELECT count(*) FILTER (WHERE identity_source = 'voiceprint') AS recognised,
       count(*) FILTER (WHERE identity_source IS NULL AND verified IS TRUE
                        AND suggestion_source IN ('voice_match','profile_match')) AS unknown
FROM speaker;
```

### Tenancy mode

`TENANCY_MODE` (default `auto`) decides whether administrators can open any user's content. An install
with no organizations resolves to single-tenant, and nothing changes. One with active organizations
resolves to multi-tenant: `admin` and `super_admin` need a time-boxed, audited
[support-access grant](./support-access.md) to open tenant content.

**Check this if** you rely on administrators reaching every user's files: set `TENANCY_MODE=single` in
`.env` and restart.

**Check this if** you use organizations: run this once after the upgrade so speaker data written
before 0.6.0 carries its organization.

```bash
./opentranscribe.sh shell backend
python -m app.scripts.backfill_tenant_stamps --sync-voiceprints
```

It copies the organization `v430` filled in onto speaker-profile voiceprints and lists the ambiguous
rows for an administrator. Search documents pick up their organization when next reindexed.

## After upgrading

1. Check the migrations finished: `./opentranscribe.sh logs backend | grep -i -E "alembic|migration|error"`.
2. Confirm the version with `curl -s http://localhost:5174/api/version`. `GET /health/ready` is the
   check that shows migrations finished: it probes PostgreSQL and Redis (503 on failure) and compares
   the schema revision with the image's head. `GET /health` only says the API process is serving.
3. Open **Settings > Processing pipeline** and check it shows no blocking problem.
4. Upload a short file and check it transcribes, gets speakers and becomes searchable.

## Rolling back

Restore the backup you took before upgrading, then return to the previous images:

```bash
./opentranscribe.sh restore ./backups/opentranscribe_backup_<timestamp>.sql
./opentranscribe.sh update --rollback      # or: update --version v0.5.1
```

Restore leaves services stopped when the backup's schema does not match the running image.
[Upgrading](./upgrading.md#rolling-back) has the full procedure.

## Upgrading from 0.6.0 to 0.6.1

A standard upgrade: back up, update. Two things can need action first.

- **LDAP.** A plain `ldap://` address now requires StartTLS or an `ldaps://` address; unencrypted binds
  are refused. See [LDAP](../authentication/ldap.md).
- **S3 object storage.** Deleting on a versioned bucket now removes every version; grant
  `s3:GetBucketVersioning`, `s3:ListBucketVersions` and `s3:DeleteObjectVersion`
  ([Object storage](./object-storage.md)).

## Older releases

Releases before 0.6.0 (the speaker embedding migration v3 to v4, run from **Settings > Data & Storage >
Speaker Embedding System**, and the 0.5.0 changes such as `super_admin` for six deployment panels,
`PKI_TRUSTED_PROXIES` and the renamed OIDC routes) are in the
[changelog](https://github.com/davidamacey/OpenTranscribe/blob/master/CHANGELOG.md).
