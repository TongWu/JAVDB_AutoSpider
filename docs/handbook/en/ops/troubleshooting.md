# Troubleshooting

Common issues and their solutions for JAVDB AutoSpider.

## Table of Contents

- [Spider Issues](#spider-issues)
- [qBittorrent Issues](#qbittorrent-issues)
- [Git Issues](#git-issues)
- [Proxy Issues](#proxy-issues)
- [JavDB Login Issues](#javdb-login-issues)
- [CloudFlare Bypass Issues](#cloudflare-bypass-issues)
- [Downloaded Indicator Issues](#downloaded-indicator-issues)
- [Debug Mode](#debug-mode)
- [GitHub Actions Specific Issues](#github-actions-specific-issues)
- [AI Operations Diagnosis](#ai-operations-diagnosis)

## Spider Issues

**No entries found / "No movie list found"**
- Check if javdb.com is accessible from your machine or proxy (open in a browser).
- If using a proxy, verify the proxy is running and reachable.
- For custom URL scraping (`--url`), ensure you have a valid session cookie. Run `python3 -m apps.cli.login` to refresh it.
- Check if CloudFlare is blocking access. If CF bypass is configured, verify the CF bypass service is running.

**Connection errors / timeouts**
- Verify internet connectivity.
- Check if javdb.com is experiencing downtime.
- If behind a corporate firewall, ensure outbound HTTPS traffic is allowed.

**"The installed curl_cffi cannot impersonate ..."**
- The spider refuses to start because the installed `curl_cffi` is too old to imitate the browser it is configured for. Without this check every page would fail once inside the client and wait twice, at more than twice the normal time per page.
- Update it in the environment that runs the spider: `pip install -r requirements.txt`.

**The crawl is slower than expected**
- Every proxy logs a `Pace:` line after every 10 minutes of work and at the end of a phase, once it has 10 pages: pages, seconds per page (without the time it waited for work), current penalty, seconds added by the coordinator, and first attempts that failed, by HTTP status or error type.
- A penalty above 1.00 means JavDB answered that proxy with a Cloudflare challenge, 403, 429 or 503 within the last 5 minutes, and only that proxy slows down (look for `HTTP ... from the site; slowing down`). A missing page (404) or a connection error does not slow it down.
- Many failed first attempts of one error type point to a local fault, not to JavDB.

**"Page not found (404)" in the log**
- JavDB has no page at that URL. The spider stops at the first 404: it does not try the bypass or another proxy, and no proxy is charged. Check the URL, not the proxies.

**CSV not generated**
- Check that the `reports/DailyReport/` directory exists (it is created automatically, but verify if running in an unusual environment).
- In `--dry-run` mode, CSV files are intentionally not written.
- Review spider logs (`logs/spider.log`) for errors during the run.

**CSV contains only a header row**
- Expected when every index entry was filtered out (already in history, already in rclone inventory, or a release-date skip). The run reports `parsed 0` and is not a failure.
- The spider always materialises the CSV it reports downstream, so the uploader sees an empty-but-valid file and exits cleanly with "No torrent links found in CSV file".

**Spider fails with "No magnet extracted from N detail pages"**
- The run attempted at least 10 detail pages (parsed + failed) and extracted no magnet from any of them. That points to a JavDB markup change or to detail pages being unreachable, not to a quiet day, so the run exits non-zero instead of reporting success (BFR-051, BFR-052).
- The run result's `failure_reason` is `detail_fetch_failed` when no detail page could be fetched or parsed at all (Cloudflare or login wall on detail pages only, or `div#magnets-content` removed), and `zero_magnets_extracted` when pages parsed but had no magnet.
- Check the failed movies list in the run summary, then fetch one detail page and compare its magnet list markup with `javdb/parsing/fallback/detail_parser.py` and the Rust parser.

**Spider fails with "All N parsed detail pages lacked the tags / lead gender a content-filter rule needs"**
- A tag `include` / `regex_include` or `require_lead` rule could not read its data on any of at least 10 parsed pages (`failure_reason` `content_filter_data_missing`). Such pages are kept rather than dropped, but the detail parser has likely stopped reading tags, actors or gender.
- Compare the tag and actor markup of one detail page with the parsers. A strict rule that drops movies on real data never triggers this.

**Daily spider fails with "Index guard: ..."**
- A daily run checks its index scan before it fetches any detail page or opens a session, so a failure here stages nothing and a rerun starts clean (BFR-052). Ad-hoc runs (`--url`) and `--href-file` runs fail here only when no index page at all could be read (`index_pages_unread`), for example because the listing URL does not exist (BFR-055). The other checks and the warning below do not apply to them.
- `index_pages_unread`: an index page in the daily range could not be read after the full proxy / CF-bypass fallback (or the pool died). Under `--all`, only an unread page followed by a readable one fails the run; unread pages at the end of the sweep still end it. Re-run DailyIngestion the same day, before yesterday-badged movies age out.
- `index_end_of_content`: a daily page looked like the end of the listing (empty `movie-list`, `empty-message` or "No result"). The homepage never ends inside the scan, so this is markup drift or a block page.
- `index_page1_not_fresh`: page 1 had no cards, or none carried a today/yesterday badge (`今日新種` / `Today` ...). Page 1 lists the newest magnets, so this is badge, tag or card markup drift, not a quiet day.
- `index_page1_magnet_labels_missing`: at least 3 fresh page-1 cards, and at least a quarter of them, carry no known magnet label (`含磁鏈` / `DL` / `含中字磁鏈` / `CnSub DL` / `含LTX磁鏈` / `LTX DL`), most likely a renamed or newly added label.
- For the last two, run `IndexProbe.yml` and read its `tag_histogram` for the new labels, then update the sets in `javdb/pipeline/index_selection.py`.
- A page 1 where fewer than half of the cards are fresh only logs `Index guard warning: ...` (also in the step summary and the email); the run stays green.

## qBittorrent Issues

**Cannot connect to qBittorrent**
- Verify qBittorrent is running and the Web UI is enabled (**Tools > Preferences > Web UI > Enable**).
- Check `QB_URL` in config.py includes the protocol (`http://` or `https://`) and port.
- If using HTTPS with a self-signed certificate, set `QB_VERIFY_TLS = False` in config.py.
- Test connectivity: `curl -k https://YOUR_QB_URL/api/v2/app/version`

**Login failed**
- Verify `QB_USERNAME` and `QB_PASSWORD` in config.py.
- Check if qBittorrent has IP-based access restrictions enabled.
- Some qBittorrent versions require the "Bypass authentication for clients on localhost" option.

**CSV file not found**
- Run the spider first to generate the CSV file.
- Check that the spider completed successfully (exit code 0).
- Verify the CSV path in the uploader matches the spider output directory.

## Git Issues

**Authentication failed**
- Use a personal access token (PAT) instead of a password. Generate one at **GitHub > Settings > Developer settings > Personal access tokens**.
- Verify `GIT_USERNAME` and `GIT_PASSWORD` (the PAT) in config.py.

**Repository not found**
- Check `GIT_REPO_URL` for typos.
- Ensure the PAT has `repo` scope for private repositories.

**Branch issues**
- Ensure `GIT_BRANCH` matches an existing branch in your repository.
- For new repositories, create the branch first or use `main`.

**Concurrent runs conflict on shared report files**
- Append-only report files (`reports/D1/*.jsonl`, dated `reports/DailyReport/**` and `reports/AdHoc/**` CSVs, `reports/pikpak_bridge_history.csv`) carry `merge=union` in `.gitattributes`, so the auto-commit rebase keeps both runs' appended lines automatically.
- Whole-file snapshot reports (`reports/parsed_movies_history.csv`, `reports/rclone_inventory.csv`, `reports/dedup_history.csv`, `reports/D1/d1_port_summary.json`) are deliberately excluded: on conflict the push step keeps this run's version (`git rebase -X theirs`) and emits a workflow warning naming the files — check the run's annotations if rows look missing after overlapping runs.

## Proxy Issues

**All proxies banned during a run**
- Ban state is session-scoped (in-memory only). The next run starts with a clean slate and retries all proxies.
- Check spider logs for ban-related messages.
- Consider adding more proxies to the pool.
- Verify proxies can actually reach javdb.com: `curl -x http://proxy:port https://javdb.com`

**Spider exits with code 2**
- Exit code 2 indicates a proxy ban was detected during the session.
- A ban that leaves a daily index page unread now fails earlier, with exit 1 and `Index guard: index_pages_unread` (see Spider Issues).
- Session-scoped cooldowns apply for that run only.
- Add more proxies or wait for the next scheduled run.

**Cooldown not working as expected**
- Proxy bans are session-scoped (in-memory only). Restarting the spider resets all ban state.
- There is no persistent ban file or database table.

**Ban false positives**
- Verify javdb.com is actually accessible from the proxy IP (test in a browser through the proxy).
- Check for CloudFlare challenges that look like bans.

**500 Internal Server Error / connection refused**
- Check if the proxy server is running and accessible.
- Verify proxy credentials (username/password).
- If the password contains special characters, URL-encode them:
  ```python
  from urllib.parse import quote
  password = "My@Pass!"
  encoded = quote(password, safe='')
  # Output: My%40Pass%21
  ```
- Test the proxy manually: `curl -x http://username:password@proxy:port https://javdb.com`

**Special characters in proxy passwords**

Common characters that need URL encoding:

| Character | Encoded |
|---|---|
| `@` | `%40` |
| `:` | `%3A` (only in password, not the separator after `@`) |
| `/` | `%2F` |
| `?` | `%3F` |
| `#` | `%23` |
| `&` | `%26` |
| `=` | `%3D` |
| `+` | `%2B` |
| Space | `%20` |
| `!` | `%21` |

Example: `http://user:My@Pass!123@proxy:8080` becomes `http://user:My%40Pass%21123@proxy:8080`

## JavDB Login Issues

**Login failed -- incorrect captcha**
- Captcha is case-sensitive. Try again for a new captcha.
- Consider using the GPT-4o Vision API (`GPT_API_URL` / `GPT_API_KEY` in config.py) for automatic captcha solving.

**Login failed -- invalid credentials**
- Verify `JAVDB_USERNAME` and `JAVDB_PASSWORD` in config.py.
- Test the credentials in a browser first.

**Session cookie not working**
- Verify the cookie was updated in config.py after running the login script.
- Use the same proxy/network for both login and spider runs.
- Try logging in again -- cookies expire after days to weeks.

**When to re-run login:**
- Session cookie has expired (usually after days/weeks)
- Spider shows "No movie list found" on valid custom URLs
- JavDB returns age verification or login errors
- Before using `--url` for the first time

For detailed login troubleshooting and manual cookie extraction, see the [JavDB Login Guide](../self-hoster/javdb-login.md).

## CloudFlare Bypass Issues

**Connection refused to localhost:8000**
- Ensure the CF bypass service is running.
- Check if port 8000 is available: `netstat -an | grep 8000`
- Update `CF_BYPASS_SERVICE_PORT` in config.py if using a different port.

**"No movie list found" with CF bypass**
- Check CF bypass service logs for errors.
- Confirm the host speaks the dialect the spider uses — `GET /html?url=`
  (CloudflareBypassForScraping), not `POST /v1` (FlareSolverr). A host running
  the wrong service answers 404 and the failure is only visible at `DEBUG`.
- Try restarting the CF bypass service.

**Proxy + CF bypass not working**
- The CF bypass service must be running on the same server as the proxy.
- Verify proxy IP extraction is correct (check spider logs).
- Test with the command that matches your topology. The port is
  `CF_BYPASS_SERVICE_PORT` unless `CF_BYPASS_PORT_MAP` overrides it for that
  proxy — dialling the wrong one reports a healthy setup as broken:

  ```bash
  # CF_BYPASS_VIA_PROXY=False — service listens on the proxy's public IP
  curl "http://proxy_ip:8000/html?url=https%3A%2F%2Fjavdb.com%2F"

  # CF_BYPASS_VIA_PROXY=True — service is loopback-bound, reached
  # by tunnelling through the proxy
  curl -x http://proxy_ip:7890 "http://127.0.0.1:8000/html?url=https%3A%2F%2Fjavdb.com%2F"
  ```

- Or let the probe resolve the topology and port for you:
  `python3 -m apps.cli.ops.cf_bypass_probe --proxy <name> --verbose`

**Sweeping the whole bypass tier**

Run the probe to see, per proxy, whether JavDB is walled off and what each
bypass service actually answers:

```bash
python3 -m apps.cli.ops.cf_bypass_probe
```

Or dispatch `CFBypassProbe.yml` from the Actions tab. See the
[CLI Reference](../developer/cli-reference.md#cf-bypass-probe-cli).

**"Site-wide Cloudflare challenge detected" in the log**

JavDB is serving a challenge to every egress IP. No proxy is reported to the
coordinator for it, so the pool stays intact regardless of configuration.

The run also switches to bypass-first — but only when `CF_BYPASS_ENABLED` is
true. With the bypass tier disabled the message still appears while every
request stays on the direct path, so challenge-protected pages keep failing
until the wall comes down. It reverts to direct-first on the first direct fetch
that succeeds. See
[CloudFlare Bypass](../self-hoster/cloudflare-bypass.md#bypass-first-ordering).

## Downloaded Indicator Issues

**Indicators not added**
- Check if the history file (`reports/parsed_movies_history.csv`) exists and has the correct format.
- The history database (`reports/history.db`) is the primary source; the CSV is a legacy fallback.

**Uploader skipping too many torrents**
- Check if the history file contains outdated records that should be cleaned up.
- Use `--ignore-history` to bypass history checking for a single run.

**History format issues**
- The system automatically migrates old formats. If issues persist, run:
  ```bash
  python3 javdb/migrations/tools/update_history_format.py
  ```
- See [migration-scripts.md](migration-scripts.md) for all available migration tools.

## Debug Mode

To see detailed operations, increase the log level. The environment variable takes precedence over config.py:

```bash
# Enable debug logging
export LOG_LEVEL=DEBUG

# Optional: force the legacy 4-field format on the console while
# investigating a log-format issue
export LOG_STYLE=verbose

# Optional: turn off ::group:: folding in CI when scraping raw logs
export LOG_GITHUB_GROUPS=off
```

Or set it in config.py:

```python
LOG_LEVEL = 'DEBUG'
```

### What DEBUG reveals

- **Proxy pool details**: Per-proxy success rate, last-ok, last-fail timestamps (at `INFO` only the single-line summary `available=N/total / cooldown=K / banned=B` is shown)
- **Rust extension logs**: Rust-side log targets (`javdb_rust_core::proxy::pool`, etc.) flow through the Python formatter via `pyo3_log` and appear with short display names: `ProxyPool`, `BanManager`, `FetchEngine`, `Parser`
- **Database operations**: Detailed SQL queries and row counts
- **HTTP requests**: Full request/response details for debugging connectivity

## GitHub Actions Specific Issues

**ARTIFACT_KEY not configured**
- Every job guards against a missing `ARTIFACT_KEY` secret. Add it under **Settings > Secrets and variables > Actions > Secrets**.

**Cron not firing**
- GitHub disables scheduled workflows on repositories with no commit activity for 60 days. Push a commit or manually trigger a run.

**Email not sent from CI**
- Check `SMTP_*` secrets are configured.
- Gmail requires an App Password, not your regular login password.
- The email job exits with code 2 when SMTP send fails (so CI does not silently mark it as "notified").

**Rollback failures**
- Check the rollback log artifact (14-day retention).
- Manual rollback: **Actions > RollbackD1 > Run workflow** with the session ID.
- See [d1-rollback.md](d1-rollback.md) for the full SOP and dispatch matrix.

## AI Operations Diagnosis

ADR-026 adds a read-only diagnosis assistant for failed ingestion runs and D1 operational incidents. It collects a compact evidence bundle, runs deterministic detectors, optionally uses an AI synthesis adapter, persists an `OpsIncidents` record, and prints a structured summary.

Manual run:

```bash
python3 -m apps.cli.ops.diagnose_run \
  --run-id 123456789 \
  --attempt 1 \
  --session-id 20260527T120000.000000Z-abcd-0001 \
  --workflow-name DailyIngestion \
  --workflow-result failure \
  --json
```

The assistant is advisory only. It does not roll back sessions, rerun workflows, modify D1, or delete qBittorrent tasks.

### Incident History And Similarity

The diagnostics API exposes persisted incidents at:

```bash
curl -H "Authorization: Bearer <token>" \
  "<api>/api/diag/ops-incidents?status=open&incident_type=failed_ingestion"
```

The web UI shows the same read-only records under **Diagnostics -> Ops Incidents**. Similar incidents are based on deterministic feature overlap: incident type, confidence, trigger source, text tokens, unsafe action tokens, and evidence kinds. The score is explainable and does not use embeddings in Phase 2.

The page is for investigation only. It cannot roll back, rerun, delete, apply drift fixes, or mark recovery work resolved.

### Gated Remediation Proposals

ADR-026 Phase 3 can attach remediation proposals to an incident. A proposal is an auditable recommendation, not an executed job. The system may show a runbook link or command preview, but an operator must still run the underlying rollback, rerun, drift apply, qB inspection, or recovery command manually.

Proposal states:

- `proposed` - generated by the deterministic policy.
- `approved` - an admin accepted the recommendation after review.
- `rejected` - an admin declined it.
- `expired` - no longer valid for the current incident state.

Safety levels:

- `safe_to_prepare` - safe to show as a next read-only step.
- `requires_review` - review the required checks before using the command preview.
- `blocked` - do not act until blocked reasons are resolved.

### Proactive Incident Alerting

ADR-026 Phase 4 can proactively alert operators when an incident is detected. After an incident is persisted to D1, a deterministic policy decides whether to alert. Delivery itself is handled by the existing ADR-039 notify dispatch; this layer only decides whether to fire and records what happened. It does not run remediation.

Alert policies are operator-tunable per incident type:

- `enabled` - whether this incident type alerts at all.
- `min_confidence` - alert only when the diagnosis confidence is at least this level (`low` < `medium` < `high`).
- `channels` - optional ADR-039 backend names to allow for this policy. Empty means use the normal ADR-039 active backend list; non-empty values filter the dispatch through ADR-039's existing backend selection.

Alert event states:

- `fired` - a matching enabled policy existed, confidence met the threshold, and this process claimed the incident-level alert before handing delivery to ADR-039.
- `suppressed` - an alert had already fired for this incident (deduplicated on `incident_id`).
- `skipped` - no matching enabled policy, the incident confidence was below the policy threshold, or no configured policy channel matched an active ADR-039 notify backend (`no_delivery`).

Alerting is opt-in and best-effort: a delivery failure is logged but does not crash diagnosis, and the alert event is still recorded for audit.
