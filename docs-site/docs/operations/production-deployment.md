---
title: "Production Deployment & Hardening Guide"
description: Production deployment checklist, hardening, and best practices
sidebar_label: "Production Deployment"
---

This guide covers everything needed to deploy OpenTranscribe in a production environment -- from pre-deployment preparation through security hardening and ongoing monitoring.

:::info[Installed deployment or git checkout?]
An installed deployment (the one-line installer) is run with `./opentranscribe.sh`
(`start`, `stop`, `restart`, `status`, `logs`, `update`, `backup`). A git checkout has
`./opentr.sh`, which takes the same jobs plus build and test options: `./opentr.sh start prod`
starts the production stack with Docker Hub images, and `./opentr.sh start prod --build` builds
them from source first. Commands below lead with `./opentranscribe.sh`.
:::

## Production Network Architecture

The following diagram shows which services are exposed externally versus isolated on the internal Docker network.

```mermaid
graph TB
    subgraph Internet
        User["Users / Browsers"]
    end

    subgraph Host["Host Machine"]
        subgraph Exposed["Exposed Ports"]
            NGINX["NGINX Reverse Proxy<br/>:443 HTTPS / :80 redirect"]
        end

        subgraph Docker["Internal Docker Network (bridge)"]
            FE["Frontend<br/>:8080"]
            BE["Backend API<br/>:8080"]
            WS["WebSocket<br/>/api/ws"]
            PG["PostgreSQL<br/>:5432"]
            MINIO["Object store (Silo)<br/>:9000 / :9001"]
            REDIS["Redis<br/>:6379"]
            OS["OpenSearch<br/>:9200"]
            CW["Celery GPU Worker"]
            CDW["Celery Download Worker"]
            CCW["Celery CPU Worker"]
            CNW["Celery NLP Worker"]
            CEW["Celery Embedding Worker"]
            CB["Celery Beat"]
            FL["Flower<br/>:5555"]
        end
    end

    User -->|HTTPS| NGINX
    NGINX -->|proxy_pass| FE
    NGINX -->|/api/| BE
    NGINX -->|/api/ws| WS
    NGINX -->|/flower/| FL
    NGINX -->|/minio/| MINIO
    BE --> PG
    BE --> MINIO
    BE --> REDIS
    BE --> OS
    CW --> PG
    CW --> MINIO
    CW --> REDIS
    CW --> OS
    CDW --> PG
    CDW --> MINIO
    CDW --> REDIS
    CCW --> PG
    CCW --> REDIS
    CNW --> PG
    CNW --> REDIS
    CEW --> REDIS
    CEW --> OS
    CB --> REDIS
    FL --> REDIS

    style NGINX fill:#2d6a4f,color:#fff
    style Docker fill:#1a1a2e,color:#fff
    style Exposed fill:#2d6a4f,color:#fff
```

In production, **only NGINX ports 80 and 443 should be exposed** to the network. All other services communicate exclusively over the internal Docker bridge network.

---

## 1. Pre-Deployment Checklist

Complete these items before starting the production stack.

### Production `.env` template

Start from `.env.example` (the installer does this for you). The values a production install must
set, with the generation command for each secret:

```bash
# === Core Secrets ===
JWT_SECRET_KEY=<openssl rand -hex 32>
POSTGRES_USER=opentranscribe
POSTGRES_PASSWORD=<openssl rand -base64 24>
POSTGRES_DB=opentranscribe
MINIO_ROOT_USER=opentranscribe-admin
MINIO_ROOT_PASSWORD=<openssl rand -base64 24>
REDIS_PASSWORD=<openssl rand -base64 24>

# === NGINX ===
NGINX_SERVER_NAME=transcribe.example.com

# === Flower Monitoring ===
FLOWER_USER=admin
FLOWER_PASSWORD=<openssl rand -base64 16>   # required: startup refuses an unset or default value

# === Object store encryption (on by default; the store will not start without the key) ===
MINIO_KMS_SECRET_KEY=opentranscribe-key:<openssl rand -base64 32>   # back this up
MINIO_KMS_AUTO_ENCRYPTION=on

# === PostgreSQL Tuning (adjust for your hardware) ===
PG_SHARED_BUFFERS=256MB
PG_EFFECTIVE_CACHE_SIZE=1GB
PG_WORK_MEM=16MB
PG_MAX_CONNECTIONS=200

# === Model Cache ===
MODEL_CACHE_DIR=./models

# === Host ports ===
# PostgreSQL, Redis, the object store and OpenSearch publish on 127.0.0.1 only; unsetting the
# *_PORT variables does not remove those mappings (see Restricting Exposed Ports).
```

### Hardware Verification

Minimum and recommended CPU, memory, disk and GPU sizes are in
[Hardware requirements](../installation/hardware-requirements.md); API capacity and memory per
worker are in [Scaling and sizing](./scaling-and-sizing.md).

Verify GPU availability:

```bash
nvidia-smi
docker run --rm --gpus all nvidia/cuda:12.1.0-base-ubuntu22.04 nvidia-smi
```

### DNS and Domain

- Point your domain (e.g., `transcribe.example.com`) to your server's public IP via an A record.
- Verify resolution: `dig +short transcribe.example.com`
- For internal/homelab deployments, configure local DNS or hosts files (see the [NGINX Setup](../configuration/nginx-setup.md) guide).

### SSL/TLS Certificates

For publicly accessible deployments, use Let's Encrypt:

```bash
sudo apt install certbot
sudo certbot certonly --standalone -d transcribe.example.com
```

Then point `NGINX_CERT_FILE` and `NGINX_CERT_KEY` in `.env` at the files under
`/etc/letsencrypt/live/transcribe.example.com/` (`fullchain.pem` and `privkey.pem`); see
[NGINX Setup](../configuration/nginx-setup.md).

For internal deployments, generate self-signed certificates:

```bash
./scripts/ops/generate-ssl-cert.sh opentranscribe.local --auto-ip
```

### Pre-Download AI Models

Download all AI models before starting the stack, especially for air-gapped or bandwidth-constrained environments:

```bash
./opentranscribe.sh download-models
```

This downloads and verifies the engine's pinned model sets (several GB; transcription, speaker detection, embeddings, reranking, redaction) and the NLTK corpora into `${MODEL_CACHE_DIR:-./models}/`. Every set is ungated: no Hugging Face account or token is needed.

---

## 2. Production Docker Compose

OpenTranscribe uses a layered Docker Compose pattern. Production deployments combine the base configuration with production-specific overrides.

### Compose File Stack

The base `docker-compose.yml` is combined with `deploy/compose/docker-compose.prod.yml` (Docker Hub images and pull
policies) and, when `NGINX_SERVER_NAME` is set, `deploy/compose/docker-compose.nginx.yml` (the HTTPS reverse proxy).
The one-shot `migrate` service applies database migrations before `backend` and the workers start.
Hardware overlays (GPU, CPU-only, lite, offline, NAS, database roles, monitoring, PKI) are
added by the scripts when their conditions hold; the full table is in
[Deployment configuration](./deployment-configuration.md), and
`./opentranscribe.sh compose-files` prints the exact chain your install resolved.

### Starting Production

```bash
./opentranscribe.sh start
```

This selects the compose files, checks the required secrets and model-cache permissions, and starts
all services in order. From a git checkout the equivalent is `./opentr.sh start prod` (add
`--build` to build the images from source instead of pulling them). To run a Docker Compose command
against the same files, use `docker compose $(./opentranscribe.sh compose-files 2>/dev/null) <command>`.

`start`, `restart` and `update` wait until every service is healthy (`docker compose up --wait`, up to
900 seconds). After that they remove the containers of the one-shot setup jobs (`migrate`, `minio-init`)
that finished with exit code 0, so `docker ps -a` lists no "Exited (0)" leftovers. Each job's log is
first appended to `logs/<service>.log` beside `.env`, and the next start creates and runs the jobs
again. A job that failed, or a start that never became healthy, keeps its container so
`./opentranscribe.sh logs migrate` still shows the cause. To keep the finished containers too, set
`OT_KEEP_ONESHOT_CONTAINERS=true` in `.env`.

### Restart Policies

All long-running services in the base configuration use `restart: always` (the one-shot `migrate` service uses `restart: "no"` and exits when the schema is at head), which means containers restart automatically after crashes or host reboots. Docker's restart policy also applies after a system reboot if the Docker daemon is enabled as a systemd service:

```bash
sudo systemctl enable docker
```

### Security Options

Every service in the base configuration includes `security_opt: [no-new-privileges:true]`, which prevents privilege escalation inside containers.

---

## 3. Reverse Proxy and SSL/TLS

NGINX acts as the single entry point for all external traffic, terminating TLS and proxying requests to internal services.

### NGINX Configuration

The NGINX configuration template lives at `nginx/site.conf.template`. Environment variables are substituted at container startup via `envsubst`.

Key settings in the production NGINX config:

```nginx
# TLS protocols -- only modern, secure versions
ssl_protocols TLSv1.2 TLSv1.3;
ssl_prefer_server_ciphers on;
ssl_ciphers ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384;

# Session caching for performance
ssl_session_cache shared:SSL:10m;
ssl_session_timeout 1d;
ssl_session_tickets off;

# HSTS -- force HTTPS for one year
add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;

# Small request bodies by default; only the upload locations accept a large one
client_max_body_size 10m;
client_body_timeout 600s;

# Audio/video uploads (up to 15 GB, matching MAX_UPLOAD_BYTES's default) go through
# `location = /api/files` and the object-storage paths `/s3/` and `/minio/`, each of
# which sets `client_max_body_size 15G;` itself.
```

### Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `NGINX_SERVER_NAME` | _(unset)_ | Hostname for the NGINX server block. Setting it is what adds `deploy/compose/docker-compose.nginx.yml` to the stack. A checkout's `./opentr.sh start prod` refuses to start if the certificate files are missing; `./opentranscribe.sh start` warns and continues without HTTPS |
| `NGINX_HTTP_PORT` | `80` | HTTP port (redirects to HTTPS) |
| `NGINX_HTTPS_PORT` | `443` | HTTPS port |
| `NGINX_CERT_FILE` | `./nginx/ssl/server.crt` | Path to SSL certificate |
| `NGINX_CERT_KEY` | `./nginx/ssl/server.key` | Path to SSL private key |

### Let's Encrypt Auto-Renewal

Set up a cron job for automatic certificate renewal:

```bash
# Test renewal first
sudo certbot renew --dry-run

# Add monthly renewal to crontab
echo "0 0 1 * * certbot renew --quiet && cd /opt/opentranscribe && docker compose \$(./opentranscribe.sh compose-files 2>/dev/null) restart nginx" | sudo tee -a /etc/crontab
```

### Proxy Routes

| Path | Upstream | Purpose |
|------|----------|---------|
| `/` | `frontend:8080` | Svelte SPA |
| `/api/ws` | `backend:8080` | WebSocket notifications |
| `/api/` | `backend:8080` | REST API |
| `/docs/` | `docs:8080` | Embedded documentation site |
| `/flower/` | `flower:5555` | Celery monitoring dashboard (admin and super admin only: nginx checks the session with `auth_request`, then sends Flower's own Basic credential from `FLOWER_USER`/`FLOWER_PASSWORD`) |
| `/minio/` | `minio:9001` | Object store console |
| `/s3/` | `minio:9000` | S3 API (presigned URLs) |
| `/metrics`, `/metrics/queues` | _(none)_ | Answered with 404 at the proxy; Prometheus scrapes the backend over the internal network |

`flower` is optional: the public demo runs none. nginx therefore resolves it per request through
Docker's DNS (`resolver 127.0.0.11`) instead of at startup, so with no Flower `/flower/` answers
502 and every other route keeps working. The frontend image does the same for `/docs/`. A custom
nginx config that names an optional service literally in `proxy_pass` will refuse to start with
`host not found in upstream` when that service is not running.

---

4. Database Hardening, 6. Redis Security, 7. OpenSearch Security: see [Harden PostgreSQL, Redis and OpenSearch](./hardening-data-stores.md).

## 8. Container Security

Backend containers run as a non-root user, every service sets `no-new-privileges`, and the model cache must be owned by `1000:999` (`./scripts/ops/fix-model-permissions.sh` does it). The reasoning and the verification commands are in [Security Hardening](./security-hardening.md).

### Resource Limits

For production deployments, add resource limits to prevent any single service from consuming all host resources. Put them in your own override file and add it to the compose chain, since the scripts do not read arbitrary override files:

```yaml
# docker-compose.limits.yml
services:
  backend:
    deploy:
      resources:
        limits:
          memory: 4G
          cpus: "4"
  postgres:
    deploy:
      resources:
        limits:
          memory: 4G
  opensearch:
    deploy:
      resources:
        limits:
          memory: 4G
  redis:
    deploy:
      resources:
        limits:
          memory: 1G
```

---

## 9. Network Isolation

### Docker Network Architecture

All services communicate over a single Docker bridge network (`default`). In production, only NGINX should have ports mapped to the host.

### Restricting Exposed Ports

The published host ports fall into two groups. Unsetting the variables does **not** remove a mapping, because every mapping is written `${VAR:-default}` and an unset or empty variable falls back to the default.

| Binding | Services (variable, default port) | Reachable from the network? |
|---|---|---|
| `127.0.0.1` only | PostgreSQL (`POSTGRES_PORT` 5176), Redis (`REDIS_PORT` 5177), MinIO API and console (`MINIO_PORT` 5178, `MINIO_CONSOLE_PORT` 5179), OpenSearch (`OPENSEARCH_PORT` 5180, `OPENSEARCH_ADMIN_PORT` 5181), Flower (`FLOWER_PORT` 5175) | No |
| `127.0.0.1` by default (`BACKEND_BIND_HOST`, `DOCS_BIND_HOST`) | Backend API (`BACKEND_PORT` 5174), docs (`DOCS_PORT` 5183) | No, unless you set the variable to `0.0.0.0` |
| Every interface without HTTPS, `127.0.0.1` with the NGINX overlay (`FRONTEND_BIND_HOST`) | Frontend (`FRONTEND_PORT` 5173) | Only when it is the front door |
| All interfaces | NGINX (`NGINX_HTTP_PORT` 80, `NGINX_HTTPS_PORT` 443) | Yes, by design |

Browsers reach the API and the docs through the frontend's `/api` and `/docs/` paths, so their own ports never need to leave the host. The frontend's plain-HTTP port is the way in only when there is no HTTPS proxy; `opentranscribe.sh` and `opentr.sh` bind it to loopback whenever they load the NGINX overlay. Set any of the three variables explicitly in `.env` to override. Docker publishes ports through its own iptables rules, which bypass `ufw`'s default rules, so verify from another machine (`nc -zv <host> 5174`) rather than trusting the `ufw status` output.

### Host Firewall

Configure the host firewall to allow only necessary inbound traffic:

```bash
# Allow SSH
sudo ufw allow 22/tcp

# Allow HTTPS
sudo ufw allow 443/tcp

# Allow HTTP (for HTTPS redirect)
sudo ufw allow 80/tcp

# Enable firewall
sudo ufw enable
```

---

## 10. CSP and Security Headers

The NGINX configuration includes a comprehensive set of security headers following OWASP recommendations:

| Header | Value | Purpose |
|--------|-------|---------|
| `Strict-Transport-Security` | `max-age=31536000; includeSubDomains` | Force HTTPS for one year |
| `X-Frame-Options` | `SAMEORIGIN` | Prevent clickjacking |
| `X-Content-Type-Options` | `nosniff` | Prevent MIME-type sniffing |
| `X-XSS-Protection` | `0` | Disabled (CSP is the modern replacement) |
| `Referrer-Policy` | `strict-origin-when-cross-origin` | Limit referrer information |
| `Permissions-Policy` | `camera=(), microphone=(self), ...` | Restrict browser features |
| `Cross-Origin-Opener-Policy` | `same-origin` | Sever opener handles to cross-origin windows (frontend nginx) |
| `Cross-Origin-Resource-Policy` | `same-origin` | Stop other origins embedding the app's documents and assets (frontend nginx) |
| `Content-Security-Policy` | _(see below)_ | Control resource loading |

### Content Security Policy

The default CSP is:

```text
default-src 'self';
script-src 'self' 'unsafe-inline';
style-src 'self' 'unsafe-inline';
img-src 'self' data: blob:;
font-src 'self' data:;
connect-src 'self';
media-src 'self' blob:;
worker-src 'self' blob:;
frame-ancestors 'self';
object-src 'none';
base-uri 'self';
form-action 'self';
```

This policy allows the Svelte SPA and WebSocket connections to function while blocking external resource loading, iframes from other origins, and plugin-based content.

`connect-src 'self'` covers the notifications WebSocket: under CSP Level 3, `'self'` matches `ws:`/`wss:` on the page's own host. Bare `ws:`/`wss:` sources were removed because they allowed a socket to any host ([#1028](https://github.com/attevon-llc/OpenTranscribe/issues/1028)). If you rewrite this directive with `sub_filter`, match `connect-src 'self'`, and add an explicit scheme+host rather than a bare scheme.

`Cross-Origin-Embedder-Policy` is deliberately **not** sent: `require-corp` would block presigned object-storage media and thumbnails. The frontend nginx sends a single `Cache-Control` per response (`no-store, ...` for HTML, `public, max-age=31536000, no-transform` for hashed static assets).

---

## 11. Secrets Management

### The `.env` File

The `.env` file contains all sensitive configuration. Protect it:

```bash
# Restrict permissions
chmod 600 .env

# Verify it is in .gitignore
grep -q "^\.env$" .gitignore && echo "OK" || echo "ADD .env TO .gitignore"
```

**Never commit `.env` to version control.** The repository includes `.env.example` as a template.

### Critical Secrets

Generate strong, unique values for each of these:

| Secret | `.env` Variable | Generation Command |
|--------|----------------|-------------------|
| JWT Secret | `JWT_SECRET_KEY` | `openssl rand -hex 32` |
| PostgreSQL Password | `POSTGRES_PASSWORD` | `openssl rand -base64 24` |
| Object store root password | `MINIO_ROOT_PASSWORD` | `openssl rand -base64 24` |
| Redis Password | `REDIS_PASSWORD` | `openssl rand -base64 24` |
| Flower Password | `FLOWER_PASSWORD` | `openssl rand -base64 16` (required in production; a default is refused) |
| Encryption master key | `ENCRYPTION_KEY` | `openssl rand -hex 32` (never change after first use; it decrypts every secret stored in the database, and a backup is unreadable without it) |
| Object store encryption key | `MINIO_KMS_SECRET_KEY` | `echo "key:$(openssl rand -base64 32)"` |

### Credential Rotation

Change the credential in `.env`, then recreate the stack with `./opentranscribe.sh restart`. A
PostgreSQL password must also be changed in the database first. The per-credential steps, and the
list of services that hold each one, are in
[Runbooks: Credential Rotation](./credential-rotation.md#runbook-credential-rotation).

---

## 12. Health Checks

Every service in the stack has a Docker health check. These are used for startup ordering (`depends_on: condition: service_healthy`) and ongoing monitoring.

| Service | Health Check | Interval | Purpose |
|---------|-------------|----------|---------|
| PostgreSQL | `pg_isready -U $POSTGRES_USER` | 5s | Verifies database accepts connections |
| MinIO | `curl -f http://localhost:9000/minio/health/live` | 5s | Verifies S3 API is responsive |
| Redis | `redis-cli ping` (with auth if configured) | 5s | Verifies Redis responds to PING |
| OpenSearch | `curl -sS http://localhost:9200` | 5s | Verifies cluster status endpoint |
| Backend | `python3 -I /app/scripts/http_probe.py --connect-timeout 2 --max-time 4 http://localhost:8080/health/ready` (stdlib probe; `curl -sf` only on an image without it) | 10s | Verifies the API is serving and the database schema is at head |
| Frontend (prod) | `wget --spider -q http://127.0.0.1:8080` | 10s | Verifies static assets are served |
| Celery Workers | `python3 scripts/celery_pool_healthcheck.py <hostname>` | 30s | Verifies the worker answers control commands and its child pool is alive |
| Celery Beat | Newest `/app/celerybeat-schedule*` file modified < 300s ago | 30s | Verifies scheduler is writing heartbeats |
| Flower | `python3 -I /app/scripts/http_probe.py http://127.0.0.1:5555/${FLOWER_URL_PREFIX:-flower}/healthcheck` | 30s | Verifies Flower's own healthcheck endpoint (bypasses basic auth) |

### Kubernetes probes

Liveness must not depend on back-end services, or a Postgres blip restarts every replica. Readiness
checks them, and stays green while the replica is merely busy.

```yaml
livenessProbe:  { httpGet: { path: /health,       port: 8080 }, periodSeconds: 10, timeoutSeconds: 3 }
readinessProbe: { httpGet: { path: /health/ready, port: 8080 }, periodSeconds: 5,  timeoutSeconds: 3 }
startupProbe:   { httpGet: { path: /health/ready, port: 8080 }, periodSeconds: 10, failureThreshold: 60 }  # 600 s boot budget
```

Docker Compose keeps `/health/ready` as the backend healthcheck: it gates `depends_on:
condition: service_healthy` and `up --wait`, and Compose never restarts a container for being unhealthy.

### Monitoring Health

Check all service health at once:

```bash
./opentranscribe.sh status
# or
./opentranscribe.sh health
```

For continuous monitoring, pipe health status to your monitoring system:

```bash
# Simple health check script
docker inspect --format='{{.Name}}: {{.State.Health.Status}}' \
  $(docker ps -q --filter "label=com.docker.compose.project=opentranscribe")
```

---

## 13. Production Startup

### Full Startup Procedure

```bash
# 1. Fix model cache permissions
./scripts/ops/fix-model-permissions.sh

# 2. Pre-download models (if not already cached)
./opentranscribe.sh download-models

# 3. Start the production stack (checks the required secrets first)
./opentranscribe.sh start

# 4. Verify all services are healthy
./opentranscribe.sh status

# 5. Check logs for errors (read `migrate` first if the backend does not start)
./opentranscribe.sh logs migrate
./opentranscribe.sh logs backend
./opentranscribe.sh logs celery-worker
```

From a git checkout, `./opentr.sh start prod` replaces step 3, and `./opentr.sh status` / `logs`
replace steps 4 and 5.

### Verifying the Deployment

After startup, verify each component:

```bash
# Backend API
curl -k https://transcribe.example.com/health

# Frontend
curl -k -o /dev/null -s -w "%{http_code}" https://transcribe.example.com/

# OpenSearch (from inside Docker network)
docker exec opentranscribe-backend python3 -I /app/scripts/http_probe.py --print-body http://opensearch:9200/_cluster/health | python3 -m json.tool

# GPU worker
docker exec opentranscribe-celery-worker nvidia-smi
```

### Post-Deployment

1. **Sign in as the bootstrap admin** -- On first start the backend creates a `super_admin` from `INITIAL_ADMIN_EMAIL` / `INITIAL_ADMIN_PASSWORD`. In production, leaving the password empty generates a random one that is logged once at startup (and forces a password change at first login); read it with `./opentranscribe.sh logs backend`.
2. **Configure authentication** -- Navigate to Settings and configure your preferred authentication method(s).
3. **Test a transcription** -- Upload a short audio file and verify the full pipeline (upload, transcription, diarization, search indexing).
4. **Set up monitoring** -- Configure alerting on container health checks and disk usage.
5. **Schedule backups** -- Add `./opentranscribe.sh backup` to cron for automated database backups.

---
