# Media Filename Byte Limit Implementation Plan

> **For agentic workers:** Use subagent-driven-development for isolated preparation and independent review. Current holdout production sources remain frozen until root releases them.

**Goal:** Fix the real long-Unicode media filename failure and verify the original link.

**Architecture:** Correct the shared filename sanitizer's existing 120/48 budgets to count UTF-8 bytes while preserving valid characters, current cleanup and short names. Keep platform acquisition unchanged.

**Tech Stack:** Python, pathlib, pytest, existing native media CLI and FFmpeg verifier.

**Spec:** `docs/superpowers/specs/2026-12-03-media-filename-byte-limit-design.md`.

## Constraints and review focus

- Production is frozen for the 72-input holdout; implementation first lives in a private source copy, not a clean HEAD checkout that loses prior changes.
- Only `fetchers/pipeline.py` and a new focused test file are product/test scope. Do not alter existing platform/CLI code, trust, proxy, accounts, temp directory policy or error taxonomy.
- Real filesystem creation must cover Chinese, four-byte Unicode, short ASCII, asset labels, partial UUID suffixes and ordinary filename collisions.
- The captured actual failing stem is retained privately and checked by its recorded SHA. Public portable tests must not copy the marketing phone text.
- Run bounded relevant offline checks with actual private-module path assertions and a full-session external-I/O guard. User prioritizes actual media cases; no broad implicit-live suite, extra network calls or mocked-download success claim.
- No automatic commit, push or production release. Root owns live retest and final reporting.

## Task 1: Prepare the minimal fix

**Files:** modify `fetchers/pipeline.py`; create `tests/test_media_filename_limits.py` in the isolated source copy.

- [x] Copy the current frozen Python sources into a private `/tmp` directory; assert imported helper/test paths belong to it.
- [x] Add filesystem regressions that create real final/partial/asset paths, rather than only assert string slicing. Preserve valid Unicode boundaries, existing cleanup and short names. Save a private reproduction using the actual captured failing stem.
- [x] Run RED against the unchanged copied sanitizer and record the expected `ENAMETOOLONG`/byte-budget failure. External DNS/socket/process/browser execution must stay blocked.
- [x] Implement byte truncation only in the shared sanitizer, retaining signature and default values.
- [x] Run GREEN for the new checks and relevant existing pure naming checks under the same guard. Report exact scope, real module paths and all failures honestly.
- [x] Produce a minimal incremental patch and report; leave production unchanged for independent review.

## Task 2: Release and real validation, owned by root

- [x] Independently review byte/suffix boundaries, unchanged short names and actual-captured-stem evidence.
- [x] Finish and seal the frozen holdout first; apply the reviewed patch and check actual workspace modules.
- [x] Run the original failed public input with the native CLI into a separate output directory, recording a new source snapshot and outcome.
- [x] Verify actual output file, full decode and frames; retain any new platform/network failure separately from the resolved filename defect.
- [x] Publish separate pre-fix holdout and post-fix case results.

## Execution results

Prepared and independently reviewed, then released after the 152-source holdout seal. Actual-workspace guarded checks passed 21/21. The original Douyin input produced resource_unverified in two distinct real retests and is not claimed restored. A separate same-content TikTok control downloaded and fully decoded; its unchanged 125-byte title produced a 123-byte full filename, versus126 before. Both the captured-stem filesystem regression and this real operational output were independently verified. Evidence: `/workspace/streamdock-filename-cross-platform-retry-20261203/VERIFICATION.md`.
