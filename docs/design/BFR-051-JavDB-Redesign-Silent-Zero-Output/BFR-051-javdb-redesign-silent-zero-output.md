# BFR-051: JavDB redesign caused 74 days of silent zero output and a dedup purge

**Status**: Mitigated
**Date**: 2026-11-19
**Severity**: Critical
**Affected**: `javdb/rust_core/src/scraper/detail_parser.rs`, `javdb/parsing/fallback/detail_parser.py`, `javdb/spider/auth/login.py`, `javdb/rust_core/src/dedup_ops.rs`, `javdb/spider/services/dedup_query.py`, `javdb/rust_core/src/magnet_extractor.rs`, `javdb/parsing/magnet_categorize.py`
**Related**: [PR #323](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/323), [PR #325](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/325), [PR #326](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/326), [PR #327](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/327), [PR #328](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/328)

---

## Symptom

- **Zero output from 2026-09-07 to 2026-11-19 (74 days).**
  - Daily #317 (2026-09-06) was the last run that added torrents (41).
  - From Daily #318 onward every movie logged `No suitable magnet found` and every report CSV was header-only. qBittorrent received nothing.
  - Every run still finished green.
- **Login stopped working.**
  - The log showed `No captcha detected` and then `Incorrect captcha code` (or a Cloudflare 403) on every attempt.
  - The AI captcha solver was never called.
- **Data loss.** AdHoc run #76 (2026-11-19), started to verify the login fix, ran with all filters disabled. Its dedup executor purged **121 `无码破解` GDrive folders** (`Purged: 121, failed: 11`).

## Root Cause

1. **Detail-page magnets.**
   - The redesign changed each magnet row from `<div class="item columns is-desktop …">` to `<div class="item " data-files=…>`. Both parsers matched the old class string only.
   - Because `#magnets-content` still existed, `parse_success` stayed `True`. A structural break therefore looked exactly like "this movie has no torrents".
2. **Login.**
   - The captcha `<img>` now has no `src` (JS builds `/rucaptcha/?t=<ms>`), and the form posts JSON to `/auth/signin`.
   - The old code needed `img[src]` and posted to `/user_sessions`.
   - It then classified failures by searching the HTML for the word 验证码. The re-rendered form always contains that word, so every failure read as a wrong captcha.
3. **Dedup purge (design flaw).**
   - `check_dedup_upgrade` inferred "non-hacked torrent ⇒ 无码" and marked every 无码破解 folder as replaceable ("Sensor upgrade").
   - That inference is wrong on its own: a non-hacked torrent is 有码, so this deleted the other family's copy.
   - With zero parsed magnets every flag was False, so the rule fired on every movie even though nothing would replace the deleted folders.
4. **Why it stayed silent.**
   - Zero torrents is a legitimate per-movie outcome.
   - No check compared "movies found" with "torrents extracted" across a run.
   - The site-contract sentinel had no canary anchors configured.

## Fix

| Area | PR | Change |
|---|---|---|
| Login | #323 | Find the captcha via the `_rucaptcha` input and the data attribute; POST to the form's `/auth/signin` with `X-CSRF-Token`; parse the `{ok, errors}` JSON (including HTTP 422) |
| Captcha accuracy | #325 | Local ddddocr pair re-fetches the image until both models agree on 5 letters; AI solver as fallback (live test: about 80% of login attempts had a correct captcha) |
| Magnet parsing | #326 | Match the `item` class token; read the file count from `data-files` |
| Dedup rules | #327 | One 中字 copy per family (有码 / 无码); a 中字 torrent replaces only 无字 copies of its own family; no torrents ⇒ no candidates; the rclone skip requires 中字 in both families |
| Magnet selection | #328 | Rank resolution > size > date; `-UC`-style names are never 有码中字 |
| Backfill | #329 | `apps.cli.ops.backfill_hrefs` + spider `--href-file` + `DailyIngestion` `backfill_*` inputs |
| ed2k rows | (follow-up PR) | The detail page also lists `ed2k://` rows. Both parsers now keep only `magnet:` hrefs; `2026_11_20_delete_ed2k_torrent_history.sql` removes the ed2k links Daily #393 committed to TorrentHistory |
| Empty VideoCode | (follow-up PR) | A movie visited without new torrents is staged visit-only, and that stage had no `VideoCode`, so the commit created its MovieHistory row with `VideoCode=''`. The visit stage now carries the code. `--href-file` accepts lines without a code: the detail runner takes it from the detail page, runs the rclone filter after the fetch, and the visit stage writes the code back to D1 |

## Side Effects

- **Daily #393 (2026-11-20), the first run with the fixes, hit a new redesign artefact.**
  - The magnet list now also contains `ed2k://` rows. The parser took them as magnets, and the size-first ranking picked them: 70 of 168 picks were ed2k.
  - qBittorrent rejected all 70 with HTTP 409.
  - Re-download upgrades whose replacement was ed2k purged **7 folders**: ABF-120 有码-无字, SSIS-349 无码破解-无字, and MXGS-346 / RKI-736 / SSNI-319 / IPTD-607 / REAL-799 有码-无字.

- **The first backfill batch (2026-11-21) skipped 191 of 300 movies:** their MovieHistory rows had an empty `VideoCode` (see the Empty VideoCode fix), and `--href-file` then required a code. Re-run the batches from `backfill_after_id=0` after the fix; the 109 movies that batch recovered now own TorrentHistory rows and are not exported again.
- Spider-time dedup no longer deletes across families. Cleanup that used to happen as a side effect of the wrong "Sensor upgrade" rule now happens only through the weekly folder dedup.
- The magnet pick is now the best quality rather than the newest. Re-download thresholds compare against history sizes recorded under the old pick.

## Follow-Up

- [ ] Restore the 121 purged folders from the Google Drive trash (owner, in progress). Then re-sync `RcloneInventory` / `DedupRecords` in D1.
- [ ] Restore the 7 folders Daily #393 purged for ed2k replacements.
- [x] Recover the ed2k-affected categories, in this order, after the parser filter is merged. Run every step while no ingestion is in flight: no `DailyIngestion` / `AdHocIngestion` running, and no session left `in_progress` or `finalizing`.
  - Done 2026-11-21 (`DailyIngestion` run 44874803318, after the D1 delete): 66 of the 70 movies got a real magnet (63 无字, 3 破解无字).
  - qBittorrent accepted all 66; no rejected adds. The other 4 already had their categories in history.
  1. Export the affected movies **before** deleting anything. Backfill batches only select movies with no TorrentHistory at all, so a movie that keeps other rows would otherwise never be revisited.
     ```sql
     SELECT DISTINCT m.Href, m.VideoCode
     FROM MovieHistory m JOIN TorrentHistory t ON t.MovieHistoryId = m.Id
     WHERE t.MagnetUri LIKE 'ed2k:%';
     ```
  2. Apply `2026_11_20_delete_ed2k_torrent_history.sql` to `javdb-history`.
  3. Write the export as `<href>\t<video_code>` lines and run `python3 -m apps.cli.spider --href-file <file>`, then upload as usual. In GitHub Actions, dispatch `DailyIngestion` with the pairs in `href_list` and `enable_dedup=false`, `enable_redownload=false`. This re-picks the cleared categories from real magnets. Leave dedup off here: the goal is only to restore the cleared categories, not to replace existing folders.
  4. Check the uploader log of that run for `Failed to add torrent` / `Error adding torrent` lines. The uploader unstages a rejected add (item below); since the BFR-052 follow-up a failed unstage is handed to the session commit, which retries it and refuses to commit if it still fails. Only on a run before those changes is the rejected magnet committed as downloaded, blocking a retry of its category, so clean it up as follows.
     - The log line names only the title, `<video_code> [<label>]`. Take the magnet from the CSV that run wrote: the row with that `video_code`, column `hacked_subtitle` / `hacked_no_subtitle` / `subtitle` / `no_subtitle` for label `Hacked+Subtitle` / `Hacked-NoSubtitle` / `Subtitle` / `NoSubtitle`.
     - Delete exactly that row: `DELETE FROM TorrentHistory WHERE MagnetUri = '<magnet from the CSV>';`.
     - Repeat steps 3–4 for those movies until a run logs no rejected adds. A movie still rejected after a retry goes on an explicit not-recovered list in this BFR instead of being retried forever.
     - Finally compare the run logs against the export: every movie should be processed, skipped with a reason, or on the not-recovered list.
- [x] Make dedup deletions wait until the replacement torrent is actually accepted by qBittorrent (#331: the executor purges a spider dedup record only once `AcquisitionOutcome` shows qB queued its replacement after detection).
- [x] Commit `TorrentHistory` only for torrents qBittorrent accepted: after the add loop, the uploader drops the session's `PendingTorrentHistoryWrites` rows for every magnet that was never accepted in that run, so the commit no longer records it as downloaded. A failed unstage (`Could not unstage history`) is written to `reports/D1/unstage_retry/<session_id>.json` and retried by the session commit before draining; the commit fails instead of recording the magnet if the retry fails too (BFR-052).
- [x] Run the backfill batches (`DailyIngestion` with `backfill_after_id=0`, 300 per batch) until the summary reports nothing left.
  - Done 2026-11-21 in 8 runs. The first loaded only 109 of 300 movies (empty `VideoCode`, see Side Effects).
  - After the Empty VideoCode fix, 7 batches from `backfill_after_id=0` covered the remaining 1,845 movies.
  - 2,354 torrents added, none rejected; every session commit succeeded.
  - Left in D1 since 2026-09-07: 29 movies without TorrentHistory (history already had their categories, or rclone holds 中字 in both families) and 0 rows with an empty `VideoCode`.
- [x] Alert when a run finds movies but extracts zero torrents, instead of reporting success: the spider now exits non-zero when it parses at least 10 detail pages and none has a magnet row.
- [x] Configure `SENTINEL_CANARY_ANCHORS` so the site-contract sentinel detects markup changes.
  - Closed 2026-11-21 as covered by #334: the daily run itself now fails when it parses at least 10 detail pages and none has a magnet row.
  - Anchors alone would not have helped. The canary's schedule in `SiteContractSentinel.yml` is disabled (last run 2026-08-08), and its index-page check would not have fired, because index parsing kept working through the redesign.
- [ ] Fix `CAPTCHA_MODEL`: the provider replies `Model qwen-vl-ocr does not exist`.
  - Low priority: the local ddddocr solver (#325) answers the captcha. The model is only called when ddddocr is missing or gives no 5-letter answer, and that fallback still fails until `VAR_CAPTCHA_MODEL` names a model the provider serves.
- [ ] Investigate why 12 of 13 proxies get a Cloudflare 403 on the login POST (only Milan-ARM1 passes).
  - Confirmed with the new login flow by `ProxyLoginProbe` run 44914004883 (2026-11-21): only Milan-ARM1 logs in.
  - 11 proxies: the login page GET returns 200, but the `/auth/signin` POST returns 403 with `cf-mitigated: challenge`, a real Cloudflare managed challenge on the POST from those IPs.
  - USWest-OR-Node1 never reached the POST: ddddocr gave no agreed answer and the AI fallback failed (see the `CAPTCHA_MODEL` item).
  - Today every re-login already goes through Milan-ARM1, the proxy holding the session, so ingestion works; it is a single point of failure for login.
  - #341 retries a challenged POST once with `cf_clearance` + User-Agent from the proxy's bypass service (`/cookies?url=`). `ProxyLoginProbe` run 44921421071 on 3 proxies:
  - USWest-OR-Node2 now logs in with the clearance retry; USEast-VA-Node1 got clearance but the retry POST was still challenged; France's bypass service returned HTTP 500 on `/cookies`.
  - Login is no longer limited to Milan-ARM1. Open: run the probe on all proxies to see which pass with the retry, and check the `/cookies` endpoint on hosts that return 500.
