from __future__ import annotations

import os
import json
import re
import sys
import time
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Iterator
from urllib.parse import urlparse

import requests
from fetchers.auth_context import scoped_request
from fetchers.errors import MediaProbeError

from runtime_checks import augmented_path, network_subprocess_environment, resolve_tool_path

HLS_DOWNLOAD_TIMEOUT_SECONDS = int(os.getenv('STREAMDOCK_HLS_DOWNLOAD_TIMEOUT_SECONDS', str(20 * 60)))
YTDLP_DOWNLOAD_TIMEOUT_SECONDS = int(os.getenv('STREAMDOCK_YTDLP_DOWNLOAD_TIMEOUT_SECONDS', str(20 * 60)))
MAX_REMOTE_DOWNLOAD_BYTES = int(os.getenv('STREAMDOCK_MAX_REMOTE_DOWNLOAD_BYTES', str(2 * 1024 * 1024 * 1024)))
DownloadProgress = Callable[[float | None], None]

_RANGE_CHUNK_BYTES = 4 * 1024 * 1024
_MAX_RANGE_REQUESTS = 1024
_CONTENT_RANGE = re.compile(r'bytes ([0-9]+)-([0-9]+)/([0-9]+)', re.IGNORECASE)
_ACCESS_FAILURES = {403, 412, 567}
_RETRYABLE_HTTP_STATUSES = _ACCESS_FAILURES | {500, 502, 503, 504}


@dataclass(frozen=True)
class _Representation:
    size: int
    etag: str | None
    last_modified: str | None


class _TransferFailure(RuntimeError):
    def __init__(
        self,
        reason: str,
        *,
        code: str = 'resource_invalid',
        retry_after: int | None = None,
        try_another_source: bool = False,
    ):
        super().__init__(reason)
        self.code = code
        self.retry_after = retry_after
        self.try_another_source = try_another_source


def is_hls_url(url: str) -> bool:
    lowered = urlparse(url).path.lower()
    return lowered.endswith(".m3u8")


def is_ytdlp_url(url: str) -> bool:
    return str(url or "").startswith("ytdlp:") or str(url or "").startswith("ytdlp+chrome:")


def resolve_ytdlp_command() -> list[str]:
    ytdlp_binary = resolve_tool_path("yt-dlp")
    if Path(ytdlp_binary).exists():
        return [ytdlp_binary]
    candidates = [
        os.getenv("STREAMDOCK_YTDLP_PYTHON"),
        sys.executable,
        "/opt/anaconda3/envs/jj/bin/python",
        "/opt/anaconda3/bin/python",
    ]
    for candidate in candidates:
        if not candidate:
            continue
        try:
            completed = subprocess.run(
                [candidate, "-c", "import yt_dlp"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
        except Exception:
            continue
        if completed.returncode == 0:
            return [candidate, "-m", "yt_dlp"]
    return [sys.executable, "-m", "yt_dlp"]


def download_with_ytdlp(
    url: str,
    destination: Path,
    *,
    progress_callback: DownloadProgress | None = None,
) -> Path:
    if progress_callback:
        progress_callback(None)
    use_chrome_cookies = url.startswith("ytdlp+chrome:")
    source_url = url.split(":", 1)[1]
    command = [
        *resolve_ytdlp_command(),
        "--no-playlist",
        "--extractor-retries",
        "3",
        "--retries",
        "3",
        "--sleep-requests",
        "1",
    ]
    if use_chrome_cookies:
        command.extend([
            "--cookies-from-browser",
            "chrome",
            "--js-runtimes",
            "deno",
            "--remote-components",
            "ejs:github",
        ])
    command.extend([
        "-f",
        "best[ext=mp4]/best",
        "--merge-output-format",
        "mp4",
        "-o",
        str(destination),
        source_url,
    ])
    last_error = ""
    for attempt in range(3):
        try:
            child_env = network_subprocess_environment()
            child_env["PATH"] = augmented_path(child_env.get("PATH"))
            subprocess.run(
                command,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                timeout=YTDLP_DOWNLOAD_TIMEOUT_SECONDS,
                env=child_env,
            )
            break
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f'yt-dlp 下载超时，已停止任务（{YTDLP_DOWNLOAD_TIMEOUT_SECONDS} 秒）') from exc
        except subprocess.CalledProcessError as exc:
            last_error = (exc.stderr or "").strip()
            if attempt < 2:
                time.sleep(2)
                continue
            tail = "\n".join(last_error.splitlines()[-8:])
            raise RuntimeError(f"yt-dlp 下载失败：{tail or exc}") from exc
    if progress_callback:
        progress_callback(100)
    return destination


def download_hls_media(
    url: str,
    destination: Path,
    *,
    user_agent: str,
    referer: str,
    progress_callback: DownloadProgress | None = None,
) -> Path:
    if progress_callback:
        progress_callback(None)
    headers = f"User-Agent: {user_agent}\r\nReferer: {referer}\r\n"
    command = [
        resolve_tool_path("ffmpeg"),
        "-y",
        "-headers",
        headers,
        "-i",
        url,
        "-c",
        "copy",
        str(destination),
    ]
    last_error = ""
    for attempt in range(2):
        try:
            completed = subprocess.run(
                command,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                timeout=HLS_DOWNLOAD_TIMEOUT_SECONDS,
                env=network_subprocess_environment(),
            )
            break
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f'HLS 下载超时，已停止任务（{HLS_DOWNLOAD_TIMEOUT_SECONDS} 秒）') from exc
        except subprocess.CalledProcessError as exc:
            last_error = (exc.stderr or "").strip()
            if attempt == 0:
                continue
            tail = "\n".join(last_error.splitlines()[-8:])
            raise RuntimeError(f"HLS 下载失败：{tail or exc}") from exc
    if progress_callback:
        progress_callback(100)
    return destination


def _check_size(size: int) -> None:
    if size > MAX_REMOTE_DOWNLOAD_BYTES:
        raise RuntimeError(f'远程文件超过下载上限 {MAX_REMOTE_DOWNLOAD_BYTES} 字节')


def _transport_failure(exc: requests.RequestException) -> _TransferFailure:
    if isinstance(exc, requests.exceptions.SSLError):
        return _TransferFailure('TLS connection failed', code='download_failed')
    if isinstance(exc, (requests.Timeout, requests.ConnectionError, requests.exceptions.ChunkedEncodingError)):
        return _TransferFailure('connection interrupted', code='network_unavailable', try_another_source=True)
    return _TransferFailure('HTTP request failed', code='download_failed')


def _open_http(url: str, headers: dict[str, str], *, recovery: bool) -> requests.Response:
    try:
        return scoped_request('get', url, headers=headers, timeout=60, stream=True)
    except requests.RequestException as exc:
        if not recovery:
            raise
        raise _transport_failure(exc) from None
    except ValueError:
        if not recovery:
            raise
        raise _TransferFailure('invalid HTTP request', code='download_failed') from None


def _response_chunks(response: requests.Response, *, recovery: bool) -> Iterator[bytes]:
    try:
        yield from response.iter_content(chunk_size=1024 * 1024)
    except requests.RequestException as exc:
        if not recovery:
            raise
        raise _transport_failure(exc) from None


def _retry_after(response: requests.Response) -> int | None:
    delay = response.headers.get('Retry-After', '').strip()
    if not delay.isascii() or not delay.isdecimal():
        return None
    try:
        return min(int(delay), 86400)
    except ValueError:
        return None


def _check_http_status(response: requests.Response, *, recovery: bool) -> None:
    status = response.status_code
    if status in (200, 206):
        return
    if not recovery:
        response.raise_for_status()
    codes = {
        401: 'authentication_required',
        404: 'content_unavailable',
        416: 'resource_invalid',
        429: 'rate_limited',
    }
    code = 'upstream_access_rejected' if status in _ACCESS_FAILURES else codes.get(status, 'download_failed')
    raise _TransferFailure(
        f'HTTP {status}',
        code=code,
        retry_after=_retry_after(response) if status == 429 else None,
        try_another_source=status in _RETRYABLE_HTTP_STATUSES,
    )


def _response_length(response: requests.Response) -> int | None:
    declared = response.headers.get('Content-Length')
    if declared is None:
        return None
    declared = declared.strip()
    if declared.isascii() and declared.isdecimal():
        try:
            return int(declared)
        except ValueError:
            pass
    raise _TransferFailure('invalid Content-Length')


def _check_explicit_access_failure(response: requests.Response) -> None:
    if response.status_code in (401, 429):
        return
    if response.headers.get('CF-Mitigated', '').lower() == 'challenge':
        raise _TransferFailure('interactive verification required', code='verification_required')
    media_type = response.headers.get('Content-Type', '').partition(';')[0].strip().lower()
    if not (media_type.startswith('text/') or media_type in ('application/xhtml+xml', 'application/json')
            or response.status_code in _ACCESS_FAILURES):
        return
    try:
        prefix = next(response.iter_content(chunk_size=8192), b'')
    except requests.RequestException as exc:
        raise _transport_failure(exc) from None
    text = prefix.decode('utf-8', errors='replace').casefold()
    try:
        payload = json.loads(text)
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        raw_code = payload.get('code')
        code = {
            -101: 'authentication_required', -401: 'authentication_required',
            -102: 'content_entitlement_required', -104: 'content_entitlement_required',
            -352: 'verification_required', -412: 'verification_required',
            -429: 'rate_limited', 429: 'rate_limited',
        }.get(raw_code) if isinstance(raw_code, int) else None
        if code:
            raise _TransferFailure('explicit platform access requirement', code=code,
                                   retry_after=_retry_after(response) if code == 'rate_limited' else None)
    markers = {
        'verification_required': ('captcha', 'verification required', 'challenge required', '验证码', '人机验证', '安全验证'),
        'authentication_required': ('login required', 'please log in', 'please login', 'not logged in', '需要登录', '请先登录', '请登录', '未登录'),
        'content_entitlement_required': ('membership required', 'permission denied', 'members only', '无权访问', '权限不足', '会员专享'),
    }
    for code, phrases in markers.items():
        if any(phrase in text for phrase in phrases):
            raise _TransferFailure('explicit platform access requirement', code=code)
    if response.status_code in (200, 206):
        raise _TransferFailure('non-media response', try_another_source=True)


def _range_representation(
    response: requests.Response,
    start: int,
    requested_end: int | None,
) -> tuple[int, _Representation]:
    content_range = _CONTENT_RANGE.fullmatch(response.headers.get('Content-Range', '').strip())
    if content_range is None:
        raise _TransferFailure('invalid Content-Range')
    try:
        actual_start, end, size = map(int, content_range.groups())
    except ValueError:
        raise _TransferFailure('invalid Content-Range') from None
    expected_end = size - 1 if requested_end is None else min(requested_end, size - 1)
    if actual_start != start or end != expected_end or end < start:
        raise _TransferFailure('unexpected Content-Range interval')
    return end - start + 1, _Representation(size, response.headers.get('ETag'), response.headers.get('Last-Modified'))


def _copy_http_response(
    response: requests.Response,
    partial: Path,
    progress_callback: DownloadProgress | None,
    *,
    start: int,
    end: int | None,
    previous: _Representation | None,
    recovery: bool,
    expected_size: int | None,
) -> tuple[int, _Representation | None]:
    if recovery:
        _check_explicit_access_failure(response)
    _check_http_status(response, recovery=recovery)
    if response.headers.get('Content-Encoding', 'identity').strip().lower() != 'identity':
        raise _TransferFailure('unexpected Content-Encoding')
    media_type = response.headers.get('Content-Type', '').partition(';')[0].strip().lower()
    if recovery and media_type in ('text/html', 'application/xhtml+xml'):
        raise _TransferFailure('HTML instead of media', try_another_source=True)

    declared = _response_length(response)
    representation = None
    if response.status_code == 206:
        if media_type == 'multipart/byteranges':
            raise _TransferFailure('unexpected multipart range response')
        remaining, representation = _range_representation(response, start, end)
        if previous is not None and representation != previous:
            raise _TransferFailure('range representation changed')
        if declared is not None and declared != remaining:
            raise _TransferFailure('Content-Length does not match Content-Range')
        total = representation.size
    else:
        if (start and end is not None) or 'Content-Range' in response.headers:
            raise _TransferFailure('unexpected full response to range request')
        start = 0
        remaining = total = declared if declared is not None else expected_size
    if expected_size is not None and total is not None and total != expected_size:
        raise _TransferFailure('response size disagrees with provider size', try_another_source=True)
    if recovery and total is None:
        raise _TransferFailure('full response has no verifiable size', try_another_source=True)
    if total is not None:
        _check_size(total)

    written = start
    with partial.open('ab' if start else 'wb') as output:
        for chunk in _response_chunks(response, recovery=recovery):
            new_size = written + len(chunk)
            _check_size(new_size)
            if remaining is not None and new_size - start > remaining:
                raise _TransferFailure('response body longer than expected')
            output.write(chunk)
            if progress_callback and total and new_size < total and new_size * 20 // total > written * 20 // total:
                progress_callback(new_size * 100 // total)
            written = new_size
    if remaining is not None and written - start != remaining:
        raise _TransferFailure('response body shorter than expected', try_another_source=True)
    if recovery and written == start:
        raise _TransferFailure('empty media response', try_another_source=True)
    return written, representation


def _download_http(
    url: str,
    headers: dict[str, str],
    partial: Path,
    progress_callback: DownloadProgress | None,
    *,
    start: int = 0,
    use_ranges: bool = False,
    recovery: bool = False,
    expected_size: int | None = None,
) -> None:
    representation = None
    for _ in range(_MAX_RANGE_REQUESTS if use_ranges else 1):
        end = None
        request_headers = {**headers, 'Accept-Encoding': 'identity'}
        if use_ranges:
            end = start + _RANGE_CHUNK_BYTES - 1
            if representation is not None:
                end = min(end, representation.size - 1)
            request_headers['Range'] = f'bytes={start}-{end}'
        elif start:
            request_headers['Range'] = f'bytes={start}-'
        with _open_http(url, request_headers, recovery=recovery) as response:
            start, representation = _copy_http_response(
                response, partial, progress_callback,
                start=start, end=end, previous=representation, recovery=recovery,
                expected_size=expected_size,
            )
        if not use_ranges or representation is None or start == representation.size:
            return
    raise _TransferFailure('range request limit reached')


def _download_with_fallback(
    urls: list[str],
    headers: dict[str, str],
    partial: Path,
    progress_callback: DownloadProgress | None,
    *,
    range_fallback: bool,
    expected_size: int | None,
) -> None:
    stages = ('full', 'range') if range_fallback else ('full',)
    causes = []
    for stage in stages:
        for index, candidate in enumerate(urls, start=1):
            partial.unlink(missing_ok=True)
            try:
                _download_http(
                    candidate, headers, partial, progress_callback, use_ranges=stage == 'range', recovery=True,
                    expected_size=expected_size,
                )
                return
            except _TransferFailure as failure:
                partial.unlink(missing_ok=True)
                causes.append(f'{stage} source {index}: {failure}')
                retry_source = failure.try_another_source or (stage == 'range' and failure.code == 'resource_invalid')
                exhausted = stage == stages[-1] and index == len(urls)
                if retry_source and not exhausted:
                    continue
                messages = {
                    'authentication_required': '平台明确要求登录',
                    'verification_required': '平台要求交互验证',
                    'content_entitlement_required': '当前账号未获内容访问权限',
                    'content_unavailable': '平台未找到该媒体资源',
                    'network_unavailable': '网络连接失败',
                    'rate_limited': '平台请求受限',
                    'resource_invalid': '媒体响应不完整或无效',
                    'upstream_access_rejected': '平台拒绝访问',
                }
                message = messages.get(failure.code, '媒体下载失败')
                raise MediaProbeError(
                    failure.code, 'download', f'{message}（{causes[-1]}）',
                    retryable=retry_source or failure.code == 'rate_limited',
                    causes=causes, retry_after=failure.retry_after,
                ) from None


def download_media(
    url: str,
    destination: Path,
    *,
    user_agent: str,
    referer: str = "https://www.douyin.com/",
    progress_callback: DownloadProgress | None = None,
    alternate_urls: Iterable[str] = (),
    range_fallback: bool = False,
    expected_size: int | None = None,
) -> Path:
    headers = {
        "User-Agent": user_agent,
        "Referer": referer,
    }
    if is_ytdlp_url(url):
        return download_with_ytdlp(
            url,
            destination,
            progress_callback=progress_callback,
        )
    if is_hls_url(url):
        return download_hls_media(
            url,
            destination,
            user_agent=user_agent,
            referer=referer,
            progress_callback=progress_callback,
        )
    partial = destination.with_name(f'{destination.name}.download')
    candidates = [url]
    for candidate in alternate_urls:
        if candidate and candidate not in candidates:
            candidates.append(candidate)
            if len(candidates) == 3:
                break
    if range_fallback or len(candidates) > 1:
        _download_with_fallback(candidates, headers, partial, progress_callback,
                                range_fallback=range_fallback, expected_size=expected_size)
    else:
        start = partial.stat().st_size if partial.is_file() else 0
        _download_http(url, headers, partial, progress_callback, start=start, expected_size=expected_size)
    if progress_callback:
        progress_callback(100)
    partial.replace(destination)
    return destination
