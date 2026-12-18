#!/bin/sh
# Provisions the engine live-archive user. Generated from the compose minio-init entrypoint
# (docker-compose.yml): the only change is "$$" written as "$"; the parity test compares the two.
set -eu
umask 077
secret="$OT_ARCHIVE_CRED_DIR/secret_key"
access="$OT_ARCHIVE_CRED_DIR/access_key"
if [ ! -s "$secret" ]; then
    head -c 32 /dev/urandom | od -An -v -tx1 | tr -d ' \n' >"$secret.new"
    mv "$secret.new" "$secret"
fi
printf '%s' "$OT_ARCHIVE_USER" >"$access"
# The policy is the user's whole permission set: one s3:PutObject per audio segment under
# live-parts/. No multipart, no abort, no read, no list, no delete; the API assembles and
# deletes the segments with its own credential. Written here, to
# the tmpfs, because a read-only service cannot take an inline `content:` config (Compose:
# `file` is the sole supported option) and a `file:` config would be one more file every
# install path (installer, offline bundle, prod download) must ship beside the compose file.
# The prefix is backend/app/services/live/archive_keys.py's PARTS_ROOT.
cat >"$OT_ARCHIVE_POLICY" <<POLICY
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["s3:PutObject"],
      "Resource": ["arn:aws:s3:::$OT_MEDIA_BUCKET/live-parts/*"]
    }
  ]
}
POLICY
chown "$OT_ENGINE_UID_GID" "$access" "$secret"
chmod 0600 "$access" "$secret"
mc alias set ot "$OT_MINIO_URL" "${MINIO_ROOT_USER:-minioadmin}" "${MINIO_ROOT_PASSWORD:-minioadmin}" >/dev/null
mc admin policy create ot "$OT_ARCHIVE_POLICY_NAME" "$OT_ARCHIVE_POLICY" >/dev/null
mc admin user add ot "$OT_ARCHIVE_USER" "$(cat "$secret")" >/dev/null
mc admin policy attach ot "$OT_ARCHIVE_POLICY_NAME" --user "$OT_ARCHIVE_USER" >/dev/null
# One lifecycle rule on the parts prefix. `ls --json` prints each rule with sorted keys
# (..."ID":"<id>","Filter":{"Prefix":"<p>"}...), so the id is cut out with shell
# expansions: this image has no grep, sed, awk or jq.
mc mb --ignore-existing "ot/$OT_MEDIA_BUCKET" >/dev/null
rules="$(mc ilm rule ls --json "ot/$OT_MEDIA_BUCKET" 2>&1 || true)"
mark="\"Filter\":{\"Prefix\":\"$OT_PARTS_PREFIX\"}"
case "$rules" in
    *"$mark"*)
        head="${rules%%,"$mark"*}"
        rule_id="${head##*'"ID":"'}"
        rule_id="${rule_id%\"}"
        want="\"Expiration\":{\"Days\":$OT_PARTS_EXPIRE_DAYS},\"ID\":\"$rule_id\",$mark,\"NoncurrentVersionExpiration\":{\"NoncurrentDays\":$OT_PARTS_NONCURRENT_DAYS},\"Status\":\"Enabled\""
        case "$rules" in
            *"$want"*) ;;
            *) mc ilm rule edit --id "$rule_id" --prefix "$OT_PARTS_PREFIX" --expire-days "$OT_PARTS_EXPIRE_DAYS" --noncurrent-expire-days "$OT_PARTS_NONCURRENT_DAYS" "ot/$OT_MEDIA_BUCKET" >/dev/null ;;
        esac
        ;;
    *NoSuchLifecycleConfiguration* | *'"Rules":'*)
        mc ilm rule add --prefix "$OT_PARTS_PREFIX" --expire-days "$OT_PARTS_EXPIRE_DAYS" --noncurrent-expire-days "$OT_PARTS_NONCURRENT_DAYS" "ot/$OT_MEDIA_BUCKET" >/dev/null
        ;;
    *)
        echo "minio-init: cannot read the lifecycle rules of $OT_MEDIA_BUCKET: $rules" >&2; exit 1
        ;;
esac
echo "minio-init: $OT_ARCHIVE_USER holds $OT_ARCHIVE_POLICY_NAME"
