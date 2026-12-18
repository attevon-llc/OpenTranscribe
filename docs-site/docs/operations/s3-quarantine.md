---
title: "Object store security, quarantine and revocation"
description: "Object store security, quarantine and revocation"
---

Part of [Production Deployment & Hardening Guide](./production-deployment.md).

## 5. Object Store Security (Silo / MinIO)

The bundled object store is Silo, a maintained MinIO fork that keeps the `minio` service name and the
`MINIO_*` settings; what it stores and how to check or replace it is in
[Object storage](./object-storage.md).

### Credentials

Set strong root credentials in `.env`:

```bash
MINIO_ROOT_USER=opentranscribe-admin
MINIO_ROOT_PASSWORD=<generate-a-strong-random-password>
```

### Bucket Policy

OpenTranscribe creates a private bucket on startup. Verify the bucket is not publicly accessible
with the `mc` client inside the object store container (it is not installed in the backend image):

```bash
$DC exec minio sh -c 'mc alias set local http://localhost:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" && mc anonymous get local/opentranscribe'
# Should show: "none" (private)
```

`$DC` is `docker compose $(./opentranscribe.sh compose-files 2>/dev/null)`; the media bucket name is
`MEDIA_BUCKET_NAME` (`opentranscribe` by default).

### Encryption at Rest

Server-side encryption (AES-256-GCM) is **on by default**. A production install refuses to start
until `MINIO_KMS_SECRET_KEY` is set, and the object store itself will not start without it. The
installer generates one on a fresh install. That key is a MinIO static key, the evaluation default:
MinIO documents it as for testing only and it cannot be rotated. For production, use MinIO KMS, KES
or S3 SSE-KMS as described in [Object storage](./object-storage.md#encryption-at-rest). To set the
static key by hand in `.env`:

```bash
# Generate a key
echo "opentranscribe-key:$(openssl rand -base64 32)"

# Add to .env
MINIO_KMS_SECRET_KEY=opentranscribe-key:<base64-encoded-key>
MINIO_KMS_AUTO_ENCRYPTION=on
```

**Back the key up with your other secrets**: objects written from then on cannot be read without it.
Objects stored before encryption was turned on stay readable. To keep storing objects unencrypted on
purpose, set `MINIO_KMS_AUTO_ENCRYPTION=off` and `ALLOW_UNENCRYPTED_OBJECT_STORE=true` instead. See
[Upgrading to 0.7.0](./upgrading-to-0-7-0.md#hardened-startup-checks) for what the update checks.

:::note
Object-store encryption covers **media files only**. Transcript text also lives in PostgreSQL and the
OpenSearch index, neither of which has built-in at-rest encryption — protect those with
full-disk encryption (LUKS/dm-crypt) or by placing the data volumes on an encrypted
filesystem. See [Security Hardening](security-hardening.md#data-protection) for the full
data-protection picture, including encrypted backups (`./opentranscribe.sh backup --encrypt`).
:::

### Access Key Rotation

Rotating the root credentials (or any other secret) means recreating the stack, because every service
reads `.env` once when its container is created. The steps, and which services hold which credential,
are in [Runbooks: Credential Rotation](./credential-rotation.md#runbook-credential-rotation).

### Native AWS S3 Backend (alternative to MinIO)

Object storage is not hardwired to the bundled MinIO container. Setting `STORAGE_BACKEND=s3`
targets a real regional AWS S3 endpoint (or any S3-compatible provider via `S3_ENDPOINT_URL`)
instead:

```bash
STORAGE_BACKEND=s3
S3_REGION=us-east-1
S3_USE_IAM_ROLE=true   # default: AWS credential chain (env / EKS-IRSA / ECS task role / EC2 instance metadata) -- no static keys, automatic rotation
```

Set `S3_USE_IAM_ROLE=false` and provide `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` only if the
deployment cannot use the AWS credential chain. `STORAGE_BACKEND=minio` remains the default, and
self-hosted behavior (endpoint, credentials, addressing, presigned-URL rewriting) is unchanged
when it's in effect. Amazon Transcribe, if you use it as an ASR provider, additionally requires `AWS_TRANSCRIBE_BUCKET`
(a private bucket you own, in `AWS_REGION`; there is no default). See
[Environment Variables](../configuration/environment-variables.md#object-storage)
for the full variable reference, including presigned-URL TTL clamping
(`PRESIGNED_URL_MAX_SECONDS`) and the multipart-upload threshold.

:::warning[Quarantine and already-issued media URLs on S3]
On the bundled MinIO backend, quarantining a file immediately revokes presigned media URLs that
were already handed out (a restricted signing identity denies reads of quarantined objects). That
identity is created through MinIO's admin API, which S3 does not have, so on `STORAGE_BACKEND=s3`
an already-issued URL for a quarantined file **stays valid until it expires**. New URLs are never
issued for a quarantined file either way.

Two mitigations, which can be combined:

- **Shorten the window.** `MEDIA_URL_EXPIRE_SECONDS` (default 21600 = 6 h, capped by
  `PRESIGNED_URL_MAX_SECONDS`) is the longest an issued URL can outlive a takedown. Lowering it
  narrows the exposure, at the cost of long recordings needing a fresh URL mid-playback.
- **Enforce revocation with a bucket policy.** Quarantine tags the object `ot-quarantine=true`;
  attach this Deny to the media bucket and S3 rejects reads of tagged objects whoever signed the
  URL:

  ```json
  {
    "Version": "2012-10-17",
    "Statement": [
      {
        "Sid": "DenyQuarantinedReads",
        "Effect": "Deny",
        "Principal": "*",
        "Action": "s3:GetObject",
        "Resource": "arn:aws:s3:::<your-media-bucket>/*",
        "Condition": { "StringEquals": { "s3:ExistingObjectTag/ot-quarantine": "true" } }
      }
    ]
  }
  ```

  Because the Deny applies to every principal, the backend itself also cannot read a quarantined
  file's media (reprocessing, download, export) until it is released.

The bucket policy only enforces a tag that landed. The app's own identity must also be allowed to
read and write object tags, or every takedown leaves issued URLs working (see the permissions
below). See `docs/security/abuse-and-takedown.md` in the repository for the full takedown design.
:::

#### Permissions quarantine needs on S3

Grant these to the identity OpenTranscribe signs with (the IAM role, or the static key when
`S3_USE_IAM_ROLE=false`), in addition to the read, write, delete and list permissions it already
needs for media:

| Action | Resource | Used for |
| --- | --- | --- |
| `s3:GetObjectTagging` | `arn:aws:s3:::<your-media-bucket>/*` | Reading an object's tags before adding or removing `ot-quarantine` (tags are replaced as a whole set, so the others are kept) |
| `s3:PutObjectTagging` | `arn:aws:s3:::<your-media-bucket>/*` | Setting `ot-quarantine=true` on quarantine and clearing it on release, on the original, thumbnail and playback copy |
| `s3:GetBucketPolicy` | `arn:aws:s3:::<your-media-bucket>` | Confirming the Deny above is attached, at startup and on every quarantine |
| `s3:PutObjectLegalHold` | `arn:aws:s3:::<your-media-bucket>/*` | Optional. The storage legal hold placed with a takedown, only on a bucket created with Object Lock |
| `s3:ListBucket` | `arn:aws:s3:::<your-cache-bucket>` | Finding a file's download renders and exports in the cache bucket |
| `s3:DeleteObject` | `arn:aws:s3:::<your-cache-bucket>/*` | Deleting those copies on quarantine (they are rebuilt on demand after a release) |
| `s3:PutObject`, `s3:DeleteObject` | `_opentranscribe/probes/*` in both buckets | The startup probe's throwaway object. A refused delete in the media bucket is logged as a leftover object, not as a missing takedown permission |

`s3:DeleteObjectTagging` is not needed: releasing a file writes the remaining tag set with
`s3:PutObjectTagging`.

The Deny counts as enforcing only when it is unconditional apart from the one tag condition:
`Deny` of `s3:GetObject` (or `s3:Get*`, `s3:*`), to `"*"` or `{"AWS": "*"}`, on `<bucket>/*`,
with exactly `StringEquals s3:ExistingObjectTag/ot-quarantine = "true"`. Anything narrower (an
extra condition, a `Not*` element, a named principal, a prefix resource) is reported as
`enforcement_unverified`, never as enforced.

As statements to add to the identity's policy:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "OpenTranscribeQuarantineTags",
      "Effect": "Allow",
      "Action": ["s3:GetObjectTagging", "s3:PutObjectTagging"],
      "Resource": "arn:aws:s3:::<your-media-bucket>/*"
    },
    {
      "Sid": "OpenTranscribeQuarantinePolicyCheck",
      "Effect": "Allow",
      "Action": "s3:GetBucketPolicy",
      "Resource": "arn:aws:s3:::<your-media-bucket>"
    }
  ]
}
```

At startup on `STORAGE_BACKEND=s3` the backend checks both halves and never refuses to start:

- It reads the bucket policy and logs one WARNING if the Deny is missing or the policy cannot be
  read (naming `s3:GetBucketPolicy` when that is the reason), or INFO if revocation is enforced.
- It writes a small probe object with a per-boot key (`_opentranscribe/probes/<uuid>`), sets and
  clears the quarantine tag on it and deletes it, then lists and deletes a probe in the cache
  bucket. A refused call is an ERROR naming each missing action and its bucket; INFO says the
  identity can do all of it. The probe uses a short-timeout client with no retries.
- Caveats: the probe proves permissions under `_opentranscribe/probes/` only, so an IAM policy
  scoped to other prefixes can pass it and still refuse real objects. On a versioned bucket each
  boot leaves a delete marker there (expire it with a lifecycle rule), and an Object Lock default
  retention can make the probe delete fail. Set `STORAGE_TAG_PROBE_ENABLED=false` to skip it.

#### What a quarantine reports

A quarantine always takes the file down in the database, so every list, page, search and new
URL hides it straight away, even when storage refuses the tag. Whether links that were **already
issued** stop working is reported, never assumed:

- The API response (`POST /api/admin/files/{uuid}/quarantine` and the release route) carries
  `presign_revoked` (or `presign_tag_cleared` on release) and a `media_revocation` object:
  `complete`, a `reason` (`tag_write_failed`, `enforcement_missing`, `enforcement_unverified`,
  `tag_clear_failed`, `copy_removal_failed`), `enforcement` (`presign_identity` on the bundled store, `bucket_policy`, `none`, `unknown`),
  `missing_permissions`, `exposure_seconds` and one entry per object, including each download
  render or export deleted from the cache bucket.
- The organization-admin routes return only `action`, `complete`, `exposure_seconds` and a
  generic `reason` (`revocation_incomplete` or `restore_incomplete`), still with status 200.
- The audit event has outcome `partial` instead of `success`. On a personal file it records the
  same fields; on an organization's file, whose audit log that organization's admins can read
  and export, it records only `complete` and the generic reason, and the storage detail is in
  the backend log.
- The backend logs an ERROR naming the missing actions, and the admin UI shows a warning instead
  of a plain success.

#### Verify that an issued URL stops working

With a test file you are allowed to take down, signed in as an administrator (`$COOKIES` holds
the session cookie, `$CSRF` the CSRF token sent as `X-CSRF-Token`, `$HOST` your site, `$FILE` the
file's UUID). A quarantine takes the request body fields `reason` and exactly one of
`notice_uuid` or `operator_action_reason`, and places a legal hold unless you pass
`"legal_hold": false`; the release body's `clear_legal_hold` defaults to `true`:

```bash
# 1. Issue a media URL and fetch it the way the player does
URL=$(curl -s -b "$COOKIES" "https://$HOST/api/files/$FILE/stream-url?media_type=video" | jq -r .url)
curl -s -o /dev/null -w '%{http_code}\n' -H 'Range: bytes=0-1' "$URL"     # 206

# 2. Quarantine the file; the response must say the URL was revoked
curl -s -b "$COOKIES" -H "X-CSRF-Token: $CSRF" -H 'Content-Type: application/json' \
  -d '{"reason":"revocation check","operator_action_reason":"operator verification"}' \
  "https://$HOST/api/admin/files/$FILE/quarantine" | jq '.presign_revoked, .media_revocation'
                                                                       # true, complete: true
# 3. The SAME URL is now refused
curl -s -o /dev/null -w '%{http_code}\n' -H 'Range: bytes=0-1' "$URL"     # 403

# 4. Release it; the same URL works again
curl -s -b "$COOKIES" -H "X-CSRF-Token: $CSRF" -H 'Content-Type: application/json' \
  -d '{"clear_legal_hold":true}' "https://$HOST/api/admin/files/$FILE/release" \
  | jq '.presign_tag_cleared'                                          # true
curl -s -o /dev/null -w '%{http_code}\n' -H 'Range: bytes=0-1' "$URL"     # 206
```

If step 2 prints `false`, `media_revocation.reason` and `missing_permissions` say what to fix,
and step 3 will still return 206 until you do. The quarantine is audited like any other, so use a
file and a reason you are happy to keep in the history. On the bundled store the same steps work
without any bucket policy, because the restricted signing identity enforces the tag.

:::note[AWS S3's 5 GiB single-PUT ceiling]
MinIO accepts a single-PUT object up to 5 TiB; AWS S3 rejects one above 5 GiB. On
`STORAGE_BACKEND=s3`, uploads above that size are always routed through the multipart path, so
this only affects very large source files, not typical media uploads.
:::

---
