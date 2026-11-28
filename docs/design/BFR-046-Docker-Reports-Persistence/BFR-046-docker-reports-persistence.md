# BFR-046: persist canonical reports paths in deployment examples

**Status:** Fixed — deployment configuration and documentation updated; disposable Docker smoke passed with a stand-in image, not yet with a `Dockerfile.api` build
**Date:** 2026-09-19
**Severity:** Medium (P2)
**Audit item:** B10
**Affected:** [docker/docker-compose.yml:23](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/docker/docker-compose.yml#L23)
**Tracking issue:** [#292](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/292)
**Translation:** [中文](BFR-046-docker-reports-persistence.zh.md)

## Symptom

The default Compose deployment mounted retired `/app/Ad Hoc` and `/app/Daily Report` paths while all configured local databases and report artifacts are written below `/app/reports`. Recreating that container could discard local artifacts written to its writable layer; this never implied deletion of canonical D1 data.

## Root Cause

The Compose file, standalone `docker run` example, setup script, and Docker handbook were not kept aligned after report output moved under the single `reports/` root. The Compose file omitted `/app/reports`, and the image created the retired directories instead. Because cron deliberately launches jobs as non-root `spider` (UID/GID 10001), a host bind mount also needs explicit least-privilege ownership or ACL preparation; image-layer `chown` cannot change a host bind mount.

## Fix

The automated-upgrade review (PR comment 4067544383) found that creating empty
runtime binds before `up -d` can delete the only reports copy in a legacy
container. The repair gates recreation on a successful all-container lookup
and exact writable reports/logs bind inspection. Fresh installs and containers
already using both new binds may proceed; legacy or uncertain layouts stop
with the migration command, without changing the source running state. This
refusal also applies when destination copies already exist: their presence does
not prove a current snapshot. Migration rejects source mounts overlapping
its destinations before stopping or copying, including empty new binds; a
symlink runtime parent is also refused.

The current-head review exposed two unsafe assumptions: GNU `stat %F` is
localized, and copying a running SQLite/WAL tree is not a consistent snapshot.
The repair uses privileged numeric file-type bits and prepares missing runtime
roots through the UID-aware privileged install path. Migration must inspect the
source's running state, stop it before copying both reports and logs (including
API job history), validate and repair staged regular files/directories, publish
only complete copies, and restore the prior running state. Failures remove this
attempt's partial copies and attempt restoration; a failed restoration is a
nonzero result with an explicit recovery command. Originally stopped sources
remain stopped. No source data is removed. Operators must prevent other writers
or container restarts during migration and perform cutover without further old
container writes, or discard the destination copy and repeat migration.

The supplied Compose files and standalone command now bind-mount the ignored,
dedicated `.docker-runtime/reports` host root at the exact container target
`/app/reports`; they no longer use the tracked repository `reports/` tree as
runtime state. This makes a fresh clone safe even though it contains historical
reports and SQLite files owned by the clone user. The paired handbook documents
both legacy layouts: former host binds and the pre-fix default `javdb-spider`
container writable layer. The same helper exports reports and logs from either
layout, refuses a missing source container or non-empty destination, preserves
the source, and prepares the runtime copy while the source is stopped.
To migrate before recreating, run
`./docker/migrate-container-reports.sh javdb-spider`.

Pre-fix images never created `/app/reports`, so a legacy source that never ran
a job has only `/app/logs` (PR comment 4067681849). The helper treats Docker's
not-found answer for that one path as an empty reports tree; a missing
`/app/logs` and every other copy error remain fatal, so a wrong container name
still cannot produce an empty "successful" migration.

Both supported preparation paths first create or repair the unmounted
`.docker-runtime` parent as the invoking operator with mode `0700`, using the
same privileged selection when an earlier root-owned parent must be repaired.
This keeps the parent private while allowing that ordinary operator to create
the same-filesystem `.migration.*` staging directory. The `logs` and `reports`
leaves remain separately owned by UID/GID `10001` with mode `0700`; repairing
the parent never broadens leaf ownership or permissions. The migration helper
applies the same parent repair before its unprivileged destination checks and
`mktemp` staging (PR comment 4067362064), so running it alone after a raw
`sudo install` of the leaves or a Docker-created bind source no longer fails.

The supported `docker-build.sh` path creates the empty runtime roots and uses
privileged traversal that propagates any walk failure before Compose build/start.
It requires every existing entry in `.docker-runtime/logs` and
`.docker-runtime/reports` to be owned by UID/GID 10001. Files must have owner
read plus write (`0600`), directories must have owner read, write, and
execute/search (`0700`), and symlinks, FIFOs, and other unsupported entry types
are rejected after privileged metadata/type inspection. This avoids
top-level-only, traversal, directory mode-`0300`, and SQLite file mode-`0200`
false greens. Its advertised manual command runs `python3` as `spider`. The
fullstack API uses `Dockerfile.api` and explicit UID/GID `10001`, so its
API-spawned subprocesses share the same runtime owner.
`tests/unit/test_docker_reports_persistence_contract.py` inventories every
shipped `*compose*.yml` and `*compose*.yaml`, requires every declared workload
service to have its own writable **exact**
`../.docker-runtime/reports:/app/reports` host bind, and rejects named volumes,
alternate sources, read-only mounts, non-durable `tmpfs`, wrong-service, and
ancestor `/app` mounts. It also reads the five database/report defaults from
`config.py.example` and requires them to resolve below that `/app/reports` bind.

The fullstack API's two runtime binds now use Compose's
`create_host_path: false`, and `./docker/prepare-runtime-directories.sh`
creates both ignored host sources as UID/GID `10001` before `up`; this prevents
a fresh documented launch from creating root-owned paths through short bind
syntax. The preparation and migration helpers share UID-aware privilege
selection: root executes directly without requiring `sudo`, while a non-root
operator uses `sudo`. The default Compose quick start calls that preparation
helper instead of raw `sudo install` commands (PR comment 4067681852), so a
root host without `sudo` can follow it.
Runtime validation also reads descendant metadata and
type using that same authority as traversal, so a valid private `0750` tree is
not rejected merely because the invoking operator cannot search it.

The root `.dockerignore` explicitly excludes `/.docker-runtime/`. Every shipped
Compose build with the repository root as its context therefore omits runtime
SQLite mirrors, reports, and logs before the context is sent to a builder.

The 2026-09-26 PR #313 review round closed six remaining gaps:

- `docker-build.sh` ran privileged `stat` for every runtime entry (twice with
  GNU `stat`), so `Defaults timestamp_timeout=0` could prompt once per file and
  large trees were slow. It now detects the `stat` flavor once, then reads every
  entry's metadata in one privileged `find ... -exec sh -c ... stat {} +` walk
  per runtime directory. Entry names stay in NUL-delimited records, and a failed
  walk still stops the script before Compose.
- The disposable smoke's cleanup no longer raises over an in-flight smoke
  failure. It prints the resource-prefix warning and re-raises the original
  error; it raises its own cleanup error only when the smoke itself passed.
- The paired Docker quick start, fullstack guide, and developer smoke checklist
  are marked new-deployment-only: an existing deployment must finish migration
  and cutover before any Compose command.
- The default Compose file's `logs` and `reports` binds now use long syntax with
  `create_host_path: false`, like the fullstack file, so a missing source fails
  instead of being created root-owned. The contract test pins both binds. The
  smoke first learns how the running Compose release reports that flag, because
  releases before compose-go v2.10.0 omit `false` and later ones omit the default
  `true`. These smoke changes have not yet run against a Docker daemon.
- The upgrade guard and the guide named no cutover after a successful
  migration: the guard kept refusing the still-named source and offered only
  the helper, which then refuses its non-empty destination. Both now give the
  maintenance-window sequence: stop the source, migrate, disable its restart
  policy, rename it to `javdb-spider-pre-migration` as a rollback copy, and
  rerun `docker-build.sh`.
- `prepare-runtime-directories.sh` and `docker-build.sh` ran privileged
  `install -d` before any path check. `install -d` follows symlinks, so a
  linked `.docker-runtime` (Git can track one despite `.gitignore`) or a linked
  leaf let root re-own and re-mode the link's target, such as `/etc`. Both now
  refuse a symlinked or non-directory runtime path first, checking the parent
  before its entries; the migration helper already refused them.

## Side Effects

The mount preserves local SQLite mirrors and operational artifacts across
recreation; it does not promote SQLite over D1, which remains authoritative.
The automated script intentionally refuses an unprepared or untraversable
runtime tree rather than continuing with a warning. ACL-only access is supported
only for direct Docker Compose execution: `docker-build.sh` does not inspect
effective ACLs, so its supported path requires the documented numeric UID/GID
and owner mode gate. Docker Desktop ownership mappings still require a local
write check.

## Follow-Up

- [x] Persist the canonical `/app/reports` root in both supplied Compose deployments.
- [x] Align the standalone command, setup script, Dockerfile, and paired handbook documentation.
- [x] Document safe non-root `spider` ownership, privileged traversal, both copy-first migration paths, and the direct-Compose ACL-only boundary.
- [x] Add workload-scoped durable writable Compose deployment-contract regressions and automated setup gates for ancestor mounts, traversal failures, directory search bits, and existing runtime descendants/files.
- [x] Prepare fresh fullstack bind sources before `up`, prevent Compose from root-creating them, use traversal authority for descendant metadata/type, and support root hosts without `sudo` during migration.
- [x] Require owner `0700` directory access, reject all unsupported runtime entry types, document least-privilege descendant chmod remediation, and pin the Compose contract to the shipped host-bind source and target.
- [x] Replace localized type strings with numeric mode bits, prepare missing roots with exact install UID/GID/mode, quiesce and restore migration sources, preserve job logs, and clean up failed copies.
- [x] Repair the unmounted runtime parent for the invoking operator before preparing private spider-owned leaves, and exclude `/.docker-runtime/` from every shipped root Docker build context.
- [x] Correct paired fullstack deployment and developer smoke instructions; add `docker/smoke-reports-persistence.py` for repeatable image/UID, persistence, WAL consistency, and source-state checks.
- [x] Refuse automatic recreation of legacy or uncertain layouts before build and immediately before up; check stopped containers and both exact new binds, and reject self-copy migrations.
- [x] Repair the runtime parent inside the migration helper as well, and migrate a legacy source without `/app/reports` as an empty reports tree while keeping missing logs and other copy failures fatal.
- [x] Call the sudo-free preparation helper from the default Compose quick start, pin every documented first start to prepare before `up`, and align the paired smoke-checklist step order.
- [x] On 2026-09-24, `docker/smoke-reports-persistence.py --image <stand-in>` passed against a real Docker 29.3.1 daemon (root operator, cgroup v1): Compose normalization, UID/GID `10001` write/remove/recreate/read, and running/stopped WAL migrations. The stand-in was `python:3.11-slim` with `Dockerfile.api`'s `useradd -m -u 10001` user, `/app/logs`, `/app/reports`, and `USER spider`. A running pre-fix-layout source without `/app/reports` also migrated as an empty reports tree plus its logs.
- [ ] Repeat the smoke with an image built from `docker/Dockerfile.api` and with a non-root `sudo` operator. The verification host could not build that image: its apt and rustup steps need network access that host's proxy does not provide.
- [x] Read runtime metadata in one privileged walk per runtime directory instead of per-entry `sudo stat` (PR #313 review [discussion_r4109801671](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/313#discussion_r4109801671)).
- [x] Keep a smoke cleanup failure from masking an in-flight smoke error ([discussion_r4109801673](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/313#discussion_r4109801673)).
- [x] Mark the paired Docker quick start, fullstack guide, and smoke checklist as new-deployment-only until migration and cutover finish ([discussion_r4109801675](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/313#discussion_r4109801675)).
- [x] Stop the default Compose file from creating missing runtime bind sources, and verify both binds in the contract test and smoke ([discussion_r4109801680](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/313#discussion_r4109801680)).
- [x] Give a runnable cutover after a successful container migration in the upgrade guard and the paired guide ([discussion_r4109957966](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/313#discussion_r4109957966)).
- [x] Refuse symlinked or non-directory runtime paths before any privileged `install -d` ([discussion_r4109987477](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/313#discussion_r4109987477)).
- [x] Fixing PR: [#313](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/313).
