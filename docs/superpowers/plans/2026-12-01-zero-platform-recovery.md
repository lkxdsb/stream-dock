# Zero-success platform recovery implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans. Work task-by-task and preserve existing workspace edits.

**Goal:** Diagnose the zero-success platforms with real links, fix confirmed runtime/error-reporting defects, and validate actual downloads without accepting unrelated media.

**Architecture:** Keep platform adapters and the native CLI. Share one bounded yt-dlp execution policy between metadata and download. Preserve typed network failures and the original request failure when a browser fallback also fails.

**Tech Stack:** Python, requests, yt-dlp, Playwright, FFmpeg/FFprobe.

**Spec:** Current user instruction and the existing core CLI design; concrete evidence is archived under `/workspace/streamdock-platform-audit-20261201` and `/workspace/streamdock-zero-followup-20261201`.

## Constraints and decisions

- Use the same publicly sourced samples. No account imports, identity/egress rotation, CAPTCHA bypass, TLS verification disabling, or fabricated successful metadata.
- Prefer the existing supported system trust store only after an explicit yt-dlp certificate verification failure; allow at most one such recovery within the original call deadline.
- A successful metadata result must bind the returned video ID to the requested work and contain a usable video format. A process exit of zero is insufficient evidence of a downloaded file.
- Distinguish HTTP 403/503, proxy CONNECT rejection, TLS, size budget, and parser failures. Retain bounded, redacted causes and real Retry-After values.
- Preserve old audit receipts and all pre-existing edits. New controls/matrices record their source/configuration separately. Do not commit or push implicitly.
- The existing request strategy remains unless a same-work live comparison demonstrates a defect. In particular, current Kuaishou original and rewritten URLs both reach the same working mobile page.

## Review focus

Certificate recovery followed by HTTP 503 must report the new HTTP failure, not historical TLS; HTTP 429 must not trigger blind retries; empty or wrong-work metadata must not become a ytdlp stream; zero exit with no file must fail; browser failure must not hide an earlier HTTP/CONNECT denial.

## Task 1: Reproduce and retain real response evidence

- [x] Compare one source-backed work per zero-success platform with the literal adapter profile and inherited proxy/TLS configuration.
- [x] Compare Kuaishou original and rewritten routes; both return 200 in this session.
- [x] Complete a native Kuaishou download and independent full decode before editing product source.
- [x] Finish its 10-sample and 2/5/10 serial batches, archiving bounded already-consumed metadata responses.

## Task 2: Bounded yt-dlp trust recovery and truthful metadata

**Files:** `fetchers/ytdlp_runtime.py` (new), `fetchers/downloader.py`, `fetchers/adapters/tiktok.py`, focused tests.

- [x] Add focused failing regressions for certificate recovery, terminal HTTP/CONNECT/429, a single total timeout budget, matched-ID/video metadata, and missing output.
- [x] Implement the shared execution helper using copied subprocess proxy/PATH environment and existing system roots only on explicit TLS verification failure.
- [x] Use it for TikTok metadata and yt-dlp downloads. Reject malformed/empty/mismatched or audio-only metadata; retain explicit terminal failures.
- [x] Run focused checks, then repeat original TikTok links with no external config or manual switch, and verify real output files and frames.

## Task 3: Preserve actionable errors

**Files:** `error_catalog.py`, `streamdock/common.py`, `fetchers/adapters/twitter_x.py`, `fetchers/adapters/youtube.py`, focused tests. Download budget guard remains owned by Task 2.

- [x] Add focused failing checks using actual exception types for origin 5xx, CONNECT rejection, typed download budget, bounded cause redaction, and fallback error preservation.
- [x] Preserve the initial request exception if browser recovery also fails; successful existing recovery remains available.
- [x] Expose stable stage/message/code plus bounded causes and Retry-After in CLI JSON, without returning signed URLs or credentials.
- [x] Confirm blocked real X/YouTube/video-channel inputs report the actual layer; do not label denial as successful recovery.

## Task 4: Complete platform-specific diagnosis and final verification

- [x] Examine real XHS Rednote and Weibo visitor redirects and target IDs before changing parsing/identity rules. Add a minimal fix only for a reproduced defect.
- [x] Run relevant regressions and the project check appropriate to the final changes; report known live-network failures separately from unit results.
- [x] Independently inspect changed code, validate successful real files, and publish a new local report with separate old/new results and blocked/unstarted counts.

## Dec 2 continuation

- XHS compatibility and gate changes passed independent review. Fresh 10-link matrix and two supplementary source-backed video shares completed: 16 attempts, zero downloads, 15 unstarted positions. These 12 links resolved to 11 different note targets plus one profile. The current official login/unavailable pages contain no target video data; parsing compatibility is not counted as download recovery.
- X public SDK fallback passed independent specification/quality review and guarded actual-workspace checks (87 passed, 101 deselected). It validates the actual top-level source ID and one primary native video, builds direct HTTP streams, and retains access gates. The completed original 10-link/2-5-10 matrix is 19 attempts / 15 downloaded+decoded / 4 failed / 8 unstarted; 9 different native-video inputs succeeded, and all failures are the same unbound retweet. Independent media/frame/cache review passed. All 152 captured Python files remained unchanged through final verification.
- Kuaishou, Weibo and TikTok follow-up evidence has been independently recounted and rehashed: 19/14, 14/6 and 16/11 attempted/downloaded respectively. Failure, cancellation, fail-fast and source identity limitations remain separate. This is not a blanket claim that all platforms are repaired.
- Latest spec14 controls: Channels and YouTube each still fail at proxy CONNECT, one actual control each; their remaining phases were not started. New report: `/workspace/streamdock-platform-audit-20261201/FOLLOWUP_RESULTS_2026-12-02.md`. Across the follow-up cohorts it records 86 actual attempts / 46 downloaded+decoded / 40 unsuccessful / 107 unstarted, with 30 different successful inputs. Previous controls and healthy-platform baseline are not double-counted.
