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

Using your own S3: see [Your own S3: permissions, versioned buckets and shared keys](./s3-permissions.md).

## Known risk: a single-maintainer fork

The pinned Silo image is a fork kept by one maintainer. If that maintainer stops publishing, the
pinned digest keeps working, but security fixes and new S3 behaviour stop arriving, and the image
is not rebuilt from upstream source by us. This is recorded as an accepted risk (issue #775).
The mitigations are the digest pin (the image you run never changes underneath you) and the path to
your own S3 in [Using your own S3](./s3-permissions.md#using-your-own-s3). The plans for the image mirror and for other
stores are in [Object store decision](../developer-guide/object-store-decision.md). Plan for an S3
replacement if you need a vendor-supported object store.

## Licence

Silo is licensed under AGPL-3.0, the same licence as OpenTranscribe. The source is at
[github.com/pgsty/silo](https://github.com/pgsty/silo), and the tag matching the pinned release
is the Corresponding Source for the image. See the `NOTICE` file in the repository root for the
attribution of MinIO and Silo.
