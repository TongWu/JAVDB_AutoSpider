# Documentation Index

This directory contains all project documentation, organized by audience.

## Design Records (`design/`)

Architecture decision records, implementation plans, bug fix records, and architecture analyses.

- [CONTEXT.md](design/CONTEXT.md) — Domain language glossary
- [architecture/](design/architecture/) — Module mappings and reorganization plans
- [2026-09-19 audit reservations](design/architecture/2026-09-19-audit-issue-reservations.md) ([中文](design/architecture/2026-09-19-audit-issue-reservations.zh.md)) — 14 defect issues and five improvement proposals with reserved BFR/ADR numbers
- [ADR-061 consumer configuration evidence](design/ADR-061-Consumer-Config-Job-Snapshots/ADR-061-consumer-config-job-snapshots.md) — accepted design; implementation pending independent review
- [design/](design/) — Design records organized by ADR/BFR folder, with IMPs co-located inside parent ADR folders
- [_archive/](design/_archive/) — Completed or superseded ADR/BFR folders
- [_templates/](design/_templates/) — ADR and BFR templates

## For Self-Hosters (`handbook/en/self-hoster/` | `handbook/zh/self-hoster/`)

From-scratch setup guides for all deployment scenarios.

| Guide | English | 中文 |
|-------|---------|------|
| Local Setup | [local-setup.md](handbook/en/self-hoster/local-setup.md) | [local-setup.md](handbook/zh/self-hoster/local-setup.md) |
| GitHub Actions | [github-actions-setup.md](handbook/en/self-hoster/github-actions-setup.md) | [github-actions-setup.md](handbook/zh/self-hoster/github-actions-setup.md) |
| Docker Deploy | [docker-deploy.md](handbook/en/self-hoster/docker-deploy.md) | [docker-deploy.md](handbook/zh/self-hoster/docker-deploy.md) |
| Proxy Coordinator | [proxy-coordinator.md](handbook/en/self-hoster/proxy-coordinator.md) | [proxy-coordinator.md](handbook/zh/self-hoster/proxy-coordinator.md) |
| Proxy Setup | [proxy-setup.md](handbook/en/self-hoster/proxy-setup.md) | [proxy-setup.md](handbook/zh/self-hoster/proxy-setup.md) |
| CloudFlare Bypass | [cloudflare-bypass.md](handbook/en/self-hoster/cloudflare-bypass.md) | [cloudflare-bypass.md](handbook/zh/self-hoster/cloudflare-bypass.md) |
| JavDB Login | [javdb-login.md](handbook/en/self-hoster/javdb-login.md) | [javdb-login.md](handbook/zh/self-hoster/javdb-login.md) |
| Rust Installation | [rust-installation.md](handbook/en/self-hoster/rust-installation.md) | [rust-installation.md](handbook/zh/self-hoster/rust-installation.md) |
| Web UI Deploy | [web-ui-deploy.md](handbook/en/self-hoster/web-ui-deploy.md) | [web-ui-deploy.md](handbook/zh/self-hoster/web-ui-deploy.md) |
| Configuration Reference | [configuration.md](handbook/en/self-hoster/configuration.md) | [configuration.md](handbook/zh/self-hoster/configuration.md) |

## For Developers (`handbook/en/developer/` | `handbook/zh/developer/`)

Architecture, API docs, and contribution guides.

| Guide | English | 中文 |
|-------|---------|------|
| API Usage Guide | [api-usage-guide.md](handbook/en/developer/api-usage-guide.md) | [api-usage-guide.md](handbook/zh/developer/api-usage-guide.md) |
| CLI Reference | [cli-reference.md](handbook/en/developer/cli-reference.md) | [cli-reference.md](handbook/zh/developer/cli-reference.md) |
| History System | [history-system.md](handbook/en/developer/history-system.md) | [history-system.md](handbook/zh/developer/history-system.md) |
| Native Parser Property Corpus | [native-parser-property-corpus.md](handbook/en/developer/native-parser-property-corpus.md) | [native-parser-property-corpus.md](handbook/zh/developer/native-parser-property-corpus.md) |
| Pipeline Test Harness | [pipeline-test-harness.md](handbook/en/developer/pipeline-test-harness.md) | [pipeline-test-harness.md](handbook/zh/developer/pipeline-test-harness.md) |
| Production Storage Test Profile | [storage-test-profile.md](handbook/en/developer/storage-test-profile.md) | [storage-test-profile.md](handbook/zh/developer/storage-test-profile.md) |
| Publish to Public | [publish-to-public.md](handbook/en/developer/publish-to-public.md) | [publish-to-public.md](handbook/zh/developer/publish-to-public.md) |
| Smoke Checklist | [smoke-checklist.md](handbook/en/developer/smoke-checklist.md) | [smoke-checklist.md](handbook/zh/developer/smoke-checklist.md) |

## For Operators (`handbook/en/ops/` | `handbook/zh/ops/`)

Rollback procedures, troubleshooting, and daily maintenance.

| Guide | English | 中文 |
|-------|---------|------|
| D1 Rollback | [d1-rollback.md](handbook/en/ops/d1-rollback.md) | [d1-rollback.md](handbook/zh/ops/d1-rollback.md) |
| D1 Backup Restore Rehearsal | [d1-rehearsal.md](handbook/en/ops/d1-rehearsal.md) | [d1-rehearsal.md](handbook/zh/ops/d1-rehearsal.md) |
| Troubleshooting | [troubleshooting.md](handbook/en/ops/troubleshooting.md) | [troubleshooting.md](handbook/zh/ops/troubleshooting.md) |
| Logging | [logging.md](handbook/en/ops/logging.md) | [logging.md](handbook/zh/ops/logging.md) |
| Migration Scripts | [migration-scripts.md](handbook/en/ops/migration-scripts.md) | [migration-scripts.md](handbook/zh/ops/migration-scripts.md) |
| Torrent Quality Evidence | [torrent-quality-evidence.md](handbook/en/ops/torrent-quality-evidence.md) | [torrent-quality-evidence.md](handbook/zh/ops/torrent-quality-evidence.md) |
