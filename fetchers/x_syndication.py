"""Anonymous X metadata through the installed SDK's normal syndication API.

This module is also a child entry point. Only the child imports yt-dlp; no
extract_info/download or quoted-media flattening is used by the parent.
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from fetchers.errors import MediaProbeError
from fetchers.ytdlp_runtime import _safe_diagnostic, run_ytdlp


def fetch_syndication_metadata(status_id: str) -> dict[str, Any]:
    if not isinstance(status_id, str) or not status_id.isascii() or not status_id.isdigit():
        raise MediaProbeError('resource_unverified', 'metadata', 'X 目标作品 ID 无效')
    completed = run_ytdlp(
        [sys.executable, '-m', 'fetchers.x_syndication', status_id],
        phase='metadata', timeout=45, capture_stdout=True,
    )
    try:
        payload = json.loads(completed.stdout or '')
    except (TypeError, json.JSONDecodeError):
        raise MediaProbeError('parser_failed', 'metadata', 'X SDK 未返回有效元数据 JSON') from None
    if not isinstance(payload, dict) or not payload:
        raise MediaProbeError('parser_failed', 'metadata', 'X SDK 未返回有效作品对象')
    return payload


def _request_public_metadata(status_id: str, compat_options: set[str]) -> Any:
    from yt_dlp import YoutubeDL

    class Logger:
        def debug(self, message):
            pass

        def warning(self, message):
            pass

        def error(self, message):
            print(_safe_diagnostic(message), file=sys.stderr)

    options = {
        'skip_download': True, 'quiet': True, 'no_warnings': True, 'logger': Logger(),
        'extractor_args': {'twitter': {'api': ['syndication']}},
        'cookiefile': None, 'cookiesfrombrowser': None,
        'username': None, 'password': None, 'usenetrc': False, 'geo_bypass': False,
        'extractor_retries': 0, 'retries': 0, 'socket_timeout': 15,
        'nocheckcertificate': False, 'compat_opts': compat_options,
    }
    with YoutubeDL(options) as sdk:
        # This normal SDK method supplies its own anonymous request parameters.
        # Keep top-level ID and primary details; _real_extract merges quote media
        # and rewrites IDs, so its id/display_id cannot establish ownership.
        status = sdk.get_info_extractor('Twitter')._call_syndication_api(status_id)
    if not isinstance(status, dict):
        return status
    return {key: status[key] for key in ('id_str', 'text', 'full_text', 'user', 'mediaDetails') if key in status}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Fetch anonymous X syndication metadata only')
    parser.add_argument('status_id')
    parser.add_argument('--compat-options', choices=['no-certifi'], default='')
    args = parser.parse_args(argv)
    if not args.status_id.isascii() or not args.status_id.isdigit():
        parser.error('status_id must contain ASCII digits')
    try:
        payload = _request_public_metadata(args.status_id, {args.compat_options} if args.compat_options else set())
        print(json.dumps(payload, ensure_ascii=False))
    except ImportError:
        print('ERROR: No module named yt_dlp or an optional SDK component', file=sys.stderr)
        return 1
    except Exception as exc:
        print('ERROR: ' + _safe_diagnostic(str(exc)), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
