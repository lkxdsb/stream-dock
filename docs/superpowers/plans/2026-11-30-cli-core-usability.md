# CLI core usability implementation plan

> **For agentic workers:** Follow test-driven-development. Independent file owners may work in parallel in the existing cloud checkout. No worktrees or new dependencies.

**Goal:** Close actual CLI usability and option/dependency gaps in core media acquisition and file conversion.
**Architecture:** Keep local core execution and stable JSON envelopes. Separate text presentation from argparse routing; the converter core remains the source of capability truth.
**Tech Stack:** Python 3.11, argparse, pytest, requests, FFmpeg, existing converters.
**Spec:** docs/superpowers/specs/2026-11-30-cli-core-usability-design.md

## Global constraints

No Web-service initialization or account/queue persistence. Preserve `sd PATH` format selection, synchronous execution, worker cleanup, output publication and schemaVersion=1. Use no secret values in tests/output. Preserve existing Bilibili automatic fallback.

## Review focus

Do not confuse URLs with local paths or option values. JSON and noninteractive commands must not prompt. Availability must reflect alternative archive engines. Report actual selected output and structural validation accurately. Media options must apply to supported routes only.

### Task 1: Conversion parity and truthful availability

Files: converters/contracts.py, optional converters/registry.py label correction, streamdock/capabilities.py, streamdock/conversion.py, new focused tests.
Interfaces: parser supplies optional `video_bitrate` (0..100000 kbit/s), `hardware_acceleration` (`software` or `videotoolbox`). Pass to core `videoBitrateKbps`/`hardwareAcceleration`; retain existing option names. Include route engine in successful result data. Capability contracts retain compatible dependencies and may mark optional helpers separately.
- [x] Write and observe failures for missing LibreOffice/ReportLab, RAR fallback, MP4/WebM sample rate, new option propagation/rejection and engine reporting.
- [x] Implement minimal shared corrections; verify targeted and existing conversion tests.

### Task 2: Result presentation and media discovery

Files: streamdock/cli.py, optional streamdock/presentation.py, streamdock/media.py, focused tests.
Interfaces: `_render(payload, json_output)` remains compatible. JSON envelopes keep existing fields. Human media/convert output shows available details and totals. `formats --media` lists auto/ZIP plus shared video/audio formats; unsupported Cookie import gets platform-specific error and supported platform list.
- [x] Write/observe result, stream/scope/validation, vendor/loss notice, summary and JSON-purity failures.
- [x] Implement renderer/discovery changes and verify existing CLI tests.

### Task 3: Input-first media shortcut and integration

Files: streamdock/cli.py, focused parser/process tests, README.md.
Interfaces: URL/share-text shorthand routes to canonical media processing; existing explicit subcommands and local-path routing remain compatible. The user confirmed direct default-quality download with optional format/quality flags.
- [x] Test link/share-text routing, local path precedence, global options, batch/default output, invalid links, canonical commands and noninteractive behavior.
- [x] Implement shortcut and added converter flags; update help/docs.
- [x] Run focused real terminal/local media checks, full pytest and package smoke check; independent review and required fixes.
- [x] Record verification evidence and outstanding limitations here.

## Verification and review evidence

- Shortcut/parser RED: six initial failures, plus regressions for explicit local paths containing `https://` and unresolved `~user` paths. Root integrated initial GREEN: 50 passed. Real local HTTP media tests additionally verify video + audio download/merge through `main()` with default settings and explicit quality/format flags.
- Conversion RED/GREEN covers real DOCX, EPUB, stored RAR extraction, video sample rate, and ignored-option rejection. Initial regression: 147 passed. MP4 rejects explicit CRF with positive bitrate or VideoToolbox; MP4 zero bitrate + CRF and WebM bitrate + CRF remain usable.
- Presentation/Cookie initial regression: 85 passed. Includes real Xiaohongshu adapter metadata with numeric-string and invalid bitrates; rendering leaves JSON untouched. Format lookup displays vendor tools.
- Initial full suite: **782 passed, 2 failed**, 2 dependency deprecation warnings (157.87 s). The failures match the pre-existing live Channels tests listed below; the cloud proxy rejected CONNECT with HTTP 403. Log: `/tmp/cli-core-full-pytest.log`.
- Actual PTY smoke: installed `sd` receives a Chinese/spaced CSV path, displays a numbered target menu, accepts `2`, writes verified JSON and exits 0. Output: `/tmp/cli-core-terminal/out/中文 数据_converted.json` (temporary evidence, not a repository artifact).
- Independent review found the RAR alternative-backend gate and imprecise engine descriptions. Follow-up uses a CLI-only route description in `streamdock/engines.py`, retaining existing shared engine concurrency keys. Six actual conversion/scheduling regressions observed RED; together with presentation checks **28 passed** after correction. Route descriptions may include alternative engines and do not claim an execution trace.
- RAR alternative-backend follow-up: five actual CLI subprocess cases prove formats/doctor/candidates/extraction with `rarfile` and all native RAR helpers unavailable, plus failure when neither entry point exists. Shared contracts describe the alternative through `rar-extractor`; notes retain compressed/encrypted/split limitations. Ordinary RAR with `rarfile` absent continues using real libarchive extraction.
- Second full suite after RAR/engine correction: **794 passed, 2 failed**, 2 dependency warnings (168.85 s), same two known Channels proxy failures. Log: `/tmp/cli-core-final-pytest.log`. Later changes were confined to CLI preflight/presentation/help and their tests, verified with the targeted runs below rather than another complete suite.
- Final CLI regression: **222 passed** (92.88 s), including wheel build/install outside the checkout, local HTTP downloads, input menus, publication, timeouts and process cleanup. Log: `/tmp/cli-core-final-cli.log`.
- Final post-review affected checks: **93 passed** (16.79 s), including the last two added cases. Known-unavailable VideoToolbox now fails before executable dry-run promises; explicit audio settings require an actual input audio track. Track-presence inspection uses FFprobe without rejecting valid extraction from unequal audio/video durations, and zero sample rate remains neutral. Log: `/tmp/cli-core-final-audio-verification.log`.
- Human output now follows verified audio presence: no selected-audio claim for silent output; embedded audio is identified as originating in the selected video. Default engine bookkeeping and removed extraction paths are omitted from human diagnostics while JSON logs remain intact. Actual HTTP silent/embedded samples and real ZIP extraction exercise these results.
- Independent read-only review is **READY**, with all raised findings resolved; reviewer independently passed 38 focused checks. Review evidence: `/tmp/cli-core-review.md`. `git diff --check` is clean.

Known proxy-dependent failures:

- `tests/test_platform_adapters.py::ChannelsAdapterTests::test_channels_adapter_surfaces_clear_error_when_browser_fallback_captures_no_media`
- `tests/test_platform_adapters.py::ChannelsAdapterTests::test_channels_adapter_surfaces_preview_only_error_when_short_uri_api_returns_cover_only`

Limitations: successful Apple VideoToolbox execution is unavailable on this Linux host; platform/encoder preflight and clear unavailable-engine rejection are verified. Live platform/account behavior depends on upstream access and is not re-certified by these local fixture tests. No live account credentials or new dependencies are used. Changes remain uncommitted and unpushed in the working tree.
