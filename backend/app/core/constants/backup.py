"""Coded defaults and limits of scheduled backups and the media mirror."""

# Scheduled database backups (Feature C, issue: data-loss incident).
# DB-backed via SystemSettings (admin-UI managed, no beat restart). Coded defaults
# here are the single source of truth — there are NO backup .env vars. The ONLY
# physical env is BACKUP_HOST_PATH (deploy/compose/docker-compose.backup.yml mount) which lands at
# the container path DEFAULT_BACKUP_DESTINATION. SystemSettings keys: backup.enabled /
# backup.schedule / backup.destination / backup.retention_daily|weekly|monthly /
# backup.encrypt / backup.passphrase_file / backup.include_opensearch /
# backup.last_run_at / backup.last_result.
DEFAULT_BACKUP_ENABLED = False  # opt-in: writes data off the live DB volume
DEFAULT_BACKUP_SCHEDULE = "0 3 * * *"  # cron: daily at 03:00 (worker timezone = UTC)
DEFAULT_BACKUP_DESTINATION = "/backups"  # container path; mount a host dir here
# GFS retention: keep N most-recent daily, N weekly (Mondays), N monthly (1st-of-month).
DEFAULT_BACKUP_RETENTION_DAILY = 7
DEFAULT_BACKUP_RETENTION_WEEKLY = 4
DEFAULT_BACKUP_RETENTION_MONTHLY = 12
DEFAULT_BACKUP_ENCRYPT = False  # gpg AES-256 symmetric; needs a passphrase file
# Path (in-container) to a file whose contents are the gpg symmetric passphrase.
# Empty = no passphrase configured (encryption requested but unconfigured → task errors).
DEFAULT_BACKUP_PASSPHRASE_FILE = ""  # nosec B105 - a file PATH default (empty = unset), not a password
# ⚠️ This used to default to False, justified by a comment calling OpenSearch derived data
# that Postgres could rebuild. That justification was WRONG and the default was dangerous
# (issue #658). The transcript/chunk indices are rebuildable; the SPEAKER indices are not.
# Postgres stores no embedding vectors at all — SpeakerProfile carries only
# embedding_count + last_embedding_update (models/media.py) — so `speakers_v3`/`speakers_v4`
# are the sole copy of a deployment's biometric data, and re-deriving one needs the source
# media (which may be gone) plus a GPU re-embed run. Defaulting this off shipped a
# scheduled backup that silently excluded the only unrecoverable data in the system.
#
# On by default is also the non-noisy choice: the scheduled backup only runs at all when
# `backup.destination` is a writable mount, which in practice means the --with-backup
# overlay — and that same overlay is what allow-lists `path.repo` on the OpenSearch
# container, so the snapshot repository the leg needs is present exactly when the leg can
# run. Where it is not, opensearch_snapshot.perform_snapshot records an "unsupported"
# status naming the voiceprints at risk; it never fails the pg dump.
DEFAULT_BACKUP_INCLUDE_OPENSEARCH = True

# Backup destination: "local" (mounted dir, default) or "s3" (S3-compatible bucket).
# The s3 path lets homelab/cloud users push dumps off-host to AWS S3 / MinIO / Backblaze /
# Wasabi / etc. All s3.* settings are DB-backed SystemSettings (NO .env); the secret key is
# AES-256-GCM encrypted at rest (app.utils.encryption.encrypt_api_key) and never returned by
# the API (write-only — only a backup.s3_secret_key_set bool is exposed). SystemSettings keys:
# backup.destination_type / backup.s3_endpoint_url / backup.s3_region / backup.s3_bucket /
# backup.s3_prefix / backup.s3_access_key_id / backup.s3_secret_key (encrypted).
DEFAULT_BACKUP_DESTINATION_TYPE = "local"  # "local" | "s3"
DEFAULT_BACKUP_S3_ENDPOINT_URL = ""  # empty = real AWS S3; set for MinIO/B2/Wasabi/etc.
DEFAULT_BACKUP_S3_REGION = ""  # e.g. us-east-1; empty when the endpoint doesn't need one
DEFAULT_BACKUP_S3_BUCKET = ""  # target bucket (must already exist)
DEFAULT_BACKUP_S3_PREFIX = "opentranscribe/"  # key prefix within the bucket
DEFAULT_BACKUP_S3_ACCESS_KEY_ID = ""

# Incremental MinIO media mirror (issue #242) — copies the irreplaceable originals
# (media bucket, minus regenerable prefixes) to a second location on a schedule.
# Same conventions as the DB backup above: DB-backed SystemSettings (backup.mirror_*),
# coded defaults here, NO .env vars beyond the physical mount BACKUP_MIRROR_HOST_PATH
# (deploy/compose/docker-compose.backup.yml → container path DEFAULT_BACKUP_MIRROR_DESTINATION).
# The mirror NEVER deletes destination objects (fat-finger/ransomware protection).
DEFAULT_BACKUP_MIRROR_ENABLED = False  # opt-in: reads the whole media bucket
DEFAULT_BACKUP_MIRROR_SCHEDULE = "30 3 * * *"  # nightly, offset from the 03:00 DB dump
DEFAULT_BACKUP_MIRROR_DESTINATION_TYPE = "local"  # "local" | "s3"
DEFAULT_BACKUP_MIRROR_DESTINATION = "/media-mirror"  # container path; mount a host dir here
DEFAULT_BACKUP_MIRROR_THROTTLE_MS = 0  # inter-object sleep (ms) to cap I/O pressure
DEFAULT_BACKUP_MIRROR_S3_ENDPOINT_URL = ""  # empty = real AWS S3; set for MinIO/B2/etc.
DEFAULT_BACKUP_MIRROR_S3_REGION = ""
DEFAULT_BACKUP_MIRROR_S3_BUCKET = ""  # target bucket (must already exist)
DEFAULT_BACKUP_MIRROR_S3_PREFIX = "opentranscribe-media/"  # key prefix within the bucket
DEFAULT_BACKUP_MIRROR_S3_ACCESS_KEY_ID = ""
