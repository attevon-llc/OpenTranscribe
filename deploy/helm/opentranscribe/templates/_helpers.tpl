{{/*
Names, labels, images, security contexts and the shared tables of the chart.
Helm best practices: https://helm.sh/docs/chart_best_practices/templates/ and
https://helm.sh/docs/chart_best_practices/labels/
*/}}

{{- define "opentranscribe.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "opentranscribe.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "opentranscribe.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* Selector labels. Context: dict "root" . "component" "<name>" */}}
{{- define "opentranscribe.selectorLabels" -}}
app.kubernetes.io/name: {{ include "opentranscribe.name" .root }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{/* Full label set. Context: dict "root" . "component" "<name>" */}}
{{- define "opentranscribe.labels" -}}
helm.sh/chart: {{ include "opentranscribe.chart" .root }}
{{ include "opentranscribe.selectorLabels" . }}
app.kubernetes.io/version: {{ .root.Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .root.Release.Service }}
app.kubernetes.io/part-of: opentranscribe
{{- with .root.Values.commonLabels }}
{{ toYaml . }}
{{- end }}
{{- end -}}

{{- define "opentranscribe.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{- default (include "opentranscribe.fullname" .) .Values.serviceAccount.name -}}
{{- else -}}
{{- default "default" .Values.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{/* A first-party image reference. Context: dict "root" . "repo" "<image.backend>" */}}
{{- define "opentranscribe.image" -}}
{{- printf "%s/%s/%s:%s" .root.Values.image.registry .root.Values.image.namespace .repo (default .root.Chart.AppVersion .root.Values.image.tag) -}}
{{- end -}}

{{- define "opentranscribe.secretName" -}}
{{- if .Values.testSecret.create -}}
{{- printf "%s-test" (include "opentranscribe.fullname" .) -}}
{{- else -}}
{{- required "set existingSecret (or testSecret.create for a test install)" .Values.existingSecret -}}
{{- end -}}
{{- end -}}

{{/* Host and port of a data service: the in-chart Service, or the external endpoint. Context: dict "root" . "svc" "postgres" */}}
{{- define "opentranscribe.host" -}}
{{- $v := index .root.Values .svc -}}
{{- if $v.enabled -}}{{ .svc }}{{- else -}}{{ required (printf "%s.external.host is required when %s.enabled is false" .svc .svc) $v.external.host }}{{- end -}}
{{- end -}}

{{- define "opentranscribe.port" -}}
{{- $v := index .root.Values .svc -}}
{{- if $v.enabled -}}{{ get (dict "postgres" "5432" "redis" "6379" "minio" "9000" "opensearch" "9200") .svc }}{{- else -}}{{ $v.external.port }}{{- end -}}
{{- end -}}

{{/* One container security context. Context: dict "readOnly" bool */}}
{{- define "opentranscribe.containerSecurity" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: {{ .readOnly | default false }}
capabilities:
  drop: ["ALL"]
{{- end -}}

{{/* Pod security. Context: dict "user" int "group" int "fsGroup" int */}}
{{- define "opentranscribe.podSecurity" -}}
runAsNonRoot: true
runAsUser: {{ .user }}
runAsGroup: {{ .group }}
fsGroup: {{ .fsGroup }}
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{/* Pod settings every pod shares. Context: dict "root" . "placement" bool (false for the engine) */}}
{{- define "opentranscribe.podCommon" -}}
serviceAccountName: {{ include "opentranscribe.serviceAccountName" .root }}
automountServiceAccountToken: false
{{- with .root.Values.imagePullSecrets }}
imagePullSecrets:
{{- range $name, $_ := . }}
  - name: {{ $name }}
{{- end }}
{{- end }}
{{- if .placement }}
{{- with .root.Values.nodeSelector }}
nodeSelector:
{{ toYaml . | indent 2 }}
{{- end }}
{{- include "opentranscribe.tolerations" .root.Values.tolerations | nindent 0 }}
{{- end }}
{{- end -}}

{{- define "opentranscribe.podAnnotations" -}}
{{- with .Values.podAnnotations }}
annotations:
{{ toYaml . | indent 2 }}
{{- end }}
{{- end -}}

{{/* Env entries that name a Secret key. Context: dict "name" ENV "key" KEY "root" . */}}
{{- define "opentranscribe.secretEnv" -}}
- name: {{ .name }}
  valueFrom:
    secretKeyRef:
      name: {{ include "opentranscribe.secretName" .root }}
      key: {{ .key }}
{{- end -}}

{{/* envFrom of every backend-image pod: the chart ConfigMap and the Secret. */}}
{{- define "opentranscribe.backendEnvFrom" -}}
- configMapRef:
    name: {{ include "opentranscribe.fullname" . }}
- secretRef:
    name: {{ include "opentranscribe.secretName" . }}
{{- end -}}

{{/* Extra credentials an operator maps with secretEnv: setting name to key in the Secret. */}}
{{- define "opentranscribe.extraSecretEnv" -}}
{{- range $setting, $key := .Values.secretEnv }}
- name: {{ $setting }}
  valueFrom:
    secretKeyRef:
      name: {{ include "opentranscribe.secretName" $ }}
      key: {{ $key }}
{{- end }}
{{- end -}}

{{/*
The mount catalog: key to volume, path, optional sub-path of the models claim, read-only.
Volumes are named after their claim kind; volumesFor emits each volume once.
*/}}
{{- define "opentranscribe.mountCatalog" -}}
{{- dict
  "hf" (dict "volume" "models" "path" "/home/appuser/.cache/huggingface" "subPath" "huggingface")
  "synonyms" (dict "volume" "models" "path" "/search-synonyms" "subPath" "opensearch-synonyms")
  "blocklist" (dict "volume" "models" "path" "/app/models/password-blocklist" "subPath" "password-blocklist" "readOnly" true)
  "licences" (dict "volume" "models" "path" "/model-licences" "subPath" "engine/licences")
  "engineModels" (dict "volume" "models" "path" "/models/engine" "subPath" "engine" "readOnly" true)
  "scratch" (dict "volume" "scratch" "path" "/scratch/opentranscribe")
  "appData" (dict "volume" "app-data" "path" "/app/data")
  "auditLogs" (dict "volume" "audit-logs" "path" "/var/log/opentranscribe")
  | toJson -}}
{{- end -}}

{{/* volumeMounts for a list of catalog keys. Context: list of keys */}}
{{- define "opentranscribe.mountsFor" -}}
{{- $cat := include "opentranscribe.mountCatalog" . | fromJson -}}
{{- range . }}
{{- $m := get $cat . }}
- name: {{ $m.volume }}
  mountPath: {{ $m.path }}
  {{- with $m.subPath }}
  subPath: {{ . }}
  {{- end }}
  {{- if $m.readOnly }}
  readOnly: true
  {{- end }}
{{- end }}
{{- end -}}

{{/* volumes for a list of catalog keys. Context: dict "root" . "keys" list */}}
{{- define "opentranscribe.volumesFor" -}}
{{- $cat := include "opentranscribe.mountCatalog" .keys | fromJson -}}
{{- $seen := dict -}}
{{- $fullname := include "opentranscribe.fullname" .root -}}
{{- range .keys }}
{{- $vol := (get $cat .).volume }}
{{- if not (hasKey $seen $vol) }}
{{- $_ := set $seen $vol true }}
- name: {{ $vol }}
  persistentVolumeClaim:
    claimName: {{ include "opentranscribe.claimName" (dict "root" $.root "volume" $vol) }}
{{- end }}
{{- end }}
{{- end -}}

{{/*
The engine's read-only shared model claim, beside "engineModels", for a pod that embeds search text:
with engine.models.sharedExistingClaim set, the engine's set directories are links into
/models/engine-shared (link-models), so the search embedder's tokenizer.json resolves only where
that claim is mounted at the same path. Context: dict "root" . "keys" list. Emits nothing otherwise.
*/}}
{{- define "opentranscribe.engineSharedMount" -}}
{{- if and (has "engineModels" .keys) .root.Values.engine.models.sharedExistingClaim }}
- name: models-shared
  mountPath: /models/engine-shared
  readOnly: true
{{- end }}
{{- end -}}

{{- define "opentranscribe.engineSharedVolume" -}}
{{- if and (has "engineModels" .keys) .root.Values.engine.models.sharedExistingClaim }}
- name: models-shared
  persistentVolumeClaim:
    claimName: {{ .root.Values.engine.models.sharedExistingClaim | quote }}
    readOnly: true
{{- end }}
{{- end -}}

{{- define "opentranscribe.claimName" -}}
{{- if and (eq .volume "models") .root.Values.sharedStorage.modelsExistingClaim -}}
{{- .root.Values.sharedStorage.modelsExistingClaim -}}
{{- else -}}
{{- printf "%s-%s" (include "opentranscribe.fullname" .root) .volume -}}
{{- end -}}
{{- end -}}

{{/* The secret files of an S or L pod. Context: dict "root" . "live" bool */}}
{{- define "opentranscribe.secretFilesVolume" -}}
- name: secret-files
  secret:
    secretName: {{ include "opentranscribe.secretName" .root }}
    defaultMode: 0440
    {{- if .live }}
    optional: true
    {{- end }}
    items:
      - key: ot_engine_internal_secret
        path: ot_engine_internal_secret
      {{- if .live }}
      - key: ot_live_token_key
        path: ot_live_token_key
      {{- end }}
{{- end -}}

{{/* The scratch keys of every pod that runs the backend image. */}}
{{- define "opentranscribe.backendScratch" -}}
{{- list "tmp" "apptemp" "usercache" | toJson -}}
{{- end -}}

{{/*
Writable scratch for read-only root filesystems: one emptyDir per path, named scratch-<key>.
Keys and the paths each image writes at runtime (evidence per key):
  tmp         /tmp: temp files, the Celery metrics multiprocess dir (tempfile.mkdtemp), the beat schedule
  apptemp     /app/temp: settings.TEMP_DIR of the backend image (downloads, stitched media)
  usercache   /home/appuser/.cache: yt-dlp and library caches; the huggingface mount sits inside it
  nginxcache  /var/cache/nginx: nginx's client-body and proxy temp paths
  run         /run: nginx.pid (/var/run is a symlink to it)
  nginxconf   /etc/nginx/conf.d: the official image renders its templates here at start
  flowerauth  /etc/nginx/flower-auth: 15-flower-basic-auth.sh writes authorization.conf at start
  pgrun       /var/run/postgresql: the Unix socket and lock file
*/}}
{{- define "opentranscribe.scratchPaths" -}}
{{- dict
  "tmp" "/tmp"
  "apptemp" "/app/temp"
  "usercache" "/home/appuser/.cache"
  "nginxcache" "/var/cache/nginx"
  "run" "/run"
  "nginxconf" "/etc/nginx/conf.d"
  "flowerauth" "/etc/nginx/flower-auth"
  "pgrun" "/var/run/postgresql"
  | toJson -}}
{{- end -}}

{{/* volumeMounts of the scratch emptyDirs for a list of keys. Context: list of keys */}}
{{- define "opentranscribe.scratchMounts" -}}
{{- $paths := include "opentranscribe.scratchPaths" . | fromJson -}}
{{- range . }}
- name: scratch-{{ . }}
  mountPath: {{ get $paths . }}
{{- end }}
{{- end -}}

{{/* The scratch emptyDir volumes for a list of keys. Context: list of keys */}}
{{- define "opentranscribe.scratchVolumes" -}}
{{- range . }}
- name: scratch-{{ . }}
  emptyDir: {}
{{- end }}
{{- end -}}

{{- define "opentranscribe.secretFilesMount" -}}
- name: secret-files
  mountPath: /run/secrets
  readOnly: true
{{- end -}}

{{/* Wait for the schema: the compose depends_on of migrate and backend, as one probe the kubelet retries. */}}
{{- define "opentranscribe.waitSchema" -}}
- name: wait-schema
  image: {{ include "opentranscribe.image" (dict "root" . "repo" .Values.image.backend) }}
  imagePullPolicy: {{ .Values.image.pullPolicy }}
  command: ["python3", "-I", "/app/scripts/http_probe.py", "--max-time", "4", "http://backend:8080/health/ready"]
  securityContext:
    {{- include "opentranscribe.containerSecurity" (dict "readOnly" true) | nindent 4 }}
{{- end -}}

{{/*
The worker table: one row per Celery worker (compose services celery-worker to
celery-embedding-worker). Queues and hostnames come from docker-compose.yml and the generated
queue map (docs-site/docs/developer-guide/queue-map.md). Fields: key (the replicas.* and
concurrency.* name), name (workload suffix), queues, hostname, startSeconds, pool (empty means
prefork), concurrency (fixed, when no concurrency.* value), maxTasks, mounts (catalog keys),
nice, overflow (DB_MAX_OVERFLOW), extraEnv.
*/}}
{{- define "opentranscribe.workers" -}}
{{- list
  (dict "key" "workerGpu" "name" "worker-gpu" "queues" "gpu" "hostname" "gpu-transcription" "startSeconds" 120 "pool" "threads" "maxTasks" "100000" "mounts" (list "hf" "scratch") "overflow" "3")
  (dict "key" "workerDownload" "name" "worker-download" "queues" "download" "hostname" "media-downloader" "startSeconds" 120 "maxTasks" "10" "mounts" (list "hf") "overflow" "0")
  (dict "key" "workerCpu" "name" "worker-cpu" "queues" "cpu,utility,voiceprint-upgrade" "hostname" "cpu-processor" "startSeconds" 120 "maxTasks" "20" "mounts" (list "hf" "scratch" "appData" "auditLogs" "engineModels") "overflow" "0")
  (dict "key" "workerRedaction" "name" "worker-redaction" "queues" "redaction" "hostname" "redaction" "startSeconds" 120 "pool" "threads" "maxTasks" "200" "mounts" (list) "nice" "10" "overflow" "3" "extraEnv" (dict "PRELOAD_REDACTION_MODELS" "true"))
  (dict "key" "workerCloudAsr" "name" "worker-cloud-asr" "queues" "cloud-asr,engine" "hostname" "cloud-asr" "startSeconds" 120 "maxTasks" "50" "mounts" (list "scratch") "overflow" "0")
  (dict "key" "workerNlp" "name" "worker-nlp" "queues" "nlp,celery" "hostname" "ai-nlp" "startSeconds" 120 "maxTasks" "50" "mounts" (list "engineModels") "overflow" "0")
  (dict "key" "workerEmbedding" "name" "worker-embedding" "queues" "embedding" "hostname" "search-indexer" "startSeconds" 120 "concurrency" "1" "maxTasks" "500" "mounts" (list "hf" "scratch" "engineModels") "overflow" "0")
  | toJson -}}
{{- end -}}

{{/* A generated secret value kept across upgrades. Context: dict "old" data "key" K "fresh" V */}}
{{- define "opentranscribe.keep" -}}
{{- if hasKey .old .key -}}{{ get .old .key | b64dec }}{{- else -}}{{ .fresh }}{{- end -}}
{{- end -}}

{{/* StatefulSet claim retention (stable from Kubernetes 1.32). */}}
{{- define "opentranscribe.retention" -}}
persistentVolumeClaimRetentionPolicy:
  whenDeleted: {{ ternary "Retain" "Delete" .Values.persistence.keepOnUninstall }}
  whenScaled: Retain
{{- end -}}

{{/*
Startup, readiness and liveness probes from one handler (the compose health check). The startup
probe polls every 5 s for "start" seconds. A compose start_period only delays the unhealthy mark, but
a failed startup probe kills the container
(https://kubernetes.io/docs/concepts/configuration/liveness-readiness-startup-probes/), so a slow
boot (a node starting every pod at once) would loop. Every backend-image process (API, workers,
beat, internal-rpc, Flower) therefore gets at least 120 s, the GPU and CPU workers' value; no boot
time has been measured on a cluster yet (test_helm_startup_probes.py). Context: dict "handler" map
"start" seconds "period" s "timeout" s "retries" n
*/}}
{{- define "opentranscribe.probes" -}}
startupProbe:
  {{- toYaml .handler | nindent 2 }}
  periodSeconds: 5
  timeoutSeconds: {{ .timeout }}
  failureThreshold: {{ div (int .start) 5 | max 1 }}
readinessProbe:
  {{- toYaml .handler | nindent 2 }}
  periodSeconds: {{ .period }}
  timeoutSeconds: {{ .timeout }}
  failureThreshold: {{ .retries }}
livenessProbe:
  {{- toYaml .handler | nindent 2 }}
  periodSeconds: {{ .period }}
  timeoutSeconds: {{ .timeout }}
  failureThreshold: {{ .retries }}
{{- end -}}

{{/* A tolerations list from a map of name to toleration. Context: the map */}}
{{- define "opentranscribe.tolerations" -}}
{{- if . }}
tolerations:
{{- range $name, $t := . }}
  - {{ toYaml $t | nindent 4 | trim }}
{{- end }}
{{- end }}
{{- end -}}
