# CLI core usability follow-up

The user selected improving media acquisition and file-conversion operation before migrating PDF parsing, webpage archives or standalone subtitles. Preserve the established `sd PATH` target menu, synchronous completion, local execution and JSON interface.

## Approach

Reuse the current shared core and improve CLI discovery, argument routing and result presentation. Replacing the CLI with a Web-service client would introduce server/auth/path requirements and conflict with the existing direct-execution preference. A full interactive application would add persistent navigation before the missing core behavior is repaired.

## This batch

- Restore complete human-readable media/conversion results: author, selected stream, scope warning, appropriate verification label, conversion engine, relevant loss/vendor messages and batch counts. Progress and diagnostics remain on stderr; JSON stdout stays a single schemaVersion=1 envelope. Do not imply that a configured Cookie proves login, or that structural validation proves full media decoding.
- Expose actual export choices, including automatic media output and image ZIP. Unsupported Cookie-file platforms get a specific explanation rather than a generic file-format error.
- Correct executable dependency checks for DOCX-to-RTF, EPUB-to-PDF and optional RAR helpers. Availability must agree with actual engine requirements and supported fallback paths.
- Fill conversion option parity with the shared media adapter: video bitrate, supported hardware selection, and audio sample rate for MP4/WebM. Unsupported source/target option combinations fail before work begins; do not silently ignore options or promise hardware availability.
- Add `sd LINK`/share-text shortcut using the existing media download path. Preserve explicit commands and file shortcuts. The user confirmed direct default-quality download with optional format/quality flags; no interactive media menu is added.

No new service queue, account persistence, PDF/web-archive module, browser preview or background task manager in this batch. Terminal-specific behavior must not block redirected, JSON or noninteractive commands. Keep existing timeouts, cleanup, no-clobber publication and authentication scoping.

## Verification

Use argument/real-output tests and local HTTP media fixtures, not live account credentials. Exercise aliases, spaces/share text, explicit command compatibility, JSON purity, partial batch results, dependency failure/fallback and real audio/video sample-rate conversion. Run the project suite, existing terminal-process tests, package installation smoke checks, and independent review. Preserve/report the two known Channels proxy-dependent failures by name if still present.
