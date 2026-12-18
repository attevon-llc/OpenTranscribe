---
title: "Harden PostgreSQL, Redis and OpenSearch"
description: "Harden PostgreSQL, Redis and OpenSearch"
---

Part of [Production Deployment & Hardening Guide](./production-deployment.md).

## 4. Database Hardening

### PostgreSQL Tuning

The base `docker-compose.yml` includes production-tuned PostgreSQL parameters passed via the `command` directive. All values are configurable through `.env` variables:

| Parameter | Default | `.env` Variable | Purpose |
|-----------|---------|-----------------|---------|
| `shared_buffers` | `256MB` | `PG_SHARED_BUFFERS` | Memory for caching data pages (set to ~25% of available RAM) |
| `effective_cache_size` | `1GB` | `PG_EFFECTIVE_CACHE_SIZE` | Planner estimate of OS cache (set to ~50-75% of RAM) |
| `work_mem` | `16MB` | `PG_WORK_MEM` | Per-operation sort/hash memory |
| `maintenance_work_mem` | `128MB` | `PG_MAINTENANCE_WORK_MEM` | Memory for VACUUM, CREATE INDEX |
| `random_page_cost` | `1.1` | `PG_RANDOM_PAGE_COST` | SSD-optimized (use 4.0 for spinning disks) |
| `effective_io_concurrency` | `200` | `PG_EFFECTIVE_IO_CONCURRENCY` | SSD-optimized (use 2 for spinning disks) |
| `max_connections` | `200` | `PG_MAX_CONNECTIONS` | Maximum concurrent connections |
| `wal_buffers` | `16MB` | _(hardcoded)_ | Write-ahead log buffer |
| `checkpoint_completion_target` | `0.9` | _(hardcoded)_ | Spread checkpoint I/O |

**Recommendations for larger deployments:**

```bash
# .env -- for a server with 32 GB RAM and NVMe SSD
PG_SHARED_BUFFERS=8GB
PG_EFFECTIVE_CACHE_SIZE=24GB
PG_WORK_MEM=64MB
PG_MAINTENANCE_WORK_MEM=512MB
PG_MAX_CONNECTIONS=300
```

### Required Extension: `pg_trgm`

The administrators' file pickers (title and file name), the admin account search and the share
picker match a typed fragment anywhere in a column. OpenTranscribe serves them with trigram indexes
(`pg_trgm`, GIN `gin_trgm_ops`) on `media_file.filename`, `media_file.title`, `user.email` and
`user.full_name`, so a search reads the matching rows instead of the whole table.

- **The bundled PostgreSQL** (the compose `postgres` service) ships the extension. Nothing to do:
  the migration step runs `CREATE EXTENSION IF NOT EXISTS pg_trgm`, then the backend builds the
  four indexes with `CREATE INDEX CONCURRENTLY` after the upgrade, so writes are not blocked.
- **A managed or external PostgreSQL** must allow the extension before you upgrade. `pg_trgm` is a
  *trusted* extension (PostgreSQL 13 and later), so the database owner may create it without
  superuser rights. Amazon RDS and Aurora PostgreSQL, Google Cloud SQL for PostgreSQL and Azure
  Database for PostgreSQL all support it; on Azure, add `PG_TRGM` to the `azure.extensions`
  server parameter first. If the role that runs the migration cannot create it, the migration
  stops with the database's error; run `CREATE EXTENSION pg_trgm;` once as a privileged role and
  start again.
- The extension is only an index accelerator. If it is missing, the four indexes are skipped
  (the backend logs a warning on every start naming it) and searches still return the same rows,
  slowly on a large library.
- A search term shorter than three characters has no trigram and cannot use these indexes. It is
  still answered, one keyset page at a time.

```sql
-- check, as any role
SELECT extname, extversion FROM pg_extension WHERE extname = 'pg_trgm';
```

### Connection Security

- PostgreSQL's host port is published on `127.0.0.1` only (`POSTGRES_PORT`, default 5176), so it is not reachable from the network.
- Set strong credentials in `.env`:

```bash
POSTGRES_USER=opentranscribe
POSTGRES_PASSWORD=<generate-a-strong-random-password>
POSTGRES_DB=opentranscribe
```

- The loopback mapping cannot be removed by unsetting `POSTGRES_PORT` (the compose file falls back to the default when the variable is unset or empty). Leave it, or drop it with your own compose override if you do not want even local host access.

### Backups

Use the built-in backup command:

```bash
./opentranscribe.sh backup
```

This creates a timestamped SQL dump and a matching `.voiceprints.ndjson` file (speaker voiceprints, which are not in PostgreSQL) in the `backups/` directory; keep the two together. See [Backup & Restore](./backup-restore.md), including the built-in scheduled backups. For OS-level automated backups, add a cron job:

```bash
0 2 * * * cd /opt/opentranscribe && ./opentranscribe.sh backup
```

---

5. Object Store Security (Silo / MinIO): see [Object store security, quarantine and revocation](./s3-quarantine.md).

## 6. Redis Security

### Password Authentication

Set a Redis password in `.env`:

```bash
REDIS_PASSWORD=<generate-a-strong-random-password>
```

The base `docker-compose.yml` automatically starts Redis with `--requirepass` when `REDIS_PASSWORD` is set. All services (backend, Celery workers, Flower) read `REDIS_PASSWORD` from the environment and include it in their connection strings.

### Persistence

Redis is configured with a named volume (`redis_data`) for persistence. The default persistence strategy (RDB snapshots) is sufficient for OpenTranscribe's use case -- Redis stores Celery task state, cached GPU stats, and the shared security state described below, not primary data.

### Redis also carries security state -- plan for its loss

Beyond the Celery broker, Redis holds the **shared state that several security controls depend on**:

- the token revocation blacklist (JTIs invalidated by logout-all, password reset, or admin session termination)
- account lockout counters
- MFA single-use token (replay) protection
- authentication rate limiting

That state is *shared through Redis, not held in the backend process*. If Redis becomes
unreachable, the backend falls back to its own process memory, which is empty on start and
lost on every restart -- so a Redis outage on this deployment's single backend means a
session revoked just before the outage would still be honoured until Redis (or the fallback
below) recovers.

:::note One backend replica in the shipped compose files
The shipped compose files run one backend. Running more on an orchestrator needs a migrate Job
and a shared Redis; see
[Running more than one backend replica](./performance-tuning.md#running-more-than-one-backend-replica).
This section is about surviving a **Redis** outage on the backend, not about coordinating
multiple backends.
:::

OpenTranscribe handles the Redis-loss case rather than degrading silently:

- **Token revocation falls back to the database.** `refresh_token.revoked_at` is durable, so revocation keeps working and nobody is logged out during a Redis outage.
- **Where no durable record exists**, the control fails closed or tightens rather than loosening.
- **Degradation is logged at `CRITICAL`** and increments the Prometheus counter `security_state_degraded_total{control,fallback}`.

**Alert on `security_state_degraded_total`.** A non-zero rate means a security control is running without its shared state store. There is deliberately no configuration flag to disable this behaviour -- an off-switch on a security control tends to get flipped during exactly the incident it guards against.

:::warning[Run Redis highly available in production]
On AWS, use **ElastiCache for Redis with Multi-AZ and automatic failover** rather than a single Redis container. Failover then takes seconds instead of leaving the cluster in the degraded state above for the length of an outage.

Note that Redis is also the Celery broker, so a Redis outage stops transcription regardless -- highly available Redis protects throughput and security posture together.
:::

### Network Isolation

Redis's host port is published on `127.0.0.1` only (`REDIS_PORT`, default 5177), so it is not reachable from the network. Do not widen that binding.

When using a managed Redis (ElastiCache or equivalent), enable **encryption in transit** and point `REDIS_URL` at the `rediss://` scheme -- the Celery configuration detects it and enables TLS for both the broker and the result backend.

---

## 7. OpenSearch Security

### JVM Heap Sizing

The base configuration sets the OpenSearch JVM heap to 4 GB, and `bootstrap.memory_lock=true` pins it in RAM at startup:

```yaml
OPENSEARCH_JAVA_OPTS=-Xms4g -Xmx4g
```

**Heap is sized for the embedding model, not for your transcript count** — the measured floors are 1 GB for the default model and 2 GB for every English model, including the 768-dimension ones. See [Performance Tuning](./opensearch-tuning.md#opensearch-heap-what-it-is-actually-for) for the measurements.

Keep `Xms` equal to `Xmx`; a differing pair makes the JVM resize the heap at runtime and `bootstrap.memory_lock` expects a fixed heap. Never exceed 50% of available RAM, or ~30 GB (JVM compressed oops threshold).

Update in `.env` or directly in your compose override:

```bash
OPENSEARCH_JAVA_OPTS=-Xms2g -Xmx2g
```

### Security Plugin

By default, OpenSearch runs with the security plugin **disabled** (`DISABLE_SECURITY_PLUGIN=true`) for simplicity. This is acceptable when OpenSearch is isolated on the Docker network with no exposed ports.

To enable the security plugin in production (required if OpenSearch is exposed or you need audit logging):

```bash
# .env
OPENSEARCH_DISABLE_SECURITY=false
OPENSEARCH_ADMIN_PASSWORD=<strong-password>
OPENSEARCH_USE_TLS=true
```

You will also need TLS certificates for inter-node transport. See the `deploy/compose/docker-compose.prod.yml` for the certificate path configuration.

### Amazon OpenSearch Service (SigV4)

A managed **Amazon OpenSearch Service** domain uses an IAM access policy instead of the
self-hosted security plugin, and requires SigV4-signed requests rather than basic auth:

```bash
OPENSEARCH_AUTH=sigv4       # default: basic (unchanged for self-hosted OpenSearch)
OPENSEARCH_AWS_REGION=      # empty falls back to AWS_REGION
OPENSEARCH_AWS_SERVICE=es   # es (managed domain) or aoss (OpenSearch Serverless)
```

`OPENSEARCH_AUTH=sigv4` signs every OpenSearch client with the AWS credential chain and forces
TLS. Pair it with `OPENSEARCH_EMBEDDING_MODE=managed` (see
[Environment Variables](../configuration/environment-variables.md#aws-opensearch-service-sigv4-auth--managed-embeddings))
if the domain already hosts the neural-search embedding model -- a managed domain does not permit
registering a model by URL or mutating ML Commons cluster settings the way self-hosted
initialization does.

### Memory Locking

The base configuration uses `memlock` ulimits to prevent OpenSearch from being swapped to disk:

```yaml
ulimits:
  memlock:
    soft: -1
    hard: -1
```

Ensure the host system allows memory locking:

```bash
# Add to /etc/security/limits.conf
opensearch soft memlock unlimited
opensearch hard memlock unlimited
```

---
