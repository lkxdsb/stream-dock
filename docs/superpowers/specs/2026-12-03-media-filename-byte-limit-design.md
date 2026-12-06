# Media filename UTF-8 byte limit

The new real holdout exposed `ENAMETOOLONG` for a 120-character stem that occupies 322 UTF-8 bytes. The final component is 326 bytes, exceeding the filesystem's 255-byte component limit. Saved failure evidence and the read-only trace are in `/workspace/streamdock-random-holdout-20261202/filename-defect-analysis.md`.

Fix the shared `fetchers.pipeline.sanitize_filename(name: str, max_length: int = 120) -> str` boundary. Keep existing character cleanup, defaults and short/ASCII names; interpret its existing length budget as UTF-8 bytes and truncate only at a valid character boundary. The existing `safe_asset_label(..., max_length=48)` caller must receive the same correction. Preserve full display metadata and platform request behavior.

This is the builder's implementation choice for a reproduced routine defect. Reducing a fixed character count still depends on character width; budgeting every complete filename/token/publish path would expand the change beyond this defect. The shared 120/48-byte approach fixes the observed case and leaves room for normal UUID task tokens, media extensions, attachments, partial names and ordinary collision suffixes.

Do not claim universal safety for arbitrary caller-supplied Unicode environment tokens, externally named existing files or unbounded collision counters. Those are distinct boundaries. No new CLI options, dependencies, request strategies, filenames based on cached responses or platform-specific exception are needed.

Prepare and review the patch in an isolated source copy while the main holdout stays frozen. The original failed receipt remains unchanged. Apply only after the holdout source boundary is sealed, then retest that same public link through native CLI, actual output validation, full decode and frames in a separate evidence root.
