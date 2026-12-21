# Troubleshooting

This guide covers common issues and their solutions when installing and running OpenTranscribe.

:::note[Which script?]
Commands use `./opentranscribe.sh` (an installer-based install): `start`, `stop`, `restart`, `status`, `logs [service]`, `shell [service]`, `health`, `backup`, `restore`, `update`, `download-models`, `compose-files`, `footprint` (the active [footprint](../operations/footprints.md) and its settings) and `doctor` (environment checks). In a source checkout use `./opentr.sh` instead (it also has `restart-backend`, `restart-frontend`, `reset dev`, `footprint` and `doctor`).
:::

## Installation Issues

### Permission Errors (Model Cache)

**Symptoms**:
- `Permission denied: '/home/appuser/.cache/huggingface/hub'`
- `Permission denied: '/home/appuser/.cache/yt-dlp'`
- YouTube downloads fail with permission errors
- Models fail to download or save

**Cause**: Docker creates model cache directories with root ownership, but containers run as a non-root user (UID 1000, GID 999).

**Solution**: `./scripts/ops/fix-model-permissions.sh` (or `sudo chown -R 1000:999 ./models`). Check with `ls -la models/`.

### Docker Not Found

**Symptoms**:
- `docker: command not found`
- Installation script fails

**Solution**:
```bash
# Ubuntu/Debian
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker $USER
newgrp docker

# Verify installation
docker --version
docker compose version
```

### Port Already in Use

**Symptoms**:
- `Error: bind: address already in use`
- Services fail to start

**Solution**:
```bash
sudo lsof -i :5173   # example port

# Stop that service normally, or change the port in .env
FRONTEND_PORT=5274  # Different port (see the *_PORT variables in .env.example)
```

## GPU Issues

GPU not detected, CUDA out-of-memory errors and slow GPU performance are covered in [GPU Setup](./gpu-setup.md#troubleshooting). A quick first check is `nvidia-smi`, then `./opentranscribe.sh compose-files` (it should list `deploy/compose/docker-compose.engine-gpu.yml`) and `FORCE_CPU_MODE` in `.env` (it must not be `true`).

## Models / Speaker Diarization Issues

### Engine Not Ready: Models Missing

**Symptoms**:
- The engine container is up but never reports ready
- Speaker detection on this server fails, or transcription of every file errors early
- A download error in the logs while fetching a model set

**Cause**: The engine's model sets are not in `models/engine` (the download was skipped or interrupted), or a set failed its sha256 check. Every set is ungated, so no token or agreement is involved: a failed download is a network problem, a proxy, or a full disk.

**Solution**:

```bash
# Fetch and verify every set again (resumable; checks each file against its pinned sha256)
./opentranscribe.sh download-models     # production install
bash scripts/ops/download-models.sh         # source checkout
./opentranscribe.sh restart
```

See [Offline Installation](./offline-installation.md) for hosts with no internet access.

## Database Issues

### Database Connection Failed

**Symptoms**: `could not connect to server`, backend fails to start, 500 errors in the web UI.

**Solutions**: Check `./opentranscribe.sh status` and `./opentranscribe.sh logs postgres`; confirm the credentials with `grep POSTGRES_ .env`; test with `./opentranscribe.sh shell postgres` then `psql -U postgres -l`. Last resort, source checkout only (WARNING: deletes all data): `./opentr.sh reset dev`.

**Postgres rejects the password, data must be kept**:Use this when the logs contain `FATAL:  password authentication failed for user "postgres"`. The usual cause is a `POSTGRES_PASSWORD` in `.env` edited after the database volume already existed: Postgres keeps the password it was first initialised with and ignores later changes. Set the role's password to the value in `.env`. Connections over the local socket inside the container need no password:
```bash
./opentranscribe.sh shell postgres
psql -U postgres -d postgres           # or your POSTGRES_USER
```
At the `postgres=#` prompt run `\password postgres` and enter the `POSTGRES_PASSWORD` value from `.env` twice (this keeps it out of your shell and psql history). Quit with `\q` and `exit`, then `./opentranscribe.sh restart`.

With a separate application role (`POSTGRES_APP_USER` / `POSTGRES_APP_PASSWORD`, see [Audit record integrity](../operations/audit-integrity.md)), the backend sets that role's password from `.env` at every start; set it by hand with `\password <POSTGRES_APP_USER>` only when `POSTGRES_APP_ROLE_PROVISION=false`. If the local socket asks for a password (a customised `pg_hba.conf`), temporarily set the `local` rule to `trust`, restart, set the password, then restore the rule: `trust` accepts any password. Never paste the password into logs, issues or chat.

### Database Schema Errors

**Symptoms**:
- `relation does not exist`
- `column does not exist`
- Migration errors

**Cause**: The schema is managed by Alembic migrations only. A production install does not migrate inside the backend (`RUN_MIGRATIONS_ON_STARTUP=false`): a one-shot `migrate` service runs before the backend starts.

**Solution**:
```bash
# Installed deployment: re-run the start, which runs the migrate service
./opentranscribe.sh start      # or: ./opentranscribe.sh update

# Source checkout (development): deletes all data
./opentr.sh reset dev
```

If the `migrate` service fails, read its output with `./opentranscribe.sh logs migrate` before changing anything.

## Network/Upload Issues

### YouTube download fails

Symptoms: timeouts, "Video unavailable", stuck at "Downloading...". Check that the host reaches YouTube (`curl -I https://youtube.com`), that the video is public or unlisted and not geo-restricted, any firewall or proxy, and the worker log (`./opentranscribe.sh logs celery-worker | grep yt-dlp`; yt-dlp updates itself).

### Upload fails

Symptoms: progress stuck at 0%, network errors. Check the file size against the limit (default 15 GB, `MAX_UPLOAD_BYTES`), free space in storage (`./opentranscribe.sh logs minio`), backend reachability (`curl http://localhost:5174/health`), then clear the browser cache and retry.

## Performance and memory

Slow transcription and memory pressure: see [Hardware Requirements](./hardware-requirements.md) and [GPU Setup](./gpu-setup.md#troubleshooting). On a CPU, transcription runs near real time at best; use a GPU or a cloud provider for files that cannot wait. To lower concurrent GPU work set `GPU_SCALE_WORKERS=1` in `.env`.

## Service-Specific Issues

### OpenSearch Won't Start

**Symptoms**:
- `max virtual memory areas vm.max_map_count [65530] is too low`

**Solution**:
```bash
# Temporary fix
sudo sysctl -w vm.max_map_count=262144

# Permanent fix
echo "vm.max_map_count=262144" | sudo tee -a /etc/sysctl.conf
sudo sysctl -p
```

On Windows with Docker Desktop, see [If OpenSearch does not start](./windows-wsl.md#if-opensearch-does-not-start).

### Celery worker not processing tasks

Symptoms: tasks queued but not processed, Flower shows no workers. Read `./opentranscribe.sh logs celery-worker`, run `./opentranscribe.sh restart`, and check Redis: `./opentranscribe.sh shell redis`, then `redis-cli -a <REDIS_PASSWORD from .env> ping` should return `PONG`.

### Frontend not loading

Symptoms: blank page, 404, connection refused. Check `./opentranscribe.sh status` and `./opentranscribe.sh logs frontend`, test `curl http://localhost:5173`, clear the browser cache, then `./opentranscribe.sh restart`.

## Diagnostics and getting help

```bash
./opentranscribe.sh status                  # all services
./opentranscribe.sh doctor                  # automated environment checks
./opentranscribe.sh logs celery-worker      # or backend, frontend, postgres, redis, minio, opensearch
curl http://localhost:5174/health           # backend API
nvidia-smi                                  # GPU
```

Report bugs on [GitHub Issues](https://github.com/attevon-llc/OpenTranscribe/issues) or ask in [Discussions](https://github.com/attevon-llc/OpenTranscribe/discussions). Include the output of `./opentranscribe.sh version` (a source checkout: `git log -1 --format="%H %s"`), `docker compose version`, `./opentranscribe.sh status`, the last 100 lines of the relevant logs, and your `.env` with secrets removed (`grep -v -E 'PASSWORD|SECRET|TOKEN|KEY' .env`). The Flower task dashboard is at http://localhost:5175/flower.

## Next Steps

- [Hardware Requirements](./hardware-requirements.md) - Optimize your setup
- [GPU Setup](./gpu-setup.md) - Configure GPU acceleration
- [Environment Variables](../configuration/environment-variables.md) - Fine-tune settings
- [FAQ](../faq.md) - Frequently asked questions
