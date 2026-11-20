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
| Backfill | this BFR's PR | `apps.cli.ops.backfill_hrefs` + spider `--href-file` + `DailyIngestion` `backfill_*` inputs |

## Side Effects

- Spider-time dedup no longer deletes across families. Cleanup that used to happen as a side effect of the wrong "Sensor upgrade" rule now happens only through the weekly folder dedup.
- The magnet pick is now the best quality rather than the newest. Re-download thresholds compare against history sizes recorded under the old pick.

## Follow-Up

- [ ] Restore the 121 purged folders from the Google Drive trash (owner, in progress). Then re-sync `RcloneInventory` / `DedupRecords` in D1.
- [ ] Run the backfill batches (`DailyIngestion` with `backfill_after_id=0`, 300 per batch) until the summary reports nothing left.
- [ ] Alert when a run finds movies but extracts zero torrents, instead of reporting success.
- [ ] Configure `SENTINEL_CANARY_ANCHORS` so the site-contract sentinel detects markup changes.
- [ ] Fix `CAPTCHA_MODEL`: the provider replies `Model qwen-vl-ocr does not exist`.
- [ ] Investigate why 12 of 13 proxies get a Cloudflare 403 on the login POST (only Milan-ARM1 passes).
