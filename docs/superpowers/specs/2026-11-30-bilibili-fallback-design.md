# Bilibili automatic collection fallback

The requested behavior is automatic recovery after collection fails. Web and CLI share the existing pipeline. Normal successful requests do not gain extra attempts.

## Approach

Keep the existing webpage-to-view-API metadata path. If both paths receive HTTP 403/412, retry that metadata path once using a fixed curl-style User-Agent. Keep credentials and requested page unchanged. Successful request headers travel with the resolved media into sampling, downloads, covers and subtitles. Explicit login/content-permission failures, CAPTCHA/challenges, 429, unsafe links and invalid inputs stop without compatibility retries. Playback permission failures do not restart metadata acquisition. Existing worker time budgets continue to bound all attempts.

Download the selected video/audio without changing quality or track. Retain at most two API-provided backup URLs per stream. After ordinary requests fail with eligible access/network errors, try the same candidates using finite 4 MiB byte ranges. Validate all Content-Range offsets, total size, actual segment lengths and consistent validators when present. Switch sources only after removing partial bytes. Never publish a partial file or infer completion from a 416 response alone. Stop on credential/rate-limit errors, cancellation, disk errors and configured byte limits.

UA-only configuration would still require manual intervention. API-first requests would alter the normal successful path. Automatic fallback fits the user's stated preference. The optional administrator strategy override is auto/browser/curl, default auto; no manual UI choice is required.

## Scope and verification

No generated Cookie, account switching, proxy/IP rewriting or silent quality reduction. Preserve scoped authentication and server output restrictions. Report safe stage/status causes, never Cookie values or signed URLs. Use real local HTTP fixtures for download recovery/corruption checks, response-boundary fixtures for Bilibili metadata, shared-header integration tests, the project suite, and an actual public-link CLI download followed by full decoding when networking permits. Corporate-server recovery remains unverified until tested on that server.
