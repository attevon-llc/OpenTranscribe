"""Coded defaults and limits of object storage."""

# =============================================================================
# Presigned-URL revocation (issue #907)
# =============================================================================
# The S3/MinIO object tag key the restricted presign identity's policy Denies
# s3:GetObject on (StringEquals, value STORAGE_QUARANTINE_TAG_VALUE — see
# storage_presign_identity.QUARANTINE_TAG_VALUE for the case-sensitivity note).
# Both the policy builder (storage_presign_identity.build_presign_policy) and
# the tagger (minio_service.write_object_quarantine_tag) import this ONE constant
# rather than hardcoding the string twice.
STORAGE_QUARANTINE_TAG_KEY = "ot-quarantine"
