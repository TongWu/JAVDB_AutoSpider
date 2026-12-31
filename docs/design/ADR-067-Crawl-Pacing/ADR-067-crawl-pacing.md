# ADR-067: Crawl Pacing by Fixed Rate per Proxy

**Status:** Accepted
**Date:** 2026-12-25
**Author:** Ted
**Related Implementation Plans:** [IMP-ADR067-01](IMP-ADR067-01-pacing-correctness.md), [IMP-ADR067-02](IMP-ADR067-02-fixed-pace.md)
**D1 Write Class:** n/a

## Table of Contents

- [Context](#context)
  - [Where the Time per Page Goes](#where-the-time-per-page-goes)
  - [What Rate Is Known to Be Safe](#what-rate-is-known-to-be-safe)
  - [Is Volume a Sound Reason to Slow Down?](#is-volume-a-sound-reason-to-slow-down)
  - [Defects Found on the Way](#defects-found-on-the-way)
- [Decision](#decision)
  - [Approaches Considered](#approaches-considered)
  - [Design Decisions](#design-decisions) (D1 to D7)
- [Validation Plan](#validation-plan)
- [Consequences](#consequences)
- [Implementation Roadmap](#implementation-roadmap)
- [Open Questions](#open-questions)
- [References](#references)
- [Status Log](#status-log)

## Context

The spider should crawl as fast as it can for a long time without getting proxies banned. A ban is shared with production runners through the proxy coordinator and lasts 3 days by default, 8 days for a ban page.

On 2026-12-24 a local bulk crawl (43,847 detail pages, 14 proxies) ran at 14.8 pages/min: one page per proxy every 56.6 s, although the configured sleep averages 14.2 s. This ADR explains that gap, reviews the evidence for a safe rate, and proposes a simpler control scheme.

Labels used below:

- **[M]** measured, in logs or on the network
- **[R]** reproduced offline, with the real code or a model checked against logs
- **[I]** inferred

### Where the Time per Page Goes

The first attempt of every page fails before any network I/O, and the failure is counted as a Cloudflare event.

1. The crawl ran on `curl_cffi` 0.14.0. The code asks for `chrome146`, which needs 0.17 or later. Each attempt raises `ImpersonateError` in 1 ms, logged at DEBUG only. **[R]**
2. `_fetch_direct` then pauses for a second full adaptive sleep and retries with plain `requests`, which succeeds. **[R]**
3. It also reports a `failure`. The coordinator pushes `failure` into `cfEvents`, so four or more in 300 s put the penalty factor at 2.0×. **[R]**

| Factor | Value |
| --- | --- |
| Mean sleep at volume 86 | 14.2 s |
| Sleeps per page | × 2 |
| Penalty factor | × 2.0 |
| Product | 56.8 s |
| Observed interval | 56.6 s **[M]** |

A 7-minute network sample confirms it: one request per page and per cycle, and about four coordinator calls per page instead of two. **[M]** Fetch latency is about 1 s and result handling is negligible. The throttle windows almost never bind.

A virtual-clock model (the real `MovieSleepManager` plus a port of the Worker's lease logic) reproduces the logs:

| Run | Model | Observed |
| --- | --- | --- |
| Bulk crawl, volume 86, failing first attempt | 14.7/min | 14.4–14.8/min |
| Bulk crawl, volume 43,847, failing first attempt | 3.9/min | 3.7/min |
| List crawls, volumes 58 / 47 / 31 / 17 | 15.4 / 15.7 / 15.8 / 16.7 | 14.7 / 15.6 / 15.6 / 14.4 |
| Production daily, volume 299, healthy | 20.6 s per proxy | 20.8 s per proxy |

The fit is weakest for volume 17, a run of only 8.5 minutes.

### What Rate Is Known to Be Safe

Source: 121 GitHub Actions logs, 2026-10-01 to 2026-12-24. **[M]**

| Workload | Pages | Pace per proxy | Proxy-hours | Rate bans |
| --- | --- | --- | --- | --- |
| Daily and ad hoc runs (100) | 19,647 | mostly 16–28 s | 143 | 0 |
| Quality backfill after the BFR-054 fix (11 runs) | ~36,600 | ~17 s at best, ~25 s on average | 220 | 0 |

- **Fastest sustained pace:** about 17 s per proxy (45–47 pages/min over 13 proxies), for 34 proxy-hours in blocks of 21 to 69 minutes.
- **Largest exposure:** about 2,400 requests per proxy in 24 h (2026-11-24 23:02 to 2026-11-25 23:04 SGT).
- **Statistical limit:** 0 bans in 363 proxy-hours means at most 0.008 bans per proxy-hour at 95 % confidence, or one ban per 121 proxy-hours or longer. It does not mean zero risk.
- **The bans that did occur:** all 80 bans in these logs came from login walls misread as failures ([BFR-054](../BFR-054-Login-Wall-Soft-Bans-Proxies/BFR-054-login-wall-soft-bans-proxies.md)), not from rate.

What the evidence cannot tell us:

- **The ban threshold is unknown.** Nothing faster than about 17 s has been sustained in these logs.
- **Early warnings may have been missed.** A first attempt that fails with a 429 or 503 without `Retry-After` is logged at DEBUG, and production logs contain no DEBUG lines. Timing leaves room for at most a few percent of pages. **[I]**
- **One older incident sits above this envelope.** On 2026-02-27 three proxies were banned within 4 minutes, when the default was a fixed 5 s sleep with one proxy taking all traffic, roughly 6–8 s per page. **[I]** The volume tiers were added two hours later. No commit records a measurement behind them.
- **Some bans have no known origin.** Several proxies were already banned when the runs of 2026-11-02 to 11-04 started.

The Cloudflare 403s on the login POST (5 daily runs) are specific to that endpoint and covered by [ADR-063](../ADR-063-Auto-Login-Proxy-Selection/ADR-063-auto-login-proxy-selection.md). They are not a rate signal.

### Is Volume a Sound Reason to Slow Down?

No. The multiplier depends on how many pages are *submitted*, which the site cannot see.

- The same proxies fetched 10,000 pages in one job at 1.0×, because the backfill submits batches of 50 and never applies the multiplier: 0 bans. **[M]** Submitted as one queue, the same work would run at 6–7×.
- With today's anchors the healthy pace ranges from 14 s per proxy (volume 17) to 81 s (volume 43,847). **[R]** The *small* jobs are the ones that run fastest, faster than anything sustained in production.
- After a ban the queue is rebalanced and the factor recomputed, so the survivors change pace because of queue arithmetic, not because of any site response.

The valid concern behind it is **cumulative exposure**: requests per proxy over a trailing period. That can be budgeted directly (D5).

### Defects Found on the Way

| # | Defect | Effect |
| --- | --- | --- |
| P1 | An unsupported `curl_cffi` target falls back silently | Different TLS fingerprint, doubled sleeps, false `failure` reports |
| P2 | The Worker counts `failure` as a Cloudflare event, against its own code comment | A client-side fault slows a proxy 2×, for every runner that shares it |
| P3 | All workers of an engine share one `PenaltyTracker` | One proxy's penalty hits all workers, and the next healthy lease clears it for the proxy that earned it |
| P4 | `throttle_global` and `pause_all` never reach the engine's workers **[R]** | The documented operator brakes do nothing to a parallel crawl |
| P5 | The windows 30 s/3, 300 s/30, 1800 s/200 allow a page every 10 s | There is no real ceiling at the tested rate |
| P6 | No INFO line shows interval, penalty, lease wait or failed first attempts | The 4× slowdown was invisible |

For P4: signals land on the module-global manager while each engine worker owns its own; `_effective_range()` ignores the global factor; and the engine calls `plan_sleep()`, which skips the pause check.

## Decision

Use one fixed target pace per proxy for every job, enforced by a hard ceiling in the coordinator. Feedback may only slow the crawl down. A faster pace comes from an approved experiment, never from the controller itself.

### Approaches Considered

| | A. Retuned static anchors | B. Fixed pace per proxy (chosen) | C. Full feedback (AIMD) |
| --- | --- | --- | --- |
| Idea | Keep the table, cap it at 1.40×/1.72× | Drop the table, one base range, back-off only | Speed up while healthy, back off on signals |
| Volume 17 | 14.1 s, 60/min | 20.9 s, 40/min | Drifts |
| Volume 299 (busy daily run) | 20.9 s, 40/min | 20.9 s, 40/min | Drifts |
| Volume 43,847 | 20.9 s, 40/min | 20.9 s, 40/min | Drifts |
| Change | One table | Less code than today | New controller and state |
| Main risk | Small jobs still exceed the tested pace | Leaves some speed unused | Climbs until it causes a ban |

**Why not C.** AIMD needs a cheap signal that appears *before* the damage. None is known here: 363 proxy-hours show no confirmed precursor, and the first certain signal is the ban itself, at 3 to 8 days per proxy. Such a controller would search for the ban threshold with production proxies.

**Why B over A.** Both fix the large jobs. A still ties pace to queue size and leaves small jobs at an untested 14 s.

### Design Decisions

D1. **One pace for all jobs.** Remove `VOLUME_ANCHORS` and set the base sleep range to 8.4–34.4 s, which gives 20.9 s per proxy (p10 12 s, p90 32 s) and about 40 pages/min over 14 proxies. This equals today's daily run at volume 299. `MOVIE_SLEEP_MIN` / `MOVIE_SLEEP_MAX` stay as the experiment knob. The random shape is unchanged.

D2. **Hard ceiling in the coordinator.** Tighten the windows to 300 s/22 and 1800 s/110, keep 30 s/3, and use the same local defaults. In the model they never bind at the D1 pace, and they hold a misconfigured job at about 16 s per proxy, even one with no sleep at all (10 s today). They are `wrangler.toml` variables, so the Worker needs a deploy but no code change. Raise them only after a passed stage.

D3. **Feedback only slows down.** Keep the penalty tiers (1.30 / 1.65 / 2.00 over 300 s), but per proxy: each worker gets its own tracker. The sequential path, which fetches the index pages, reads and writes the record of the proxy it is on, so a detail worker starts with the penalty its proxy already earned.

| Signal | Reaction |
| --- | --- |
| Cloudflare challenge, or non-challenge 403, on a content page | Penalty tier for that proxy |
| 429 or 503 | Penalty tier, honour `Retry-After`, log at WARNING |
| Two or more proxies with such a signal within 10 minutes | Bulk jobs pause for 30 minutes |
| Any ban, or a site-wide challenge | Bulk jobs stop; a person decides on the restart |

Latency drift against a proxy's own baseline is recorded, but it triggers nothing until data shows it predicts something.

D4. **Only responses from the site count.** Client-side exceptions, login walls and URL-specific 404s must not feed the penalty or health score. The Worker stops pushing `failure` into `cfEvents`.

D5. **Budget exposure, not volume.** A bulk job stops at 2,400 requests per proxy in 24 h, the largest exposure tested. The job counts its own requests; daily runs add only about 15 per proxy. No new Worker state.

D6. **Protect production.** Bulk jobs stop at 19:40 SGT and resume only after SubscriptionMonitor (22:00) has finished. The operator brakes from P4 are repaired first, since they are the only way to stop a crawl on another machine.

D7. **Fail loudly, show the pace.** The spider refuses to start when the impersonation target is unsupported. Every 10 minutes it logs per proxy: mean interval, penalty, lease wait, and first-attempt failures by status.

## Validation Plan

Nothing here runs without the user's approval, stage by stage.

**What faster is worth.** It matters only for bulk jobs:

- The daily run averages 200 pages: 5.0 minutes at 20.9 s, 3.1 minutes at 13 s.
- For the crawl in progress (43,261 pages left), fixing the environment and pacing at 20.9 s cuts 49 h to 18 h, with no untested pace. Going on to 15 s saves another 5 h.
- With the D5 budget in place, a faster pace adds nothing over several days, because the budget binds after 14 h. **Exposure is therefore tested before pace.**

**Method**

- Run two processes with disjoint proxy lists: 4 canary proxies at the test setting and 10 control proxies at the current one, at the same time. This separates pace from time of day and site changes.
- Pick canaries from at least two regions and never the logged-in proxy. If all four are banned, the daily run still takes only about 7 minutes.
- Cover one night and one daytime block per stage. All pace data from this crawl so far is late evening.
- Bans can lag. A stage passes only after the canaries also complete the next 20:00 daily run cleanly.

| Stage | Setting | Sample | Passes when | Rejected when |
| --- | --- | --- | --- | --- |
| 0. Baseline | Fixed environment, 20.9 s, 14 proxies | 2 h (28 proxy-hours, ~4,800 pages) | Interval 19.5–22.5 s, no false `failure`, penalty 1.0, 0 signals | Interval outside the range, or any stop condition |
| 1. Exposure | 20.9 s, budget 2,400 → 3,600 per proxy in 24 h | 4 canaries for 7 h past 2,400, then all for one day | 0 bans, 0 signals, daily run clean | Any stop condition on a canary |
| 2. Pace 17 s | Base 6.7–27.6 s | 4 canaries for 6 h, then all for 6 h (108 proxy-hours) | 0 bans, 0 signals, daily run clean | Any stop condition on a canary |
| 3. Pace 15 s | Base 5.9–24.1 s, windows raised to 300 s/27 and 1800 s/138 | As stage 2 | As stage 2 | As stage 2 |

13 s is not planned. It would save under 2 h more on this crawl.

**Stop conditions**

- **Stop all bulk work, no automatic restart:** the first ban, a site-wide challenge, a ban page, any 429 or 503, or a non-challenge 403 on a content page.
- **Return to the previous setting:** Cloudflare challenges on two proxies, or twice on one, within 30 minutes; or canary p95 latency above twice the control for 10 minutes.
- **Reading a ban:** if control proxies are banned too, the test setting is not the likely cause. If only canaries are, the stage is rejected and retested only with new approval after the ban expires.

**What the samples can show.** With 0 bans in N proxy-hours, the 95 % upper limit is 3/N.

- 108 proxy-hours rule out more than one ban per 36 proxy-hours. That catches a rate *threshold*, which would show within hours, not a rare random ban.
- To show that a pace pays for itself on continuous bulk work, the ban interval must exceed (ban length) ÷ (speed gain):

| Pace | Gain over 20.9 s | Break-even, 3-day ban | Break-even, 8-day ban | Zero-ban sample needed |
| --- | --- | --- | --- | --- |
| 17 s | 23 % | 314 proxy-hours | 837 proxy-hours | 942–2,511 proxy-hours |
| 15 s | 39 % | 183 proxy-hours | 488 proxy-hours | 549–1,464 proxy-hours |

That is 39 to 179 hours of the whole pool. A passed stage therefore means "use it and keep counting", not "proven safe". The first rate ban sends the pool back one stage.

## Consequences

### Positive

- Large jobs run at the pace production already sustains: 18 h instead of 49 h for the current crawl.
- One number describes the pace, and every job shares it.
- A client fault, a login wall or a wrong queue size can no longer change it.
- The ceiling holds for every runner, including local ones.

### Negative

- Small jobs slow down from 14–17 s to 20.9 s per proxy. For a typical daily run this costs under two minutes.
- Days that queue many pages run faster than today (28.5 s → 20.9 s at 1.90×).
- The Worker change must be deployed separately, and older clients meet the new ceiling immediately.
- The exposure budget rests on one 24 h observation.

## Implementation Roadmap

| Phase | IMP | Ships | Deferred |
| --- | --- | --- | --- |
| 1. Correctness | [IMP-ADR067-01](IMP-ADR067-01-pacing-correctness.md) | D4, D7, per-proxy trackers (D3), working brakes (D6) | Any pace change |
| 2. Pace | [IMP-ADR067-02](IMP-ADR067-02-fixed-pace.md) | D1, D2, D5, bulk schedule (D6), handbook updates in `en` and `zh` | Faster stages |
| 3. Experiments | not written | Stages 1 to 3, one approval each | 13 s and beyond |

Stage 0 needs both phases and an environment with `curl_cffi>=0.17`.

**Warning:** do not fix the environment of an older checkout alone. With its volume of 86, the crawl would restart at about 54 pages/min (15.6 s per proxy), faster than production has sustained.

## Open Questions

1. Is bulk crawling a recurring need? If not, stop after stage 0 or 1.
2. Is the 2,400-request budget acceptable? It spreads the current crawl over two days.
3. What banned the proxies seen on 2026-11-02 to 11-04? Coordinator history might tell; this study did not query it.

## References

- [ADR-063: Automatic login-proxy selection](../ADR-063-Auto-Login-Proxy-Selection/ADR-063-auto-login-proxy-selection.md)
- [BFR-025: Site-wide challenge bans the pool](../BFR-025-Site-Wide-Challenge-Bans-Pool-Via-Coordinator/BFR-025-site-wide-challenge-bans-pool-via-coordinator.md)
- [BFR-054: Login wall soft-bans proxies](../BFR-054-Login-Wall-Soft-Bans-Proxies/BFR-054-login-wall-soft-bans-proxies.md)
- Code: `javdb/spider/runtime/sleep.py`, `javdb/spider/fetch/fetch_engine.py`, `javdb/infra/request.py`; Worker: `src/proxy_coordinator.ts` in the ProxyCoordinator repository
- Commits: `b529f90b7` (first volume tiers), `8da12a777` (1800 s window), `dca047580` (today's anchors)

## Status Log

- 2026-12-25: Proposed
- 2026-12-25: Accepted; renumbered from 066 to 067 (an open PR already uses 066)
- 2026-12-25: Phases 1 and 2 implemented on a local branch; not merged, Worker not deployed
- 2026-12-26: Phases 1 and 2 merged and live. Worker: TongWu/JAVDB_AutoSpider_Proxycoordinator#9, deployed on merge. Client: TongWu/JAVDB_AutoSpider_CICD#375
- 2026-12-26: First daily run on the new pace (run 51944684055) was clean: 19.7 s between parsed pages over 14 proxies (297 gaps), penalty 1.00, 0 failed pages, 0 bans. The `Pace:` lines showed 30–45 s because their timer also counts the idle time between phases; do not judge the pace by them until that is fixed
- 2026-12-26: A bulk crawl that ended at 05:47 SGT took 10 proxies to about 3,400 requests each in 24 h (estimate) with 0 bans, and the daily run after it was clean. One such day does not prove 3,600, or doing it every day. It was not a formal stage 1 run, so the budget in D5 stays at 2,400
