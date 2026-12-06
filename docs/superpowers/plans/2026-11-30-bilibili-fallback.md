# Bilibili automatic fallback implementation plan

> **2026-12-01 follow-up:** Corporate-server feedback exposed compatibility gaps in this original implementation. The updated stage-specific UA and page/public-API policies below supersede the original assumption that the successful metadata UA should be reused for CDN traffic. Earlier Cloud success is not company-server acceptance.

> **For agentic workers:** Use test-driven-development; independent file owners may work concurrently. Preserve the existing CLI work in this checkout.

**Goal:** Recover eligible Bilibili metadata and CDN failures automatically without publishing incomplete media.
**Architecture:** Task-local request headers accompany resolved media. Metadata compatibility retry and direct-download recovery have separate limits and error semantics.
**Tech Stack:** Python 3.11, requests, FastAPI, pytest, FFmpeg.
**Spec:** docs/superpowers/specs/2026-11-30-bilibili-fallback-design.md

## Global constraints

Work in the existing isolated cloud checkout on branch work. Do not create worktrees or discard previous uncommitted CLI changes. Do not push or commit unrelated work. Preserve authentication, permission checks, selected page/quality, worker timeouts and byte limits. No secrets or signed URLs in public diagnostics.

## Review focus

Range gaps/overlaps and early EOF; source changes with old partial bytes; rate limits and permission failures; successful UA propagation across processes; fallback eligibility and bounded requests.

### Task 1: Metadata and media contracts

Files: fetchers/adapters/bilibili.py, fetchers/models.py, tests/test_bilibili_request_fallback.py.
Produces: MediaStream.alternate_urls (default empty list), MediaFetchResult.request_user_agent (default None). Bilibili strategy auto/browser/curl, default auto, selected per adapter. At most one compatibility metadata retry after two eligible HTTP denials. Keep existing view fallback and playurl failures meaningful.
- [x] Write failing tests for UA recovery, no-extra-request success, excluded errors, same Cookie/page, instance isolation and backup preservation.
- [x] Observe RED, implement, run metadata and prior Bilibili tests GREEN.

### Task 2: Verified direct HTTP recovery

Files: fetchers/downloader.py, optional focused helper, tests/test_downloader_fallback.py.
Consumes: download_media(url, destination, *, user_agent, referer, progress_callback).
Produces: backward-compatible optional alternate_urls=(), range_fallback=False and expected_size=None keywords. Cross-check exact provider sizes when supplied; close-delimited recovery needs a known size or verified ranges. With opt-in, three source candidates maximum, finite 4 MiB ranges, 1024 range requests maximum per candidate. A source switch starts at zero. Generic 206 responses must not falsely complete a partial object. Preserve ordinary manual resume behavior.
- [x] Real HTTP failing tests for 567/full-GET to ranges, backup recovery, wrong ranges, truncated bodies, changing totals, byte caps, no retry on 401/429, and existing resume.
- [x] Observe RED, implement, run downloader tests GREEN.

### Task 3: Shared integration and diagnostics

Files: fetchers/pipeline.py, app.py, error_catalog.py, relevant integration tests, README.md.
Consume successful request_user_agent in serialization/sampling, exports, diagnostic downloads and saved cover requests. Pass backup URLs and range fallback only for Bilibili. Preserve default signatures for other platforms and existing test fixtures. Include 567 classification and safe per-stage causes. Record traceId with sanitized causes in application logging.
- [x] Write/observe failing integration tests for effective UA, backup forwarding, safe errors and persisted trace correlation.
- [x] Implement and run targeted tests GREEN.

### Task 4: Acceptance and review

- [x] Run pytest, required dependency checks, and git diff --check; report any existing failures by name.
- [x] Run actual BV1Ci1Az5EsP CLI probe/download, ffprobe and full audio/video decode where access permits.
- [x] Independent review of the change; resolve meaningful findings with regression tests.
- [x] Update this plan with evidence and any remaining limitations.

## Implementation and acceptance evidence

- Metadata RED exposed 21 absent behaviors, then four redirect/login-button cases. Final targeted metadata run passed 45 tests. Download RED covered ordinary denial to finite ranges, backup bytes, integrity failures and excluded errors.
- Root integration RED exposed stale request headers, disabled recovery, incomplete diagnostic 206 acceptance and missing trace correlation. Final targeted metadata/download/integration run passed 80 tests after review corrections.
- Independent review reported two Important findings before the review worker stopped on a service usage limit: CDN challenge/login responses triggered further attempts; close-delimited 200 responses could publish a valid but truncated progressive MP4. Both findings received failing regression tests and fixes. The reviewer did not complete a whole-change verdict.
- Final regression fixes: explicit CAPTCHA/login/entitlement stops all source attempts; 401/429 retain precedence and Retry-After. Missing response length requires exact provider size or finite-range verification. Provider file size travels from the selected stream through the pipeline and is checked before publication.
- Actual CLI download of BV1Ci1Az5EsP passed: 85,900,094 bytes, 852x480 H.264 plus AAC, 1,234.475 seconds. Full audio/video decoding completed at 1,234.4332 seconds, exit zero, zero error bytes. Explicit curl-profile probe also passed.
- Actual server-mode run_media_fetch completed the Web subprocess path with valid server settings and no platform login credentials. Its output SHA-256 matched the fully decoded CLI file exactly. No service was exposed for these checks.
- Initial whole suite: 693 passed, two existing Channels tests failed because their missing mocks sent external requests rejected by the proxy. A final whole-suite run after the review corrections is recorded separately below.
- Existing unrelated CLI/conversion edits remain intact. Verification completed before publication; the user subsequently requested Git publication. Corporate-server recovery and logged-in HD delivery remain unverified in that environment.

Final whole-suite result: **703 passed, 2 failed, 2 dependency deprecation warnings** (147.97 seconds). Existing failures:

- `tests/test_platform_adapters.py::ChannelsAdapterTests::test_channels_adapter_surfaces_clear_error_when_browser_fallback_captures_no_media`
- `tests/test_platform_adapters.py::ChannelsAdapterTests::test_channels_adapter_surfaces_preview_only_error_when_short_uri_api_returns_cover_only`

Both issue real Channels requests because mocks are missing, and fail with proxy CONNECT 403. They were already failing before this feature. Final source compilation, dependency consistency (`pip check`) and whitespace checks passed. Final server verification: `/tmp/bili-fallback-final-server-verification.json`. Full-suite evidence: `/tmp/bili-fallback-final-pytest.log`.

## Review correction record

The completed independent review is `/tmp/bili-fallback-code-review-final.md`. The following received regression coverage and fixes:

- Explicit CAPTCHA, login, entitlement and rate-limit denials stop CDN failover, including JSON API codes and HTTP 200 challenge headers. HTTP 401/429 retain priority. Tests: `test_explicit_download_denial_stops_all_candidates`, `test_success_status_with_explicit_challenge_header_stops`.
- A full response with ambiguous close framing is not published as complete. Use verified ranges or an exact known provider size. Tests: `test_ambiguous_full_eof_requires_verified_ranges`, `test_expected_provider_size_rejects_short_objects`, `test_export_checks_declared_stream_size_before_publication`.
- Sampling, media/sidecar exports and diagnostic requests retain the Referer of the resolved Bilibili page alongside its successful User-Agent. Test: `test_redirected_page_referer_follows_resolved_media`.
- Full-download diagnostics cross-check provider file size, including independently decodable short responses. Test: `test_diagnostic_checks_provider_size`.
- Malformed JSON error codes cannot crash fallback. Test: `test_malformed_json_error_code_can_use_backup`.

All these tests were observed failing before their corresponding changes. Final focused run passed **100 tests** (two dependency deprecation warnings). Six older Bilibili fake-response classes were completed with the standard headers/status fields so the new challenge checks exercise realistic HTTP responses. The Bilibili regression selection passed **47 tests**. Browser parser regression passed, including visible diagnostics, retries and cancellation. Source compilation, `pip check`, and `git diff --check` passed.

The final server-mode Web subprocess run after these production corrections succeeded. Output: 85,900,094 bytes, 852x480 H.264/AAC, 1,234.475 seconds; SHA-256 `5f44490861c343f9dddb42247d6b6f4ad814d11385f926b88f2d3b223a3fedfd`, identical to the fully decoded CLI output. Evidence: `/tmp/bili-fallback-final-server-verification.json`.

## Final verification after all review fixes

Final source: **713 passed, 2 existing Channels failures, 2 dependency deprecation warnings** in 147.61 seconds. The two failure names above are unchanged. Evidence: `/tmp/bili-fallback-final-verified-pytest.log`. All Bilibili/request/downloader/integration cases passed. Real browser parser regression passed: batch retry, stream selection, diagnostic cancellation, share text, stale response rejection and visible timeout.

All six review findings were fixed with failing regressions before the correction: explicit CDN challenges, ambiguous full-response completeness, JSON login/verification denials, success-status challenge headers, redirected Referer propagation, and diagnostic provider-size mismatch. Added defensive coverage for malformed JSON error-code types. Legacy Bilibili response fixtures now include real response status/header fields; no production code was weakened to accommodate incomplete mocks. No review finding remains open. The first reviewer stopped before a complete report due to a service usage limit; a second independent reviewer completed review and its four reported findings were corrected.

Final server-mode Web subprocess verification passed after the corrections: 85,900,094-byte MP4, 852×480 H.264/AAC, 1,234.475 seconds, SHA-256 `5f44490861c343f9dddb42247d6b6f4ad814d11385f926b88f2d3b223a3fedfd`. It is byte-identical to the previously fully decoded CLI output. Corporate-server networking and logged-in HD delivery still require validation there. Verification was completed in the working tree before publication; subsequent commit and push state is recorded in Git history.


## 2026-12-01 corporate-server follow-up

- Metadata and media UA are separate. Curl metadata must not force curl CDN traffic; playback/subtitle API retain metadata profile, while sampling/export uses browser UA plus the resolved work Referer.
- Page verification can consult the independent public view API by default. API-side verification/auth/entitlement/rate denials remain terminal; compatibility profile switching stays bounded, and 429 is not blindly retried.
- Visible HTML auth/permission/rate denials are preserved and take priority over verification template text. Tests cover defaults directly; no autouse disable switch hides new behavior.
- HTTP200 with Content-Range is accepted only as an exact whole object beginning at0, with all existing size/encoding/access checks. HTTP206 interval validation remains strict.
- Root focused verification:133 passed, two existing dependency warnings. Real default/no-cookie and forced-curl-metadata downloads of BV1Ci1Az5EsP each produced85900094bytes (81.9MiB), 1234.475s852x480H264+AAC, identical SHA256. Full FFmpeg decode exit0,36996frames, non-silent AAC. HTTP traces confirm curl metadata/browser CDN separation. Evidence:/workspace/streamdock-live-20261201-bili/REPORT.md.
- This Cloud run did not observe the company node's HTTP200 Content-Range response; local real-HTTP regression covers that representation. Company-server acceptance remains pending an actual deployment and file verification there. The original server page headers could not be obtained.
