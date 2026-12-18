# Trivy ignore policy for `trivy config` over the rendered chart (static.sh, --ignore-policy).
# https://trivy.dev/v0.76/docs/configuration/filtering/#by-rego
# Each rule names ONE finding and gives its reason; anything not named here still fails the check.
package trivy

import rego.v1

default ignore := false

# MinIO writes its config, IAM and healing state under $HOME and the data volume, and its
# supported container runs are writable; it was not proven read-only on a cluster.
ignore if {
	input.ID == "KSV-0014"
	contains(input.Message, "Container 'minio' of StatefulSet")
}

# OpenSearch writes under config/ (keystore, security plugin state), logs/ and tmp inside
# /usr/share/opensearch next to its code, which has no separate volume to mount over.
ignore if {
	input.ID == "KSV-0014"
	contains(input.Message, "Container 'opensearch' of StatefulSet")
}

# OT_ENGINE_INTERNAL_SECRET_FILE holds the PATH of a mounted Secret file
# (/run/secrets/ot_engine_internal_secret), not a secret.
ignore if {
	input.ID == "KSV-0109"
	contains(input.Message, "ConfigMap 'ot-opentranscribe' in")
	contains(input.Message, "OT_ENGINE_INTERNAL_SECRET_FILE")
}

# The minio-init script is the compose entrypoint verbatim (check_parity.py). Its `mc alias set` line
# reads MINIO_ROOT_USER and MINIO_ROOT_PASSWORD from the environment (a Secret via secretKeyRef);
# the only literal is the `minioadmin` fallback of the stock MinIO image, which is public.
ignore if {
	input.ID == "KSV-0109"
	contains(input.Message, "ConfigMap 'ot-opentranscribe-minio-init' in")
	contains(input.Message, "mc alias set")
}
