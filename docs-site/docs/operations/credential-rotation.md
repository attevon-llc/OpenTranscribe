---
title: "Rotate credentials and secrets"
description: "Rotate credentials and secrets"
---

Part of [Operational Runbooks](./runbooks.md).

## Runbook: Credential Rotation

**Symptoms**: Planned maintenance -- you need to rotate credentials for security compliance or after a suspected compromise.

**Diagnosis**: Not applicable (proactive maintenance).

**Resolution**:

Every service reads `.env` through `env_file` and keeps what it read when its container was created,
so a changed credential only reaches a service when its container is **recreated**. Services that hold
each credential, from the compose files (`docker-compose.yml` and its overlays):

| Credential | Services that hold it |
|---|---|
| `POSTGRES_PASSWORD` | `postgres` (first initialisation only), `migrate`, `backend`, every Celery service (`celery-worker`, `celery-download-worker`, `celery-cpu-worker`, `celery-redaction`, `celery-cloud-asr-worker`, `celery-nlp-worker`, `celery-embedding-worker`, `celery-beat`, and the GPU-split and GPU-scale workers when you run them), and `postgres-exporter` with the monitoring overlay |
| `POSTGRES_APP_PASSWORD` (database role split) | `migrate` and every service above except `postgres`; they connect as that role and have `POSTGRES_PASSWORD` blanked |
| `REDIS_PASSWORD` | `redis`, `backend`, every Celery service, `flower` (its broker URL), and the redis exporter with the monitoring overlay |
| `JWT_SECRET_KEY` | `backend`, and every Celery service (they load the same settings) |
| `FLOWER_PASSWORD` | `flower`, the `frontend` (it writes the login header nginx sends to Flower), and, with HTTPS, the `nginx` service that builds the same header |

Because that is nearly every container, rotate by recreating the whole stack with
`./opentranscribe.sh restart` (checkout: `./opentr.sh stop`, then `./opentr.sh start dev|prod`).
Restarting only `backend` and `celery-worker` leaves the other workers, `celery-beat` and `flower`
on the old credential and failing. Plan a short outage: the stack is down for the length of a restart.

### Rotate Database Password

1. Back up the database first:
   ```bash
   ./opentranscribe.sh backup
   ```
2. Update the password in PostgreSQL (`POSTGRES_PASSWORD` only sets it when the data volume is first
   created, so changing `.env` alone does not change the database):
   ```bash
   $DC exec postgres psql -U postgres -c \
     "ALTER USER postgres WITH PASSWORD 'new_secure_password';"
   ```
   From here the running services fail to connect until step 4.
3. Update `.env` (`DATABASE_URL` is empty by default and assembled from `POSTGRES_*`; only edit it if you set it explicitly):
   ```bash
   POSTGRES_PASSWORD=new_secure_password
   ```
4. Recreate the stack so every service in the table above reads it:
   ```bash
   ./opentranscribe.sh restart
   ```

With the database role split (`POSTGRES_APP_USER`, see [Audit integrity](./audit-integrity.md)), the
long-running services use `POSTGRES_APP_PASSWORD`. Change that line in `.env` and recreate the
stack: the `migrate` step sets the role's password to that value when OpenTranscribe provisions the
role (`POSTGRES_APP_ROLE_PROVISION=true`, the default). Rotate `POSTGRES_PASSWORD` (the owner) as
above; only `postgres` and `migrate` use it.

### Rotate Object Store Keys

The bundled object store (Silo, see [Object storage](./object-storage.md)) keeps the `MINIO_*` names.

1. Update `.env` (the store reads the root credentials at start-up):
   ```bash
   MINIO_ROOT_USER=NEW_ACCESS_KEY
   MINIO_ROOT_PASSWORD=NEW_SECRET_KEY
   ```
2. Recreate the stack so the store and every service that talks to it pick up the new values:
   ```bash
   ./opentranscribe.sh restart
   ```
   This does not touch `MINIO_KMS_SECRET_KEY`, the at-rest encryption key; changing that one would make existing encrypted objects unreadable.

### Rotate JWT Secret

1. Update `.env`:
   ```bash
   JWT_SECRET_KEY=$(openssl rand -hex 32)
   ```
2. Recreate the stack (`./opentranscribe.sh restart`). The backend validates tokens, and the workers
   load the same setting, so recreating only the backend would leave two values in use.
3. **Note**: All existing user sessions will be invalidated. Users will need to log in again.

### Rotate LLM API Keys

1. Generate a new key from your LLM provider's dashboard
2. Update it in the app: **Settings** > **LLM Provider Configuration** (provider keys are stored encrypted in the database)
3. For a self-hosted vLLM server configured through `.env`, update `VLLM_API_KEY` there and recreate the stack (`./opentranscribe.sh restart`); `backend` and `celery-nlp-worker` read it.

### Rotate Redis Password

1. Update `.env`:
   ```bash
   REDIS_PASSWORD=new_redis_password
   ```
   (The broker and result-backend URLs are built from `REDIS_PASSWORD`; only edit `REDIS_URL` or `CELERY_BROKER_URL` if you set them explicitly.)
2. Recreate the stack so Redis starts with the new `--requirepass` and every service in the table above reconnects with it:
   ```bash
   ./opentranscribe.sh restart
   ```

### Rotate the Flower Password

Set a new `FLOWER_PASSWORD` in `.env` (production refuses a default or empty value) and recreate the
stack. `flower` and `frontend` (and `nginx` when HTTPS is set up) must agree, or `/flower/` answers 401.

### Do not rotate `ENCRYPTION_KEY`

`ENCRYPTION_KEY` decrypts every secret stored in the database (provider API keys, MFA secrets, backup and watch-source credentials). Changing it makes them permanently undecryptable; there is no re-encryption step. A secret that can no longer be decrypted is reported, not skipped: the API answers `409` with code `stored_value_unreadable`, and you re-enter that credential in its settings page. Keep it, and keep a copy with your backups (see [Backup Completeness Audit](./backup-audit.md#configuration-and-secrets)).

**Prevention**:
- Rotate credentials on a regular schedule (e.g., every 90 days)
- Use strong, randomly generated passwords (`openssl rand -hex 32`)
- Document credential rotation dates
- Never commit credentials to version control

---

## Secrets Management

### Protecting the .env File

The `.env` file contains all sensitive configuration. Protect it:

```bash
# Restrict file permissions
chmod 600 .env
chown root:root .env

# Never commit to version control
# (.env is in .gitignore by default)
```

### Credential Rotation

Establish a rotation schedule for all credentials:

| Credential | Rotation Frequency | How to Rotate |
|-----------|-------------------|---------------|
| `JWT_SECRET_KEY` | 90 days | Update in `.env`, restart backend (invalidates all sessions) |
| `ENCRYPTION_KEY` | Do not rotate by editing `.env` | It decrypts every secret stored in the database (API keys, MFA secrets, backup and watch-source credentials). Changing it makes them permanently undecryptable; there is no automatic re-encryption. Back it up with your database backups |
| Database password | 90 days | Update in PostgreSQL and `.env`, restart all services |
| Object store (Silo) credentials (`MINIO_ROOT_USER`, `MINIO_ROOT_PASSWORD`) | 90 days | Update in `.env`, restart all services |
| Engine live-archive object store user (`ot-engine-archive`) | As needed; generated per deployment | Not in `.env`: `minio-init` generates it into the `engine_archive_credentials` volume and the engine reads it as a file. It can only write objects under `live-parts/` in the media bucket. Stop the stack, `docker volume rm <project>_engine_archive_credentials`, start it: a new secret is generated and set ([The session archive](./live-engine.md#the-session-archive)) |
| LLM API keys | Per provider policy | Update in **Settings → LLM Provider Configuration** |

### Avoiding Secrets in Logs

OpenTranscribe redacts sensitive values from log output. When adding custom integrations, never log:
- API keys or tokens
- Passwords or password hashes
- Encryption keys
- User session tokens
- TOTP secrets or backup codes
