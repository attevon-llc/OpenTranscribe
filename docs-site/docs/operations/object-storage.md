---
title: "Object storage (S3): what we use and why"
description: What OpenTranscribe stores in its S3 object store, which bundled store runs, and how to check or replace it.
sidebar_label: "Object storage (S3)"
---

OpenTranscribe keeps uploaded media in an S3-compatible object store. The bundled store runs as
the `minio` service in `docker-compose.yml`, and the image it runs is **Silo**, a maintained fork of
MinIO.

## What OpenTranscribe stores in it

- Your uploaded audio and video files. A file no browser can play is converted on demand by the engine while someone watches it; nothing converted is stored (the engine's cache of it is temporary and is cleared when the file is deleted).
- Thumbnails and other derived media.
- Generated exports (bulk exports expire on a lifecycle rule).
- A cache bucket used by the processing pipeline.

Transcripts, speakers, users and settings live in PostgreSQL, and search data lives in OpenSearch.
Only media and exports are in the object store. Browsers upload and play media through presigned
URLs, so large files do not stream through the API.

## Which store runs

The `minio` service runs `docker.io/pgsty/silo` at a release pinned by digest. Silo is the AGPL-3.0
community fork of MinIO maintained by PGSTY; the image is multi-arch (amd64 and arm64) and pulls
anonymously. It keeps MinIO's interface, so the compose service, the container name
(`opentranscribe-minio`), the `minio:9000` host name that presigned URLs depend on, the `MINIO_*`
settings (`MINIO_ROOT_USER`, `MINIO_ROOT_PASSWORD`, `MINIO_KMS_SECRET_KEY`,
`MINIO_KMS_AUTO_ENCRYPTION`, `MINIO_PORT`, `MINIO_CONSOLE_PORT`), the data volume (`minio_data`, or
your NAS path) and MinIO's on-disk format are all unchanged. Objects written under an older MinIO
image, encrypted ones included, are read as they are. Why the project moved off MinIO, the
alternatives and what other projects chose are in
[Object store decision](../developer-guide/object-store-decision.md).

## Check what you are running

```bash
# The image the service is configured to use
rg -n "image:.*silo" docker-compose.yml

# The image of the running container
docker inspect opentranscribe-minio --format '{{.Config.Image}}'

# The server version
docker compose $(./opentranscribe.sh compose-files 2>/dev/null) exec minio silo --version
```

`./opentranscribe.sh compose-files` prints the compose files your install uses, so the `docker
compose` command above runs against the right stack. A deployment that still shows
`quay.io/minio/minio` has not picked up the current compose file: run `./opentranscribe.sh
update-full`.

## Encryption at rest

The bundled store encrypts every object (recordings, derived assets, live-session archives) with
the key in `MINIO_KMS_SECRET_KEY`. That is a MinIO **static key**: one key, held in `.env`.

**What the static key is for.** It is the evaluation default. MinIO's documentation says static
keys are intended for testing and evaluation only, that they implement only a subset of the KMS
API, and that they cannot create more keys or rotate. It protects the disk contents against
someone who gets the volume or a copy of it, but not against someone who also gets `.env`. For a
home or evaluation install that is a reasonable trade. For a production deployment, use one of
the options below.

**Rotation limits.** You cannot rotate a static key. Changing `MINIO_KMS_SECRET_KEY` makes every
object written under the old key unreadable, so never edit it in place. Back it up when it is
generated: losing it loses the data.

### Production on self-hosted MinIO or Silo

MinIO names MinIO KMS as the recommended key manager for new deployments, and KES as the older
option that is still supported for connecting a third-party key manager (Vault, AWS KMS, and
others). Either gives you named keys, key rotation and an audit trail, and keeps the master key
out of `.env`. Follow MinIO's server-side-encryption and KES pages for the server settings; we
do not wrap them. These settings are MinIO server settings, so check that the pinned Silo build
supports the option you choose before relying on it.

### Production on AWS S3

Set `STORAGE_BACKEND=s3` (see below) and turn on default encryption with SSE-KMS and an S3 Bucket
Key on the bucket. A Bucket Key makes S3 use a short-lived bucket-level key, which AWS says can cut
KMS request cost by up to 99 percent. Keep three things in mind from the AWS documentation:
objects already in the bucket do not use the Bucket Key until you copy them (`CopyObject`); IAM
and KMS key policies that use the object ARN as encryption context must use the bucket ARN
instead; and the application identity needs `kms:GenerateDataKey` and `kms:Decrypt` on the key.
With this setup the key lives in AWS KMS and rotation is the AWS KMS key's own rotation.

### Moving an existing deployment off the static key

There is no in-place key swap, because the old key is needed to read the old objects. Migrate by
copying:

1. Back up `.env` and take a [backup](./backup-restore.md).
2. Stand up the new store (MinIO with KMS/KES configured, or the S3 bucket with SSE-KMS).
3. Copy every object from the old store to the new one through the S3 API, for example
   `mc mirror` or `aws s3 sync`. The old store decrypts on read and the new store encrypts on write.
4. Point `.env` at the new store, start, and check that a recording plays and an export
   downloads.
5. Keep the old volume and its key until you have verified the copy, then retire both.

Sources read: [MinIO server-side encryption settings](https://docs.min.io/aistor/reference/aistor-server/settings/server-side-encryption/),
[MinIO KES settings](https://docs.min.io/community/minio-object-store/reference/minio-server/settings/kes.html),
[AWS S3 Bucket Keys for SSE-KMS](https://docs.aws.amazon.com/AmazonS3/latest/userguide/bucket-key.html).

## Using your own S3

You do not have to use the bundled store. Setting `STORAGE_BACKEND=s3` points OpenTranscribe at
AWS S3, or any S3-compatible provider through `S3_ENDPOINT_URL`:

```bash
STORAGE_BACKEND=s3
S3_REGION=us-east-1
S3_USE_IAM_ROLE=true      # AWS credential chain; set false and supply AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY otherwise
# S3_ENDPOINT_URL=        # only for a non-AWS S3-compatible provider
# S3_CONFIGURE_BUCKET_CORS=false
# S3_CORS_ALLOWED_ORIGINS=
```

The default is `STORAGE_BACKEND=minio`. Two things differ on a non-bundled store: an
already-issued media URL for a quarantined file stays valid until it expires (new URLs are never
issued) unless you attach the quarantine bucket policy and grant the app `s3:GetObjectTagging`,
`s3:PutObjectTagging` and `s3:GetBucketPolicy` on the media bucket
([permissions and a verification recipe](./production-deployment.md#permissions-quarantine-needs-on-s3)),
and server-side encryption at rest is your provider's responsibility. Read
[Production deployment](./production-deployment.md#native-aws-s3-backend-alternative-to-minio) and the
[environment variable reference](../configuration/environment-variables.md#object-storage) before
switching. Switching an existing install means copying its objects into the new store yourself.

### Versioned buckets and deletion permissions

If your bucket has versioning on (object lock, which a legal hold uses, requires it), deleting a
recording has to remove every version of it, not only the current one: a plain delete leaves the
old versions retrievable. OpenTranscribe does this for every delete, erasure, cache purge and
orphan sweep, and reports a delete as failed (naming what is left) when a version survives, for
example one under a legal hold or a retention period. It never sends a governance-bypass header.

Grant the storage identity these actions on the media and cache buckets, in addition to the
`s3:ListBucket`, `s3:GetObject`, `s3:PutObject` and `s3:DeleteObject` it already needs:

| Action | Why |
|---|---|
| `s3:ListBucket` | to find the keys a delete selects and to confirm they are gone |
| `s3:DeleteObject` | to delete the current object |
| `s3:GetBucketVersioning` | to know whether old versions can exist (a versioned answer is cached for five minutes; "off" is never cached) |
| `s3:ListBucketVersions` | to find every version and delete marker of a key |
| `s3:DeleteObjectVersion` | to remove each version |

Without `s3:GetBucketVersioning` and `s3:ListBucketVersions` the delete still runs, but it is
**unverified**: whether old versions remain cannot be known, the server log carries an ERROR, and a
file purge or GDPR erasure records it as partial (`storage_unverified`), never complete. On a bucket
known to be versioned, a refused version listing is reported as a failed delete, because versions
certainly remain. Deleting every version is irreversible, and that includes the orphan sweep.

### One owning row per object key

Every stored object key belongs to exactly one media file, and the database enforces it with
partial unique indexes on `media_file.storage_path`, `thumbnail_path` and `playback_path`
(placeholders and empty values are ignored). Thumbnails of imported URLs are stored per media file
(`user_<id>/file_<id>/thumbnail.jpg`), so they are covered by the orphan sweep like every other
per-file object. Each avatar upload has its own key.

On upgrade the migration checks for duplicates first and never blocks startup. Legacy thumbnails
that two files shared stay with one file and are regenerated for the others in the background. If
two files share an original (`storage_path`), that index is skipped, an error is logged, and
`GET /api/admin/data-integrity/storage/keys` reports the counts. Give each extra file its own copy
with the dry-run-by-default script, then restart (or let the script build the index):

```bash
./opentranscribe.sh shell backend
python -m app.scripts.split_shared_storage_paths            # counts only
python -m app.scripts.split_shared_storage_paths --apply    # copy, repoint, build the index
```

A recording under a legal hold or in quarantine is never repointed: it keeps the original key,
and a second protected recording sharing that key is left as it is and counted in
`skipped_protected` (the index stays skipped). Run the script again once the hold or quarantine
ends.

### Complete IAM policy reference

This section lists every S3 action the backend calls, derived from the code. A unit test
(`backend/tests/unit/tooling/test_s3_iam_docs_cover_code.py`) scans the backend for object-store client
calls and fails when this table or the example policy omits one, so it stays current. The
sections above describe the quarantine and version-delete subsets; this is the full list.

The application uses up to four separate buckets, each with its own identity if you prefer:
the media bucket and cache bucket (the storage identity), an optional backup bucket, an optional
mirror destination, and, only if you enable AWS Transcribe, its temporary bucket. A watch source
pointing at an S3 bucket needs only read access to that bucket (plus `s3:PutObject` if you enable
stitched-file write-back).

| Action | Resource | Used for |
|---|---|---|
| `s3:ListBucket` | bucket | listing keys, bucket existence and reachability probes (`HeadBucket`) |
| `s3:GetObject` | `bucket/*` | reads, downloads, stat/head, presigned download URLs |
| `s3:PutObject` | `bucket/*` | uploads (single and multipart), presigned upload URLs, the startup probe object |
| `s3:AbortMultipartUpload` | `bucket/*` | cleaning up a failed or abandoned multipart upload |
| `s3:DeleteObject` | `bucket/*` | deleting current objects (file delete, cache purge, orphan sweep, backup retention) |
| `s3:ListBucketVersions` | bucket | finding every version and delete marker of a key (versioned buckets) |
| `s3:DeleteObjectVersion` | `bucket/*` | removing each version (versioned buckets); irreversible |
| `s3:GetBucketVersioning` | bucket | knowing whether old versions can exist |
| `s3:GetObjectTagging`, `s3:PutObjectTagging` | `bucket/*` | the quarantine tag and the presigned-URL revocation probe |
| `s3:GetBucketPolicy` | bucket | the quarantine posture check and presign identity check |
| `s3:DeleteBucketPolicy` | bucket | startup removes a public-read bucket policy if one is found |
| `s3:GetLifecycleConfiguration`, `s3:PutLifecycleConfiguration` | bucket | the export-expiry rule and the abort-incomplete-multipart rule (best-effort: a refusal is logged, uploads continue) |
| `s3:PutBucketCORS` | bucket | browser-upload CORS, only when `S3_CONFIGURE_BUCKET_CORS=true` |
| `s3:CreateBucket` | bucket | creating a missing bucket at startup, and AWS Transcribe's temporary bucket |
| `s3:PutObjectLegalHold` | `bucket/*` | optional best-effort legal hold, Object Lock buckets only |

Example policy for the storage identity on the media and cache buckets. Replace the bucket names;
drop statements for features you do not use (for example the versioning and legal-hold actions on
an unversioned bucket, `s3:PutBucketCORS` and `s3:CreateBucket` if you create and configure the
buckets yourself):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "BucketLevel",
      "Effect": "Allow",
      "Action": [
        "s3:ListBucket",
        "s3:ListBucketVersions",
        "s3:GetBucketVersioning",
        "s3:GetBucketPolicy",
        "s3:DeleteBucketPolicy",
        "s3:GetLifecycleConfiguration",
        "s3:PutLifecycleConfiguration",
        "s3:PutBucketCORS",
        "s3:CreateBucket"
      ],
      "Resource": [
        "arn:aws:s3:::<your-media-bucket>",
        "arn:aws:s3:::<your-cache-bucket>"
      ]
    },
    {
      "Sid": "ObjectLevel",
      "Effect": "Allow",
      "Action": [
        "s3:GetObject",
        "s3:PutObject",
        "s3:AbortMultipartUpload",
        "s3:DeleteObject",
        "s3:DeleteObjectVersion",
        "s3:GetObjectTagging",
        "s3:PutObjectTagging",
        "s3:PutObjectLegalHold"
      ],
      "Resource": [
        "arn:aws:s3:::<your-media-bucket>/*",
        "arn:aws:s3:::<your-cache-bucket>/*"
      ]
    }
  ]
}
```

Minimal variants:

- **Plain storage, unversioned bucket, buckets pre-created:** `s3:ListBucket` on the bucket and
  `s3:GetObject`, `s3:PutObject`, `s3:AbortMultipartUpload`, `s3:DeleteObject` on `bucket/*`.
  Lifecycle rules and CORS are then your responsibility.
- **Add versioned-bucket deletes:** `s3:GetBucketVersioning`, `s3:ListBucketVersions` on the
  bucket and `s3:DeleteObjectVersion` on `bucket/*`.
- **Add quarantine enforcement:** `s3:GetObjectTagging`, `s3:PutObjectTagging` on `bucket/*` and
  `s3:GetBucketPolicy` on the bucket, plus the deny policy described in
  [Production deployment](./production-deployment.md#permissions-quarantine-needs-on-s3).
- **Backup bucket:** `s3:ListBucket`, `s3:GetObject`, `s3:PutObject`, `s3:AbortMultipartUpload`,
  `s3:DeleteObject` (retention pruning) on that bucket only.
- **Watch source or mirror destination:** `s3:ListBucket` and `s3:GetObject` to read a source;
  `s3:PutObject` and `s3:AbortMultipartUpload` on a mirror destination or a write-back source.
- **Splitting shared object keys (`split_shared_storage_paths --apply`):** a server-side copy,
  so `s3:GetObject` and `s3:PutObject` on the media bucket's `bucket/*`.
- **AWS Transcribe temporary bucket:** `s3:CreateBucket` (only if the app should create it),
  `s3:ListBucket`, `s3:PutObject`, `s3:GetObject`, `s3:DeleteObject`.

This policy has not been run through the IAM policy simulator against a live AWS bucket; validate
it in your account before relying on it.

## Known risk: a single-maintainer fork

The pinned Silo image is a fork kept by one maintainer. If that maintainer stops publishing, the
pinned digest keeps working, but security fixes and new S3 behaviour stop arriving, and the image
is not rebuilt from upstream source by us. This is recorded as an accepted risk (issue #775).
The mitigations are the digest pin (the image you run never changes underneath you) and the path to
your own S3 in [Using your own S3](#using-your-own-s3). The plans for the image mirror and for other
stores are in [Object store decision](../developer-guide/object-store-decision.md). Plan for an S3
replacement if you need a vendor-supported object store.

## Licence

Silo is licensed under AGPL-3.0, the same licence as OpenTranscribe. The source is at
[github.com/pgsty/silo](https://github.com/pgsty/silo), and the tag matching the pinned release
is the Corresponding Source for the image. See the `NOTICE` file in the repository root for the
attribution of MinIO and Silo.
