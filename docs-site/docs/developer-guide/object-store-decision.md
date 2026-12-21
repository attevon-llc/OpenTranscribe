---
title: "Decision: the bundled object store"
description: Architecture decision record for replacing MinIO with Silo as OpenTranscribe's bundled S3 store in 0.6.0.
---

Status: accepted, 2026-10-31. Revisit: 2027-04-30 (six months).

For operators, see [Object storage](../operations/object-storage.md).

## Context

OpenTranscribe bundles MinIO as its S3 store (service `minio`, volume `minio_data`, `MINIO_*`
settings). By 2026-10-31:

- MinIO's Docker Hub images were gone, and `quay.io/minio/minio` refused anonymous pulls. A fresh
  install could not start.
- The `minio/minio` repository is archived and source-only.
- The last community release line carries published HIGH-severity advisories whose fixes exist
  only in the commercial AIStor line and in forks.
- Existing installs hold user media, often encrypted at rest with MinIO's KMS auto-encryption, so
  any change must not move or rewrite that data.

The S3 data plane OpenTranscribe uses (put/get, range reads, presigned GET and PUT, browser-side
multipart, prefix lifecycle, tagging) is portable. Three things are tied to the MinIO lineage: the
restricted presign identity created through MinIO's admin API, KMS-encrypted data at rest, and
small operational dependencies (`/minio/health/live`, `mc` in the container).

## Why Silo

Silo is a maintained fork of MinIO with an anonymous multi-arch pull, the same environment
variables, routes, admin API and on-disk format, and release notes that describe fixes for the
advisories above. Mirroring the old MinIO image would re-ship those unpatched HIGH advisories, so it
stays an emergency fallback only.

## Decision

The `minio` service runs the pinned Silo image (the exact tag and digest are in
`docker-compose.yml`). The service name, volume, ports and environment are unchanged, so existing
installs upgrade without moving any data.

Follow-up work, not yet done:

1. Mirror the pinned Silo digest into our own Docker Hub namespace under a non-"minio" name.
2. Make the backend S3-generic by putting the presign identity behind an interface.

## Consequences

- No `.env` change and no data copy for operators. The upgrade notes ask for a database backup and
  a media backup or snapshot first.
- Pull and offline-package image references change (`docker-compose.yml`, offline docs and
  scripts).
- We depend on a fork with a small maintainer base until the mirror and the S3-generic work land.
- Downgrading to old MinIO on a volume Silo has used is not guaranteed safe. Rollback means
  restoring a volume snapshot.
- AGPL attribution for MinIO and Silo is recorded in `NOTICE`.

## Risks

- **One dominant maintainer.** The large majority of Silo's commits since the fork are from one
  person, who says so plainly. The project commits to releases every one to two months and to
  public notice plus archiving if maintenance stops for six months. Mitigation: mirror the image
  into our namespace and keep a copy of the source for the pinned tag.
- **In-place compatibility.** The claim comes from PGSTY's documentation; upgrade notes ask for a
  backup first for that reason.

## Revisit

Revisit on 2027-04-30, or sooner if Silo misses its release cadence, publishes an unfixed HIGH
advisory, or archives the repository.
