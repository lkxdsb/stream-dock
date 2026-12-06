# Kuaishou mobile URL compatibility

The new frozen holdout made 13 actual attempts with zero downloads: ten failures rejected official shortlink redirect hosts, two rejected directly shared mobile URLs, and one reached metadata and returned business code223. Transport records show the shortlink and mobile hosts returning200; raw final redirect paths and media responses were not archived. Evidence is in the continuation root's `KUAISHOU_COMPAT_DIAGNOSIS.md`.

Fix URL recognition/normalization, not the media parser. Keep existing host forms, add exact `www.gifshow.com`, and recognize the bounded official mobile subtree `*.m.chenzhongtech.com`. The existing registry and Cookie domain policy already recognize the parent service family; neither policy needs widening. This subtree is the builder's choice: pinning opaque observed `kph...` prefixes would make future legitimate shortlinks fail again, while accepting arbitrary hosts would be too broad.

Allow the observed mobile `/fw/photo/<id>` and `/fw/long-video/<id>` routes. Preserve their path, ID, query and existing public request profile; do not rewrite long-video into photo or select another work. Reject lookalike suffixes, embedded credentials, explicit ports, malformed authority and non-HTTP(S) URLs. Validate the entire final redirect URL, rather than finding a different URL embedded inside it. Avoid unresolved-shortlink recursion/repeated fetches.

Do not change Cookie scope, authorization, TLS/proxy, bitrate/payload extraction, browser fallbacks or media truthfulness. Existing request-library automatic redirects are not newly guaranteed to enforce a per-hop allowlist; final URL validation must not be described as such. Normalization success alone does not prove video availability or exact work identity.

Prepare privately while the holdout stays frozen, review independently, then release after its source boundary is sealed. Keep pre-fix zero results intact and rerun the same ten original inputs separately. Record metadata/availability/identity failures honestly after normalization becomes available.
