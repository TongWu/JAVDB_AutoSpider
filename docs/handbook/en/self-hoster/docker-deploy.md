# Docker Deployment

This guide covers running JavDB AutoSpider in Docker, using either standalone containers or Docker Compose.

## Prerequisites

- Docker 20.10+
- Docker Compose v2 (for compose method)
- A configured `config.py` (see [Configuration Reference](configuration.md))

## Quick Start with Docker Compose (Recommended)

> **New deployments only.** This quick start is for a host with no existing
> `javdb-spider` container. For an existing deployment, complete the
> [migration and cutover](#migrate-reports-and-logs-from-the-pre-fix-default-container)
> below before running any Compose command. Otherwise Compose can recreate the
> container over an empty `.docker-runtime/reports` and discard reports that
> exist only in its writable layer.

```bash
# Clone the repository
git clone https://github.com/TongWu/JAVDB_AutoSpider_CICD.git
cd JAVDB_AutoSpider_CICD

# Prepare configuration
cp config.py.example config.py
cp docker/.env.example .env
# Edit config.py with your settings (proxy, qBittorrent, etc.)

# Linux hosts: the cron jobs run as the non-root spider user (UID/GID 10001).
# Create the ignored runtime parent as the invoking operator, then private
# spider-owned leaves; do not bind-mount tracked reports/ or use chmod 777.
# The helper runs directly as root, or through sudo for an ordinary operator.
./docker/prepare-runtime-directories.sh

# Build and start
docker-compose -f docker/docker-compose.yml build
docker-compose -f docker/docker-compose.yml up -d
```

Or use the automated build script:

```bash
./docker/docker-build.sh
```

Before preparing directories, the script checks for `javdb-spider`, including
stopped containers. It permits a fresh install only after a successful container
lookup, or an existing container only when **both** `/app/reports` and `/app/logs`
are writable bind mounts from this checkout's exact `.docker-runtime/reports`
and `.docker-runtime/logs` paths, without nested mounts masking their contents.
Legacy, partially migrated, or uninspectable layouts stop before Compose can
recreate anything, even if destination directories already contain copies.
It repeats this check immediately before `up -d`; declining startup prints the
guarded build command for later use. The guard never stops or copies a source.
For a legacy layout, its exact preparation/migration command is:

```bash
./docker/prepare-runtime-directories.sh && ./docker/migrate-container-reports.sh javdb-spider
```

Keep exclusive access during checks, migration, and cutover; another process
must not replace containers or mounts concurrently. The migration helper also
refuses source mounts overlapping the destination runtime tree, even when the
new bind is empty, and rejects a symlink runtime parent. For a partially migrated
layout, preserve both trees and resolve the layout manually; do not bypass the refusal or clear a live bind.
After a successful legacy migration, the build script continues to refuse the
old container because copies alone do not prove freshness. Follow the manual
cutover instructions below while the source is quiescent. Direct Compose
commands do not run this guard.

After the upgrade check, the script creates or repairs the unmounted
`.docker-runtime` parent as the invoking operator with mode `0700`, then creates missing spider-owned
leaves with `install -d -o 10001 -g 10001 -m 0700` through its privileged path
(directly as root, or via `sudo` for an operator). This permits that ordinary
operator to create same-filesystem migration staging without weakening leaf
ownership or permissions.
Because `install -d` follows symlinks and would re-own and re-mode a link's
target, the build script and `prepare-runtime-directories.sh` first refuse a
`.docker-runtime`, `logs` or `reports` path that is a symlink or not a directory.
It enforces the same UID/GID `10001` ownership gate before it invokes
Docker Compose. It uses one privileged traversal per runtime directory to
validate every existing runtime entry, including symlinks, FIFOs, and other
unsupported types, so an operator's inability to search a private `0700` runtime
tree cannot hide descendants. That same walk reads the metadata and numeric file
types, which do not depend on the host language, so `sudo` is not re-entered for
each entry. Files need owner read and
write bits; directories need owner read, write, and execute/search bits. Any
failed traversal or invalid entry stops the script before building or starting
and prints this exact new-root remediation command:

```bash
sudo install -d -o "$(id -u)" -g "$(id -g)" -m 0700 .docker-runtime
sudo install -d -o 10001 -g 10001 -m 0700 .docker-runtime/logs .docker-runtime/reports
```

For an existing `.docker-runtime` tree with incorrect descendants, preserve its
contents and repair the copy with:

```bash
sudo chown -R 10001:10001 .docker-runtime/logs .docker-runtime/reports
sudo find .docker-runtime/logs .docker-runtime/reports -type d -exec chmod 0700 {} +
sudo find .docker-runtime/logs .docker-runtime/reports -type f -exec chmod 0600 {} +
```

When running as root without `sudo`, omit `sudo` from these manual repair commands.
The build script automatically prepares missing roots; it does not change existing data.

### Migrate an existing reports bind mount

For an existing container with the former `reports/` and `logs/` binds, use the
same helper below with that container's name (for example `javdb-api` for
fullstack). `docker cp` reads its mounted paths as well as its writable layer.
This preserves legacy `logs/jobs/*.log` used to rebuild API job history. Do not
copy a host SQLite/WAL tree while any container or host process is writing it.

### Migrate reports and logs from the pre-fix default container

The exact pre-fix default `javdb-spider` container kept `/app/reports` in its
writable layer because it had no reports bind mount. Before recreating that
container with the repaired Compose file, copy both reports and logs into
**new or empty** `.docker-runtime/reports` and `.docker-runtime/logs` destinations.
Run from the repository root with exclusive access: stop other writers and
disable any external automation that might restart the source during migration.
The helper refuses a missing source container, failed mount inspection, a non-empty
destination, or a source mount overlapping the destination runtime tree:

```bash
./docker/migrate-container-reports.sh javdb-spider
```

The helper inspects running state, stops a running source (60-second graceful
stop timeout), verifies it is stopped before each copy, and stages both trees
on the destination filesystem. It rejects special files and symlinks, recursively
sets UID/GID `10001`, directory mode `0700`, and regular-file mode `0600`, then
renames the complete copies into place. It restores a previously running source;
an originally stopped source stays stopped. Sources are never deleted or recreated.

- Like the preparation helper, it first creates or repairs the unmounted
  `.docker-runtime` parent for the invoking operator (mode `0700`), so a parent
  left root-owned by an earlier `sudo install` or by Docker cannot block staging.
- A pre-fix source that never ran a job has no `/app/reports`. When Docker
  reports only that path as not found, the helper publishes an empty reports
  tree; a missing `/app/logs` or any other copy failure still stops migration.

On copy, validation, repair, or publication failure, the helper removes this
attempt's partial copies and attempts to restore the source. If restart fails,
it returns nonzero and prints `docker start <container>` for recovery; complete
published copies are retained. SIGINT/SIGTERM also trigger cleanup; power loss
or SIGKILL requires manual source-state and temporary-directory inspection.

Run it successfully before recreating `javdb-spider`, then cut over immediately
without further writes to the old source. For a maintenance window, stop the
source before calling the helper so it stays stopped through cutover. If the
restored source writes again, stop it, set aside the destination copy, and rerun
into empty destinations. Never overwrite a non-empty runtime tree. Root invokes
privileged commands directly; an ordinary operator needs `sudo`. D1 remains
authoritative and is not read or modified by this migration.

A complete maintenance-window upgrade of the default container, from the
repository root:

```bash
docker stop javdb-spider
./docker/prepare-runtime-directories.sh
./docker/migrate-container-reports.sh javdb-spider
# Cut over: keep the old container as a rollback copy that cannot restart.
docker update --restart=no javdb-spider
docker rename javdb-spider javdb-spider-pre-migration
./docker/docker-build.sh   # answer y to start the new container
```

The build script's upgrade guard passes once no container is named
`javdb-spider`. Remove the renamed copy with `docker rm javdb-spider-pre-migration`
only after the new container has read and written its reports. For the
fullstack `javdb-api`, run the same steps with that name, then start it with
`docker compose -f docker/docker-compose.fullstack.yml up -d --build`.

### Disposable persistence and migration smoke

With Docker available, run from the repository root:

```bash
python3 docker/smoke-reports-persistence.py
# Reuse an already-built Dockerfile.api image:
python3 docker/smoke-reports-persistence.py --image javdb-api:local
```

The smoke builds `Dockerfile.api` by default, normalizes both shipped Compose
mounts (including that neither runtime bind lets Compose create a missing host
path), checks the image's non-root UID/GID, writes all three SQLite databases,
DailyReport/AdHoc CSVs and job logs, removes/recreates the disposable container,
and reads and writes the same data. It also migrates running and stopped sources
with active WAL files and legacy logs binds, checks `PRAGMA integrity_check`,
and confirms the prior source state and retained source job log. It uses only
temporary paths and uniquely named containers; host ownership operations require
root or `sudo`. A missing daemon or any failed probe returns nonzero. If cleanup
also fails after a failed probe, the smoke prints the resource prefix to inspect
and still reports the original failure. Do not claim runtime persistence from
static tests alone.

## Standalone Docker Run

```bash
docker run -d \
  --name javdb-spider \
  --restart unless-stopped \
  -v $(pwd)/config.py:/app/config.py:ro \
  -v $(pwd)/.docker-runtime/logs:/app/logs \
  -v $(pwd)/.docker-runtime/reports:/app/reports \
  --env-file .env \
  ghcr.io/YOUR_USERNAME/javdb-autospider:latest
```

The Docker image uses multi-stage builds: a Rust builder stage compiles the `javdb_rust_core` extension, and the runtime stage only includes the compiled wheel.

## Volume Mounts

| Mount | Purpose | Mode |
|-------|---------|------|
| `config.py:/app/config.py` | Main configuration | Read-only |
| `.docker-runtime/logs:/app/logs` | Log files | Read-write |
| `.docker-runtime/reports:/app/reports` | SQLite mirrors, report CSVs, and operational artifacts | Read-write |

Both shipped Compose files declare the logs and reports binds in long syntax with
`create_host_path: false`. A missing source makes Compose fail instead of
creating a root-owned directory that UID/GID `10001` cannot write, so run
`./docker/prepare-runtime-directories.sh` first.

The single `/app/reports` mount covers `history.db`, `reports.db`,
`operations.db`, `DailyReport/`, and `AdHoc/`; use the exact
`.docker-runtime/reports:/app/reports` host bind, never a named volume or an
ancestor such as `/app`, because an ancestor bind can mask the packaged
application. The cron daemon starts as root, but every scheduled job runs as
the non-root `spider` user (UID/GID `10001`). On Linux, use the ignored
`.docker-runtime` root prepared above; do not make it world-writable. ACL-only access is supported only for direct Docker Compose execution. The supported
`./docker/docker-build.sh` path does not inspect ACLs and requires every
existing runtime file/directory to be owned by UID/GID `10001`, with owner
read/write on files and owner read/write/execute/search on directories. Docker
Desktop hosts may map ownership differently, so verify a write as `spider`
after the image is built before relying on a new mount.

The fullstack API Compose service uses `Dockerfile.api` and explicitly runs as
UID/GID `10001`, so API-spawned jobs use the same shared runtime-tree owner as
the cron deployment.

## Environment Variables

Set `TZ` to match your timezone (default: `Asia/Shanghai`). Storage and write-mode variables also apply — see [Configuration Reference](configuration.md) for the full list.

## Managing the Container

### Basic Commands

```bash
# View container logs
docker logs -f javdb-spider

# View cron logs
docker exec javdb-spider tail -f /var/log/cron.log

# Run spider manually as the same non-root user as cron jobs
docker exec -u spider javdb-spider python3 -m apps.cli.spider --use-proxy

# Run pipeline manually as the same non-root user as cron jobs
docker exec -u spider javdb-spider python3 -m apps.cli.pipeline

# Execute commands inside container as the job user
docker exec -it -u spider javdb-spider bash

# Stop / Start / Restart
docker stop javdb-spider
docker start javdb-spider
docker restart javdb-spider
```

### Docker Compose Commands

`up -d` recreates `javdb-spider` when its image or configuration changed. When
upgrading a pre-fix deployment, finish the
[migration and cutover](#migrate-reports-and-logs-from-the-pre-fix-default-container)
before the first of these commands.

```bash
docker-compose -f docker/docker-compose.yml up -d       # Start
docker-compose -f docker/docker-compose.yml down         # Stop
docker-compose -f docker/docker-compose.yml logs -f      # Logs
docker-compose -f docker/docker-compose.yml restart      # Restart

# Rebuild (after code or Dockerfile changes)
docker-compose -f docker/docker-compose.yml build --no-cache
docker-compose -f docker/docker-compose.yml up -d
```

## Cron Scheduling

Edit the `.env` file to configure scheduled tasks:

```bash
# Spider runs daily at 3:00 AM (container timezone)
CRON_SPIDER=0 3 * * *
SPIDER_COMMAND=cd /app && /usr/local/bin/python -m apps.cli.spider --use-proxy >> /var/log/cron.log 2>&1

# Pipeline runs daily at 4:00 AM
CRON_PIPELINE=0 4 * * *
PIPELINE_COMMAND=cd /app && /usr/local/bin/python -m apps.cli.pipeline >> /var/log/cron.log 2>&1
```

After modifying `.env`, restart the container:

```bash
docker-compose -f docker/docker-compose.yml restart
```

See `docker/.env.example` for additional schedule examples and argument reference.

## Health Check

The compose file includes a health check that verifies the cron daemon is running:

```yaml
healthcheck:
  test: ["CMD", "pgrep", "cron"]
  interval: 30s
  timeout: 10s
  retries: 3
  start_period: 10s
```

## Troubleshooting

**Container exits immediately:**
- Check `docker logs javdb-spider` for errors
- Verify `config.py` is mounted correctly and has valid syntax

**Cron jobs not running:**
- Check `docker exec javdb-spider tail -f /var/log/cron.log`
- Verify `.env` cron expressions are valid
- Ensure container timezone matches your expectations (`TZ` variable)

**Permission errors on mounted volumes:**
- Ensure host directories exist and are writable
- On Linux, check UID/GID matching between host and container
