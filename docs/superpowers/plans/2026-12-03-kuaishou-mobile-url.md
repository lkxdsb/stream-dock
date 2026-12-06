# Kuaishou Mobile URL Implementation Plan

> **For agentic workers:** Use subagent-driven-development. Prepare privately; do not release into the frozen holdout.

**Goal:** Accept actual supported Kuaishou mobile share/redirect forms and retest the original failed inputs.

**Architecture:** Share one strict authority/route check between recognition and normalization; retain current HTTP request profile, query and media extractor. Use the bounded official mobile subtree rather than opaque per-sample host prefixes.

**Tech Stack:** Python urllib.parse, existing requests/auth context, pytest, native CLI verifier.

**Spec:** `docs/superpowers/specs/2026-12-03-kuaishou-mobile-url-design.md`.

## Constraints and review focus

- Only `fetchers/adapters/kuaishou.py` and new `tests/test_kuaishou_mobile_urls.py` are implementation scope. No shared tests, Cookie/registry policy or payload/bitrate changes.
- Copy the current dirty frozen sources privately; assert module ownership. Production 152 Python files remain unchanged until root releases.
- Preserve shortshare text behavior, exact public query/target and existing supported direct forms; reject suffix spoofing/userinfo/ports/non-HTTP(S). Final redirect input is a whole URL, not share text.
- Use offline RED/GREEN URL-contract tests under a full external-I/O guard. Mocked redirect URLs establish URL handling only, never metadata/download success; do not invent missing captured paths or tokens.
- No implicit-live full suite, media requests, dependencies, commit, push or production patch application by implementer.

## Task 1: Private preparation

- [x] Copy current Python sources into a separate `/tmp/streamdock-kuaishou-private-20261203`.
- [x] Add focused failing positive/negative URL contracts for official host subtree, two observed routes, preserved query, existing forms, suffix spoof, credentials, ports and malformed whole redirect URLs.
- [x] Record RED under the unchanged adapter and guard, with private module-path assertions.
- [x] Implement the minimal shared authority/route handling and bounded existing normalization flow.
- [x] Record GREEN plus relevant existing isolated Kuaishou naming/normalization checks. Do not loosen tests to accept unrelated media.
- [x] Deliver incremental patch/report and leave production frozen for independent review.

## Task 2: Root-owned release and actual cases

- [x] Independently review trust boundaries, unchanged Cookie scope, URL/identity preservation and test evidence.
- [x] Seal the original holdout; apply the reviewed patch with a new product source snapshot.
- [x] Rerun the same original ten inputs and serial batches in a separate post-fix evidence root.
- [x] Verify successful files/complete decode/frames; distinguish remaining availability, payload and identity limitations from the resolved normalization failures.

## Execution results

Initial independent review found two input-prose/wrapper regressions; original records retained. Review-fix-1 passed re-review, then actual-workspace guarded checks passed117/117. Released after all earlier source boundaries. Same original10 inputs/order retested:18 attempts,11 structural downloads/decodes,7 failures,9 not_started; single5/10 and batches2/2,3/4,1/2 attempted. One input with3 successful executions conflicts with its old source description and is not claimed to confirm the original expected work; remaining media, availability and budget limitations remain documented. Full verification: `/workspace/streamdock-kuaishou-mobile-retest-20261203/`.
