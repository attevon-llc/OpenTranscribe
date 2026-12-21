---
title: "Production Deployment & Hardening Guide"
description: Production deployment checklist, hardening, and best practices
sidebar_label: "Production Deployment"
---

A production deployment: preparation, compose files, TLS, network exposure, headers, secrets, health checks and startup.

:::info[Installed deployment or git checkout?]
An installed deployment (the one-line installer) is run with `./opentranscribe.sh` (`start`, `stop`, `restart`, `status`, `logs`, `update`, `backup`). A git checkout has `./opentr.sh`, which takes the same jobs plus build and test options: `./opentr.sh start prod` starts the production stack with Docker Hub images, and `./opentr.sh start prod --build` builds them from source first. Commands below lead with `./opentranscribe.sh`.
:::

## Production Network Architecture

Only NGINX (ports 80 and 443) is exposed to the network. The backend, frontend, PostgreSQL, Redis, the object store (Silo), OpenSearch, Flower, the Celery workers and `ot-engine` (with the one-shot `migrate` job and the engine's internal RPC service) talk over the internal Docker bridge network. NGINX proxies `/` to the frontend, `/api/` and `/api/ws` to the backend, and `/flower/` and `/minio/` to their services. The service and port inventory is [Ports, services and proxy routes](../configuration/ports-and-services.md); the compose files are in [Deployment configuration](./deployment-configuration.md).

## 1. Pre-Deployment Checklist

### Production `.env`

Start from `.env.example` (the installer does this and generates the secrets). A production install must set `JWT_SECRET_KEY`, `ENCRYPTION_KEY`, `POSTGRES_USER`/`POSTGRES_PASSWORD`/`POSTGRES_DB`, `MINIO_ROOT_USER`/`MINIO_ROOT_PASSWORD`, `REDIS_PASSWORD`, `FLOWER_PASSWORD` (startup refuses an unset or default value), `MINIO_KMS_SECRET_KEY` (back it up; the object store will not start without it) and `NGINX_SERVER_NAME`; generation commands are in [Secrets Management](#11-secrets-management). PostgreSQL tuning variables are in [Harden PostgreSQL, Redis and OpenSearch](./hardening-data-stores.md#postgresql-tuning). PostgreSQL, Redis, the object store and OpenSearch publish on `127.0.0.1` only (see [Restricting Exposed Ports](#restricting-exposed-ports)).

### Hardware Verification

Sizes are in [Hardware requirements](../installation/hardware-requirements.md); API capacity and memory per worker are in [Scaling and sizing](./scaling-and-sizing.md). Check the GPU with `nvidia-smi` and `docker run --rm --gpus all nvidia/cuda:12.1.0-base-ubuntu22.04 nvidia-smi`.

### DNS and Domain

Point your domain at the server's public IP with an A record (`dig +short transcribe.example.com`). For internal or homelab deployments use local DNS or hosts files ([NGINX Setup](../configuration/nginx-setup.md)).

### SSL/TLS Certificates

For a public deployment use Let's Encrypt (install certbot, then `certbot certonly --standalone -d transcribe.example.com`) and point `NGINX_CERT_FILE` and `NGINX_CERT_KEY` in `.env` at `fullchain.pem` and `privkey.pem` under `/etc/letsencrypt/live/<domain>/`. For an internal deployment run `./scripts/ops/generate-ssl-cert.sh opentranscribe.local --auto-ip`. Renewal and the NGINX variables are in [NGINX Setup](../configuration/nginx-setup.md).

### Pre-Download AI Models

`./opentranscribe.sh download-models` downloads and verifies the engine's pinned model sets (several GB; transcription, speaker detection, embeddings, reranking, redaction) and the NLTK corpora into `${MODEL_CACHE_DIR:-./models}/`, which matters most for air-gapped or slow networks. Every set is ungated: no Hugging Face account or token is needed.

## 2. Production Docker Compose

### Compose File Stack

The base `docker-compose.yml` is combined with `deploy/compose/docker-compose.prod.yml` (Docker Hub images and pull policies) and, when `NGINX_SERVER_NAME` is set, `deploy/compose/docker-compose.nginx.yml`. The one-shot `migrate` service applies database migrations before `backend` and the workers start. The scripts add hardware overlays (GPU, CPU-only, lite, offline, NAS, database roles, monitoring, PKI) when their conditions hold; the table is in [Deployment configuration](./deployment-configuration.md), and `./opentranscribe.sh compose-files` prints the chain your install resolved.

### Starting Production

`./opentranscribe.sh start` selects the compose files, checks the required secrets and model-cache permissions, and starts all services in order (from a checkout: `./opentr.sh start prod`, with `--build` to build from source). To run a Compose command against the same files use `docker compose $(./opentranscribe.sh compose-files 2>/dev/null) <command>`.

`start`, `restart` and `update` wait until every service is healthy (`docker compose up --wait`, up to 900 seconds), then remove the containers of finished one-shot jobs (`migrate`, `minio-init`), after appending each job's log to `logs/<service>.log` beside `.env`. A failed job, or a start that never became healthy, keeps its container so `./opentranscribe.sh logs migrate` shows the cause. Set `OT_KEEP_ONESHOT_CONTAINERS=true` in `.env` to keep the finished containers.

### Restart Policies and Security Options

Long-running services use `restart: always` (the `migrate` job uses `restart: "no"`), so containers return after crashes and host reboots when the Docker daemon is enabled at boot. Every service sets `security_opt: [no-new-privileges:true]`.

## 3. Reverse Proxy and SSL/TLS

NGINX is the single entry point, terminating TLS from `nginx/site.conf.template` (rendered with `envsubst` at container start). It allows TLS 1.2 and 1.3 only, sends HSTS for one year, keeps `client_max_body_size 10m` by default and gives only the upload locations (`location = /api/files`, `/s3/`, `/minio/`) `15G`, matching the `MAX_UPLOAD_BYTES` default. The variables (`NGINX_SERVER_NAME`, `NGINX_HTTP_PORT`, `NGINX_HTTPS_PORT`, `NGINX_CERT_FILE`, `NGINX_CERT_KEY`), Let's Encrypt renewal and troubleshooting are in [NGINX Setup](../configuration/nginx-setup.md). `NGINX_SERVER_NAME` is what adds the NGINX overlay: a checkout's `./opentr.sh start prod` refuses to start if the certificate files are missing, while `./opentranscribe.sh start` warns and continues without HTTPS.

The Proxy Routes reference is on [Ports, services and proxy routes](../configuration/ports-and-services.md#proxy-routes).

Database, Redis and OpenSearch hardening (sections 4, 6, 7): see [Harden PostgreSQL, Redis and OpenSearch](./hardening-data-stores.md). Object store security (section 5): see [Object store security, quarantine and revocation](./s3-quarantine.md).

## 8. Container Security

Backend containers run as a non-root user, every service sets `no-new-privileges`, and the model cache must be owned by `1000:999` (`./scripts/ops/fix-model-permissions.sh`). Details: [Security Hardening](./security-hardening.md#container-security).

### Resource Limits

Add limits in your own override file and put it in the compose chain, since the scripts do not read arbitrary files: for example `memory: 4G` and `cpus: "4"` for `backend`, `memory: 4G` for `postgres` and `opensearch`, and `memory: 1G` for `redis`, each under `services.<name>.deploy.resources.limits`.

## 9. Network Isolation

All services share one Docker bridge network; only NGINX should have ports mapped to the host.

### Restricting Exposed Ports

The published host ports fall into two groups. Unsetting the variables does **not** remove a mapping, because every mapping is written `${VAR:-default}` and an unset or empty variable falls back to the default.

| Binding | Services (variable, default port) | Reachable from the network? |
|---|---|---|
| `127.0.0.1` only | PostgreSQL (`POSTGRES_PORT` 5176), Redis (`REDIS_PORT` 5177), object store API and console (`MINIO_PORT` 5178, `MINIO_CONSOLE_PORT` 5179), OpenSearch (`OPENSEARCH_PORT` 5180, `OPENSEARCH_ADMIN_PORT` 5181), Flower (`FLOWER_PORT` 5175) | No |
| `127.0.0.1` by default (`BACKEND_BIND_HOST`, `DOCS_BIND_HOST`) | Backend API (`BACKEND_PORT` 5174), docs (`DOCS_PORT` 5183) | No, unless you set the variable to `0.0.0.0` |
| Every interface without HTTPS, `127.0.0.1` with the NGINX overlay (`FRONTEND_BIND_HOST`) | Frontend (`FRONTEND_PORT` 5173) | Only when it is the front door |
| All interfaces | NGINX (`NGINX_HTTP_PORT` 80, `NGINX_HTTPS_PORT` 443) | Yes, by design |

Browsers reach the API and the docs through the frontend's `/api` and `/docs/` paths, so their own ports never need to leave the host. The frontend's plain-HTTP port is the way in only when there is no HTTPS proxy; `opentranscribe.sh` and `opentr.sh` bind it to loopback whenever they load the NGINX overlay. Set any of the three variables explicitly in `.env` to override. Docker publishes ports through its own iptables rules, which bypass `ufw`'s default rules, so verify from another machine (`nc -zv <host> 5174`) rather than trusting the `ufw status` output.

### Host Firewall

Allow only what is needed: ports 22, 443 and 80 (the HTTPS redirect), then enable the firewall (`ufw allow 22/tcp`, `443/tcp`, `80/tcp`, then `ufw enable`).

## 10. CSP and Security Headers

NGINX sends these headers, following OWASP recommendations: `Strict-Transport-Security` (`max-age=31536000; includeSubDomains`), `X-Frame-Options: SAMEORIGIN`, `X-Content-Type-Options: nosniff`, `X-XSS-Protection: 0` (CSP is the modern replacement), `Referrer-Policy: strict-origin-when-cross-origin`, `Permissions-Policy` (`camera=(), microphone=(self), ...`), and, from the frontend nginx, `Cross-Origin-Opener-Policy: same-origin` and `Cross-Origin-Resource-Policy: same-origin`.

### Content Security Policy

The proxy's CSP is: `default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; media-src 'self' blob:; worker-src 'self' blob:; frame-ancestors 'self'; object-src 'none'; base-uri 'self'; form-action 'self'`. It lets the SPA and its WebSocket work while blocking external resources, foreign iframes and plugins. `connect-src 'self'` covers the notifications WebSocket (under CSP Level 3 it matches `ws:`/`wss:` on the page's host); bare `ws:`/`wss:` sources were removed because they allowed a socket to any host ([#1028](https://github.com/attevon-llc/OpenTranscribe/issues/1028)). If you rewrite the directive with `sub_filter`, add an explicit scheme and host. The SPA's own stricter hash-mode policy is in [Security Hardening](./security-hardening.md#content-security-policy).

`Cross-Origin-Embedder-Policy` is deliberately **not** sent: `require-corp` would block presigned object-storage media and thumbnails. The frontend nginx sends one `Cache-Control` per response (`no-store, ...` for HTML, `public, max-age=31536000, no-transform` for hashed assets).

## 11. Secrets Management

Keep the environment file private (mode 600, listed in `.gitignore`, never committed); `.env.example` is the template. Generate a strong unique value for each secret:

| Secret | `.env` Variable | Generation Command |
|--------|----------------|-------------------|
| JWT Secret | `JWT_SECRET_KEY` | `openssl rand -hex 32` |
| PostgreSQL Password | `POSTGRES_PASSWORD` | `openssl rand -base64 24` |
| Object store root password | `MINIO_ROOT_PASSWORD` | `openssl rand -base64 24` |
| Redis Password | `REDIS_PASSWORD` | `openssl rand -base64 24` |
| Flower Password | `FLOWER_PASSWORD` | `openssl rand -base64 16` (required in production; a default is refused) |
| Encryption master key | `ENCRYPTION_KEY` | `openssl rand -hex 32` (never change after first use; it decrypts every secret in the database, and a backup is unreadable without it) |
| Object store encryption key | `MINIO_KMS_SECRET_KEY` | `echo "opentranscribe-key:$(openssl rand -base64 32)"` |

To rotate one, change it in `.env` and run `./opentranscribe.sh restart` (change a PostgreSQL password in the database first). Steps and the services holding each credential: [Runbooks: Credential Rotation](./credential-rotation.md#runbook-credential-rotation).

## 12. Health Checks

Every service has a Docker health check, used for startup ordering (`depends_on: condition: service_healthy`) and monitoring. The commands, intervals and what each proves are in [Check services, containers, GPU, database and search](./monitoring-service-checks.md); Kubernetes probes (`/health` liveness, `/health/ready` readiness) are in [Scaling and sizing](./scaling-and-sizing.md#5-probe-settings). Check everything at once with `./opentranscribe.sh status` or `./opentranscribe.sh health`.

## 13. Production Startup

```bash
./scripts/ops/fix-model-permissions.sh        # 1. model cache permissions
./opentranscribe.sh download-models           # 2. models, if not cached
./opentranscribe.sh start                     # 3. start (checks the required secrets first)
./opentranscribe.sh status                    # 4. every service healthy
./opentranscribe.sh logs migrate              # 5. read migrate first if the backend does not start
```

From a checkout, `./opentr.sh start prod`, `status` and `logs` replace steps 3 to 5.

### Verifying the Deployment

`curl -k https://transcribe.example.com/health` (backend) and `curl -k -o /dev/null -s -w "%{http_code}" https://transcribe.example.com/` (frontend); the engine with `./opentr.sh engine healthcheck --ready`; OpenSearch from inside the network with `docker exec opentranscribe-backend python3 -I /app/scripts/http_probe.py --print-body http://opensearch:9200/_cluster/health`.

### Post-Deployment

1. **Sign in as the bootstrap admin.** On first start the backend creates a `super_admin` from `INITIAL_ADMIN_EMAIL` / `INITIAL_ADMIN_PASSWORD`. In production an empty password generates a random one, logged once at startup (read it with `./opentranscribe.sh logs backend`) and forced to change at first login.
2. **Configure authentication** in Settings.
3. **Test a transcription** with a short file through the full pipeline (upload, transcription, diarization, search indexing).
4. **Set up monitoring** and alerts on health and disk usage ([Monitoring](./monitoring.md)).
5. **Schedule backups** with `./opentranscribe.sh backup` in cron.
