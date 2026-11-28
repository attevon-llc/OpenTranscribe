---
sidebar_position: 14
title: "Decision: the bundled object store"
description: Architecture decision record for replacing MinIO with Silo as OpenTranscribe's bundled S3 store in 0.6.0.
---

# Decision record: the bundled object store

Status: accepted, 2026-10-31. Revisit: 2027-04-30 (six months).

Evidence lives in two research reports in the repository:
[`docs/design/s3_object_store_alternatives_v060.md`](https://github.com/attevon-llc/OpenTranscribe/blob/master/docs/design/s3_object_store_alternatives_v060.md)
(registry probes, feature inventory, options) and
[`docs/design/s3_object_store_adoption_survey.md`](https://github.com/attevon-llc/OpenTranscribe/blob/master/docs/design/s3_object_store_adoption_survey.md)
(what other projects did). For operators, see [Object storage](../operations/object-storage.md).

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

## Options considered

| Option | Summary | Verdict |
|---|---|---|
| **Silo** (PGSTY fork of MinIO) | Anonymous multi-arch pull, same env, routes, admin API and on-disk format. Release notes describe fixes for the advisories. | **Chosen** |
| Mirror the old MinIO image | Minutes of work, no data risk. | Rejected: ships the unpatched HIGH advisories. Emergency fallback only |
| Build old MinIO from source | Fixes one advisory only. | Rejected: worse than Silo at higher maintenance |
| Chainguard MinIO | Company-staffed security fork. Free tier has `latest` only, runs as UID 65532, no curl. | Fallback. Needs compose and data-ownership changes |
| SeaweedFS | Apache-2.0, very active, widely adopted. No MinIO admin API, no in-place read of MinIO data. | Long-term candidate, not for 0.6.0 |
| RustFS | Apache-2.0, easy to run. MinIO-format compatibility is preview and cannot read encrypted objects. Many 2026 advisories. CLA allows relicensing. | Not chosen |
| Garage | No object tagging, bucket policy or object lock. | Rejected: would disable takedown revocation and legal holds |
| Ceph RGW | Full S3 feature set. Cluster-shaped footprint. | Rejected: wrong size for a single-box app |
| versitygw | POSIX gateway with its own IAM. Lifecycle and tag-policy support unverified. | Not chosen |
| AIStor Free | Proprietary licence-key gated edition. | Rejected: not redistributable inside an AGPL product |

Zenko CloudServer (no arm64), LocalStack (a test emulator), Apache Ozone (multi-service JVM) and
the Bitnami image (gone) were also disqualified. Full table with image refs and probe results:
the alternatives report, section 2.

Projects that must keep their data in place mostly chose a patched MinIO fork. Every project that
left the MinIO on-disk format copied its data side by side into a new volume; none did it in place.
The per-project evidence is in the adoption survey linked above.

## Decision

The `minio` service runs the pinned Silo image (the exact tag and digest are in
`docker-compose.yml`). The service name, volume, ports and environment are unchanged, so existing
installs upgrade without moving any data.

Follow-up work, not yet done:

1. Mirror the pinned Silo digest into our own Docker Hub namespace under a non-"minio" name.
2. Make the backend S3-generic by putting the presign identity behind an interface.
3. Evaluate SeaweedFS as a non-MinIO default. Any move is an API-copy migration into a new volume,
   never in place.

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
- **Why not mirror the old image.** It is the fastest fix and carries no data risk, but it
  re-ships published HIGH advisories that have no community fix. It stays an emergency fallback
  only.
- **Fallback if Silo stalls.** Chainguard maintains a company-staffed public fork
  (`chainguard-forks/minio`) of the same on-disk format with the same advisory fixes. Its tags are
  public AGPL source, so we could build it ourselves.
- **In-place compatibility.** The claim comes from PGSTY's documentation; upgrade notes ask for a
  backup first for that reason.

If SeaweedFS is evaluated as the long-term default, the adoption survey lists the caveats to plan for
(anonymous default, telemetry default, `/tmp` data directory, space reclamation, no in-place
migration from MinIO).

## Revisit

Revisit on 2027-04-30, or sooner if Silo misses its release cadence, publishes an unfixed HIGH
advisory, or archives the repository.
