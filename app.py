from __future__ import annotations

# Handle process management before imports initialize task stores and queues.
if __name__ == '__main__':
    from service_runtime import run_cli

    _entrypoint_exit_code = run_cli()
    if _entrypoint_exit_code is not None:
        raise SystemExit(_entrypoint_exit_code)

import os
import re
import asyncio
import json
import logging
import multiprocessing
import signal
import shutil
import subprocess
import sys
import tempfile
import zipfile
import hashlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import datetime, timezone
from threading import Event, Lock
from threading import Thread
from time import monotonic, sleep
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urlparse
from uuid import uuid4

import requests
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.background import BackgroundTask
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from converters.batch import BatchInput, collapse_split_archive_inputs, convert_batch_files, make_batch_inputs, validate_batch_route
from converters.comparison import build_conversion_comparison
from converters.models import ConversionLevel
from converters.executor import convert_file_with_timeout
from converters.registry import find_capability, infer_input_format, list_capabilities, normalize_format, targets_for_source
from converters.contracts import release_status
from converters.sniff import validate_declared_format
from error_guidance import guidance, contextual, platform_for_link, summarize_batches
from error_catalog import classify_error, classify_probe_exception
from fetchers.adapters.bilibili import USER_AGENT as BILIBILI_USER_AGENT, reset_manual_cookie_overrides, set_manual_cookie_overrides
from fetchers.models import ImageAsset, MediaFetchResult, MediaStream, SubtitleTrack
from fetchers.errors import MediaProbeError
from fetchers.auth_context import PLATFORM_DOMAINS, auth_store, parse_cookie_file, use_auth, scoped_request
from fetchers.pipeline import available_output_path, generate_metadata_subtitle_file, media_request_headers, probe_media
from fetchers.subtitle_asr import asr_available, generate_asr_subtitle_file
from fetchers.subtitle_ocr import generate_ocr_subtitle_file, ocr_available
from media.ranker import recommendations
from pdf_engine.models import PdfParseMode
from pdf_engine.providers.mineru import MinerUProvider
from pdf_engine.service import analyze_pdf, parse_pdf
from pdf_engine.quality import evaluate_pdf_result
from tasks.media_queue import MediaQueue
from tasks.pdf_queue import PdfQueue
from tasks.subtitle_queue import SubtitleQueue
from tasks.models import TaskKind, TaskStatus
from tasks.store import TaskStore
from tasks.sqlite_store import SQLiteTaskStore, migrate_legacy_json
from tasks.artifacts import artifact_summary, publish_artifact, remove_task_workspace, resolve_artifact, retain_input, seal_artifact, task_output_dir, task_workspace
from runtime_checks import augmented_path, cleanup_task_partials, deep_media_quality, ensure_system_proxy_environment, environment_health, network_subprocess_environment, prepare_output_directory, resolve_tool_path, validate_media_output
from subtitles.service import export_subtitles, normalize_format as normalize_subtitle_format, parse_subtitles
from subtitles.chinese import to_simplified
from web_archive.models import ExtractRequest
from web_archive.pipeline import run_web_archive
from web_archive.queue import WebArchiveQueue
from deployment_security import DESKTOP_ONLY_API_PATHS, SESSION_COOKIE, bearer_token, deployment_security, enforce_server_output_root

ensure_system_proxy_environment()

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / 'templates'
STATIC_DIR = BASE_DIR / 'static'
SCRIPT_PATH = BASE_DIR / 'douyin_fetch.py'
_MEDIA_RESULT_PREFIX = r'^\[douyin-fetch\]\s+'
OUTPUT_FILE_PATTERN = re.compile(_MEDIA_RESULT_PREFIX + r"output file:\s*(.+)$")
PLATFORM_PATTERN = re.compile(_MEDIA_RESULT_PREFIX + r"platform:\s*(.+)$")
TITLE_PATTERN = re.compile(_MEDIA_RESULT_PREFIX + r"title:\s*(.+)$")
COVER_URL_PATTERN = re.compile(_MEDIA_RESULT_PREFIX + r"cover url:\s*(.+)$")
COVER_FILE_PATTERN = re.compile(_MEDIA_RESULT_PREFIX + r"cover file:\s*(.+)$")
SUBTITLE_FILE_PATTERN = re.compile(_MEDIA_RESULT_PREFIX + r"subtitle file:\s*(.+)$")
SUBTITLE_COUNT_PATTERN = re.compile(_MEDIA_RESULT_PREFIX + r"subtitle count:\s*(\d+)$")
SUBTITLE_DETAIL_PATTERN = re.compile(_MEDIA_RESULT_PREFIX + r"subtitle detail:\s*([^|]+)\|([^|]+)\|(.+)$", re.MULTILINE)
SUBTITLE_PENDING_PATTERN = re.compile(_MEDIA_RESULT_PREFIX + r"subtitle pending:\s*(true|false)$", re.IGNORECASE)
MEDIA_KIND_PATTERN = re.compile(_MEDIA_RESULT_PREFIX + r"captured media kind:\s*(.+)$")
IMAGE_FILE_PATTERN = re.compile(_MEDIA_RESULT_PREFIX + r"image file:\s*(.+)$")
IMAGE_COUNT_PATTERN = re.compile(_MEDIA_RESULT_PREFIX + r"image count:\s*(\d+)$")
PROGRESS_PATTERN = re.compile(_MEDIA_RESULT_PREFIX + r"progress:\s*([^|]*)\|(.+)$")
UPLOAD_CHUNK_SIZE = 1024 * 1024
MAX_CONVERT_FILE_BYTES = int(os.getenv('STREAMDOCK_MAX_CONVERT_FILE_BYTES', str(500 * 1024 * 1024)))
MAX_CONVERT_BATCH_FILES = int(os.getenv('STREAMDOCK_MAX_CONVERT_BATCH_FILES', '50'))
MAX_CONVERT_BATCH_TOTAL_BYTES = int(os.getenv('STREAMDOCK_MAX_CONVERT_BATCH_TOTAL_BYTES', str(1024 * 1024 * 1024)))
CONVERT_TIMEOUT_SECONDS = int(os.getenv('STREAMDOCK_CONVERT_TIMEOUT_SECONDS', '120'))
MEDIA_TIMEOUT_SECONDS = int(os.getenv('STREAMDOCK_MEDIA_TIMEOUT_SECONDS', str(20 * 60)))
MEDIA_IDLE_TIMEOUT_SECONDS = int(os.getenv('STREAMDOCK_MEDIA_IDLE_TIMEOUT_SECONDS', str(5 * 60)))
MAX_SUBTITLE_FILE_BYTES = int(os.getenv('STREAMDOCK_MAX_SUBTITLE_FILE_BYTES', str(5 * 1024 * 1024)))
MAX_API_REQUEST_BYTES = int(os.getenv('STREAMDOCK_MAX_API_REQUEST_BYTES', str(1024 * 1024 * 1024)))
CONVERT_PREVIEW_ROOT = Path(tempfile.gettempdir()) / 'streamdock-convert-previews'

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


@asynccontextmanager
async def application_lifespan(_app: FastAPI):
    config = deployment_security()
    if config.server and config.errors:
        raise RuntimeError('服务器模式配置无效：' + '；'.join(config.errors))
    yield


app = FastAPI(title='Douyin Local Fetch UI', lifespan=application_lifespan)
app.mount('/static', StaticFiles(directory=str(STATIC_DIR)), name='static')


def _normalized_media_options(
    audio_bitrate: int = 192,
    audio_sample_rate: int = 0,
    video_max_width: int = 0,
    video_frame_rate: int = 0,
    video_bitrate: int = 0,
    video_crf: int = 22,
    hardware_acceleration: str = 'software',
) -> dict[str, object]:
    return {
        'audioBitrateKbps': max(32, min(512, audio_bitrate)),
        'audioSampleRate': max(0, min(192000, audio_sample_rate)),
        'videoMaxWidth': max(0, min(7680, video_max_width)),
        'videoFrameRate': max(0, min(240, video_frame_rate)),
        'videoBitrateKbps': max(0, min(100000, video_bitrate)),
        'videoCrf': max(0, min(51, video_crf)),
        'hardwareAcceleration': hardware_acceleration if hardware_acceleration in {'software', 'videotoolbox'} else 'software',
    }


def parse_progress_update(line: str) -> tuple[float | None, str] | None:
    match = PROGRESS_PATTERN.search(line)
    if not match:
        return None
    try:
        progress = float(match.group(1)) if match.group(1).strip() else None
    except (TypeError, ValueError):
        progress = None
    return progress, match.group(2).strip()


def _task_storage_path() -> Path | None:
    """Allow tests and disposable runs to opt out of the user's persistent history."""
    # Spawned probe workers re-import the entrypoint; only the service may
    # recover persistent tasks. Child imports must not mark live tasks failed.
    if multiprocessing.current_process().name != 'MainProcess':
        return None
    configured = os.getenv('STREAMDOCK_TASK_STORAGE_PATH')
    if configured is not None:
        configured = configured.strip()
        return Path(configured).expanduser() if configured else None
    return Path.home() / '.streamdock' / 'tasks.sqlite3'


def _cleanup_removed_task(task) -> None:
    if task.kind == TaskKind.CONVERT:
        remove_task_workspace(task.id)
        shutil.rmtree(CONVERT_PREVIEW_ROOT / task.id, ignore_errors=True)


def _create_task_store():
    storage_path = _task_storage_path()
    if storage_path is None:
        return TaskStore(storage_path=None, on_remove=_cleanup_removed_task)
    if storage_path.suffix.lower() not in {'.sqlite', '.sqlite3', '.db'}:
        return TaskStore(storage_path=storage_path, on_remove=_cleanup_removed_task)
    database_exists = storage_path.exists()
    store = SQLiteTaskStore(storage_path=storage_path, on_remove=_cleanup_removed_task)
    legacy_path = storage_path.with_name('tasks.json')
    if not database_exists and legacy_path.exists():
        migrate_legacy_json(legacy_path, store)
    return store


task_store = _create_task_store()
_media_processes: dict[str, subprocess.Popen[str]] = {}
_media_process_lock = Lock()
_pdf_processes: dict[str, subprocess.Popen[str]] = {}
_pdf_process_lock = Lock()


def _secure_response(response: Response) -> Response:
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('Referrer-Policy', 'same-origin')
    response.headers.setdefault('X-Frame-Options', 'DENY')
    response.headers.setdefault('Permissions-Policy', 'camera=(), microphone=(), geolocation=()')
    return response


@app.middleware('http')
async def local_api_only(request: Request, call_next):
    """Enforce desktop-local or authenticated single-session server mode."""
    config = deployment_security()
    path = request.url.path
    is_api = path.startswith('/api/')
    public_liveness = path in {'/api/health', '/api/health/live'}

    if config.server and public_liveness:
        return _secure_response(await call_next(request))
    if config.server:
        if config.errors:
            return _secure_response(JSONResponse({'success': False, 'error': '；'.join(config.errors)}, status_code=503))
        if not config.host_allowed(request.headers.get('host', '')):
            return _secure_response(JSONResponse({'success': False, 'error': 'Host 不在服务器信任列表中'}, status_code=400))
        if not config.origin_allowed(request.headers.get('origin')):
            return _secure_response(JSONResponse({'success': False, 'error': 'Origin 不在服务器信任列表中'}, status_code=403))
        if not public_liveness and path not in {'/auth', '/auth/logout'}:
            supplied = bearer_token(request.headers.get('authorization')) or request.cookies.get(SESSION_COOKIE)
            if not config.token_matches(supplied):
                if is_api:
                    return _secure_response(JSONResponse({'success': False, 'error': '需要有效的 StreamDock 服务器会话'}, status_code=401))
                return _secure_response(RedirectResponse('/auth', status_code=303))
        if path in DESKTOP_ONLY_API_PATHS:
            return _secure_response(JSONResponse({'success': False, 'error': '服务器模式已禁用本机系统文件操作'}, status_code=403))
    elif is_api:
        client_host = request.client.host if request.client else ''
        if client_host not in {'127.0.0.1', '::1', 'localhost', 'testclient'}:
            return _secure_response(JSONResponse(
                {'success': False, 'error': '为保护本地文件，API 默认仅允许本机访问'},
                status_code=403,
            ))
    content_length = request.headers.get('content-length')
    if is_api and content_length:
        try:
            declared_bytes = int(content_length)
        except ValueError:
            return _secure_response(JSONResponse({'success': False, 'error': 'Content-Length 非法'}, status_code=400))
        if declared_bytes > MAX_API_REQUEST_BYTES:
            return _secure_response(JSONResponse({'success': False, 'error': f'请求体超过上限 {MAX_API_REQUEST_BYTES} 字节'}, status_code=413))
    return _secure_response(await call_next(request))


class FetchRequest(BaseModel):
    link: str = Field(min_length=1)
    outputPath: str = Field(min_length=1)
    outputType: str = Field(pattern=r'^(m4a|mp3|mp4|wav|flac|aac|ogg|opus|mkv|mov|webm)$')
    videoQuality: str | None = None
    authProfileId: str | None = None
    bilibiliCookie: str | None = None
    bilibiliCookieFile: str | None = None
    saveAssets: bool = False
    subtitleStrategy: str | None = None


class BatchFetchRequest(BaseModel):
    links: list[str] = Field(min_length=1, max_length=20)
    outputPath: str = Field(min_length=1)
    outputType: str = Field(pattern=r'^(m4a|mp3|mp4|wav|flac|aac|ogg|opus|mkv|mov|webm)$')
    videoQuality: str | None = None
    authProfiles: dict[str, str] | None = None
    bilibiliCookie: str | None = None
    bilibiliCookieFile: str | None = None
    saveAssets: bool = False
    subtitleStrategy: str | None = None


class SubtitleTextRequest(BaseModel):
    filename: str = 'subtitle.srt'
    text: str = Field(min_length=1, max_length=MAX_SUBTITLE_FILE_BYTES)
    format: str | None = None


class SubtitleCueRequest(BaseModel):
    start: float = Field(ge=0, le=7 * 24 * 60 * 60)
    end: float = Field(gt=0, le=7 * 24 * 60 * 60)
    text: str = Field(min_length=1, max_length=4000)


class SubtitleExportRequest(BaseModel):
    filename: str = 'subtitle'
    format: str = 'srt'
    cues: list[SubtitleCueRequest] = Field(min_length=1, max_length=5000)


class SubtitleRegenerateRequest(BaseModel):
    strategy: str = Field(default='native-asr-ocr', pattern=r'^(native-asr|native-asr-ocr|ocr)$')
    language: str | None = Field(default=None, max_length=20)


class TaskSubtitleSaveRequest(SubtitleExportRequest):
    sourcePath: str | None = None


class ProbeRequest(BaseModel):
    link: str = Field(min_length=1)
    bilibiliCookie: str | None = None
    bilibiliCookieFile: str | None = None
    authProfileId: str | None = None


class MediaAuthRequest(BaseModel):
    cookie: str = Field(min_length=3, max_length=16384)
    save: bool = False


class MediaDiagnosticsRequest(BaseModel):
    links: list[str] = Field(min_length=1, max_length=10)
    fullDownload: bool = False


_diagnostic_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='streamdock-media-diagnostic')
_diagnostic_lock = Lock()
_diagnostic_runs: dict[str, dict[str, object]] = {}
_diagnostic_cancels: dict[str, Event] = {}
_diagnostic_futures: dict[str, object] = {}


def media_auth_profile(link: str, profile_id: str | None = None, version: int | None = None):
    from fetchers.pipeline import detect_platform_adapter
    try:
        platform = detect_platform_adapter(link).platform_name
    except ValueError:
        if profile_id:
            raise
        return None
    if profile_id and platform not in PLATFORM_DOMAINS:
        raise ValueError('该平台尚不支持授权配置')
    return auth_store.get(platform, profile_id, version) if platform in PLATFORM_DOMAINS else None




def media_cover_headers(raw_url: str) -> dict[str, str]:
    parsed = urlparse(raw_url)
    host = parsed.netloc.lower()
    referer = f'{parsed.scheme}://{parsed.netloc}/'
    if 'hdslb.com' in host or 'bilibili.com' in host:
        referer = 'https://www.bilibili.com/'
    elif 'douyinpic.com' in host or 'douyin.com' in host or 'douyincdn.com' in host:
        referer = 'https://www.douyin.com/'
    elif 'xhscdn.com' in host or 'xiaohongshu.com' in host:
        referer = 'https://www.xiaohongshu.com/'
    elif 'twimg.com' in host or host == 'x.com' or host.endswith('.x.com') or 'twitter.com' in host:
        referer = 'https://x.com/'
    return {
        'User-Agent': BILIBILI_USER_AGENT,
        'Referer': referer,
        'Accept': 'image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8',
    }


def sniff_image_media_type(content: bytes, fallback: str = 'image/jpeg') -> str | None:
    head = content[:16]
    if head.startswith(bytes.fromhex('ffd8ff')):
        return 'image/jpeg'
    if head.startswith(bytes.fromhex('89504e470d0a1a0a')):
        return 'image/png'
    if head.startswith(b'GIF87a') or head.startswith(b'GIF89a'):
        return 'image/gif'
    if len(head) >= 12 and head[:4] == b'RIFF' and head[8:12] == b'WEBP':
        return 'image/webp'
    if content.lstrip()[:5].lower().startswith(b'<svg'):
        return 'image/svg+xml'
    return fallback if fallback.startswith('image/') else None


def normalize_remote_image_url(raw_url: str) -> str:
    # FastAPI has already decoded the outer ``url=`` query parameter once.
    # Do not unquote the embedded remote URL again: signed image URLs (for
    # example Douyin's ``x-signature=...%3D``) require their percent-encoded
    # query value to remain byte-for-byte intact.  A second unquote turns the
    # encoded padding into a literal ``=`` and Douyin responds with HTTP 403.
    value = str(raw_url or '').strip()
    if value.startswith('//'):
        value = f'https:{value}'
    parsed = urlparse(value)
    if parsed.scheme not in {'http', 'https'} or not parsed.netloc:
        raise ValueError('仅支持 http/https 图片链接')
    return value

def extract_output_file(stdout: str) -> str | None:
    for line in stdout.splitlines():
        match = OUTPUT_FILE_PATTERN.search(line)
        if match:
            return match.group(1).strip()
    return None


def extract_platform(stdout: str) -> str | None:
    for line in stdout.splitlines():
        match = PLATFORM_PATTERN.search(line)
        if match:
            return match.group(1).strip()
    return None



def extract_first_match(stdout: str, pattern: re.Pattern[str]) -> str | None:
    for line in stdout.splitlines():
        match = pattern.search(line)
        if match:
            return match.group(1).strip()
    return None


def extract_all_matches(stdout: str, pattern: re.Pattern[str]) -> list[str]:
    values: list[str] = []
    for line in stdout.splitlines():
        match = pattern.search(line)
        if match:
            values.append(match.group(1).strip())
    return values

def serialize_stream(stream: MediaStream) -> dict[str, object]:
    from fetchers.stream_identity import stream_id
    stream_url = stream.url.decode('utf-8', errors='ignore') if isinstance(stream.url, bytes) else str(stream.url)
    parsed = urlparse(stream_url)
    path = str(parsed.path or '').lower()
    is_hls = (stream.container or '').lower() == 'm3u8' or path.endswith('.m3u8')
    return {
        'streamId': stream_id(stream),
        'url': stream_url,
        'host': parsed.netloc,
        'streamType': stream.stream_type,
        'container': stream.container,
        'isHls': is_hls,
        'codec': stream.codec,
        'width': stream.width,
        'height': stream.height,
        'bitrate': stream.bitrate,
        'filesize': stream.filesize,
        'filesizeLabel': format_bytes(stream.filesize) if stream.filesize else None,
        'qualityLabel': stream.quality_label,
    }


def probe_stream_http_info(url: str, *, headers: dict[str, str] | None = None, timeout_seconds: float = 4.0) -> dict[str, object]:
    """A bounded GET is authoritative; HEAD headers alone may describe an error page."""
    if urlparse(url).scheme not in {'http', 'https'}:
        return {'resourceStatus': 'unverified'}
    request_headers = {'User-Agent': 'Mozilla/5.0', **(headers or {}), 'Range': 'bytes=0-1023'}
    try:
        response = scoped_request('get', url, headers=request_headers, timeout=(timeout_seconds, timeout_seconds),
                                allow_redirects=True, stream=True)
        try:
            status = response.status_code
            content_type = str(response.headers.get('content-type') or '').split(';', 1)[0].strip().lower()
            prefix = next(response.iter_content(chunk_size=1024), b'')[:1024]
            media_type = content_type.startswith(('video/', 'audio/')) or content_type in {
                'application/octet-stream', 'binary/octet-stream', 'application/vnd.apple.mpegurl',
                'application/x-mpegurl',
            }
            looks_like_error = prefix.lstrip().lower().startswith((b'<html', b'<!doctype', b'<?xml', b'<error', b'{"error'))
            if status not in {200, 206} or not prefix or not media_type or looks_like_error:
                return {'status': status, 'resourceStatus': 'invalid' if status not in {200, 206} or looks_like_error else 'unverified'}
            content_range = str(response.headers.get('content-range') or '')
            range_match = re.fullmatch(r'bytes\s+\d+-\d+/(\d+)', content_range, re.I)
            length_header = str(response.headers.get('content-length') or '')
            total = int(range_match.group(1)) if status == 206 and range_match else (
                int(length_header) if status == 200 and length_header.isdigit() else None
            )
            if total is not None and total < len(prefix):
                total = None
            return {
                'status': status, 'resourceStatus': 'sampled', 'contentType': content_type,
                'contentLength': total, 'contentLengthLabel': format_bytes(total) if total else None,
                'finalHost': urlparse(response.url).netloc,
            }
        finally:
            response.close()
    except Exception:
        return {'resourceStatus': 'unverified'}


def enrich_serialized_streams(streams: list[dict[str, object]], preferred_url: str | None,
                              headers: dict[str, str] | None = None, deadline: float | None = None) -> list[dict[str, object]]:
    enriched: list[dict[str, object]] = []
    for index, stream in enumerate(streams):
        item = dict(stream)
        should_probe = (
            bool(item.get('url'))
            and not item.get('isHls')
            and (item.get('url') == preferred_url or index < 3)
        )
        if deadline is not None and deadline - monotonic() < .25:
            should_probe = False
        if should_probe:
            timeout_seconds = min(4.0, max(.25, deadline - monotonic())) if deadline is not None else 4.0
            http_info = probe_stream_http_info(str(item.get('url')), headers=headers, timeout_seconds=timeout_seconds)
            item['resourceStatus'] = http_info.get('resourceStatus', 'unverified')
            size = http_info.get('contentLength')
            if item['resourceStatus'] == 'sampled' and size:
                item['filesize'] = size
                item['filesizeLabel'] = http_info.get('contentLengthLabel')
            else:
                item['filesize'] = None
                item['filesizeLabel'] = None
            if item['resourceStatus'] == 'sampled' and http_info.get('contentType'):
                item['contentType'] = http_info.get('contentType')
            if http_info.get('finalHost'):
                item['finalHost'] = http_info.get('finalHost')
        elif item.get('filesize') and not item.get('resourceStatus'):
            item['resourceStatus'] = 'declared'
            item['sizeSource'] = 'platform-declared'
        enriched.append(item)
    return enriched


def serialize_subtitle_track(track: SubtitleTrack) -> dict[str, object]:
    return {
        'url': track.url,
        'language': track.language,
        'label': track.label,
        'format': track.format,
        'source': track.source,
    }


def serialize_image_asset(image: ImageAsset) -> dict[str, object]:
    return {
        'url': image.url,
        'candidateCount': 1 + len(image.alternate_urls),
        'width': image.width,
        'height': image.height,
        'format': image.format,
        'filesize': image.filesize,
        'qualityLabel': image.quality_label,
        'watermarked': image.watermarked,
    }


def safe_metadata(metadata: dict[str, object]) -> dict[str, object]:
    allowed = {
        'capture_strategy', 'resolve_method', 'media_kind', 'cookie_source',
        'browser_runtime',
        'stream_layout', 'bvid', 'cid', 'raw_platform_id', 'aweme_id', 'note_id', 'photo_id', 'short_url',
        'image_count', 'content_scope', 'scope_warning',
    }
    safe: dict[str, object] = {}
    for key, value in (metadata or {}).items():
        if key in allowed and value not in (None, ''):
            safe[key] = value
    return safe


def infer_video_info(result: MediaFetchResult) -> dict[str, object]:
    best = result.preferred_video
    return {
        'bestQualityLabel': best.quality_label if best else None,
        'bestResolution': f'{best.width}×{best.height}' if best and best.width and best.height else None,
        'bestCodec': best.codec if best else None,
        'bestBitrate': best.bitrate if best else None,
        'delivery': 'image-collection' if result.content_type == 'images' else infer_probe_delivery(result),
        'videoStreamCount': len(result.video_streams),
        'audioStreamCount': len(result.audio_streams),
        'subtitleCount': len(result.subtitle_tracks),
        'coverAvailable': bool(result.cover_url),
        'imageCount': len(result.image_assets),
    }


def infer_probe_delivery(result: MediaFetchResult) -> str:
    streams = result.video_streams or []
    for stream in streams:
        container = str(stream.container or '').lower()
        url = str(stream.url or '').lower()
        if container == 'm3u8' or url.endswith('.m3u8'):
            return 'hls'
    return 'direct'


def infer_access_hint(result: MediaFetchResult) -> str:
    metadata = result.metadata or {}
    platform = result.platform
    capture_strategy = str(metadata.get('capture_strategy') or '')
    cookie_source = metadata.get('cookie_source')

    if platform == 'bilibili':
        if cookie_source:
            return '已使用登录态，清晰度上限取决于账号权限或会员状态'
        return '未检测到登录态，当前可用清晰度可能受限'

    if platform == 'douyin':
        if result.content_type == 'images':
            return f'已识别抖音图文作品，共 {len(result.image_assets)} 张无水印图片'
        if capture_strategy == 'chrome-cookies':
            return '已使用浏览器登录态，当前优先返回可达最高档'
        if capture_strategy == 'no-login':
            return '未登录探测，当前可用清晰度可能受限'

    if len(result.video_streams) <= 1:
        return f'当前仅返回 {len(result.video_streams)} 档清晰度'

    return '自动选择当前可达最高画质'


def infer_source_hint(result: MediaFetchResult) -> str:
    metadata = result.metadata or {}
    platform = result.platform
    resolve_method = str(metadata.get('resolve_method') or '')
    capture_strategy = str(metadata.get('capture_strategy') or '')

    if platform == 'xiaohongshu':
        if resolve_method == 'playwright-fallback':
            return '结构化提取失败，已回退浏览器抓取，清晰度选项可能不完整'
        return '已从页面结构化数据提取视频流'

    if platform == 'weibo':
        if resolve_method == 'playwright-fallback':
            return '微博结构化数据不可用，已回退浏览器抓取'
        return '已从微博页面数据提取视频流'

    if platform == 'channels':
        if resolve_method == 'preview-api-shorturi':
            return '已从视频号分享预览接口提取视频流'
        if resolve_method == 'preview-api-exportid':
            return '已从视频号分享深解析链路提取视频流'
        if resolve_method == 'playwright-fallback':
            return '视频号结构化数据不可用，已回退浏览器抓取'
        return '已从视频号页面变体提取清晰度信息'

    if platform == 'kuaishou':
        if capture_strategy == 'mobile-init-state':
            return '已从快手移动端页面清单提取视频流'

    if platform == 'douyin':
        if result.content_type == 'images':
            return '已从抖音移动端分享页结构化数据提取无水印图片集'
        if capture_strategy == 'share-page':
            return '已从抖音移动端分享页结构化数据提取视频流'
        if capture_strategy == 'chrome-cookies':
            return '已使用浏览器登录态抓取抖音视频流'
        if capture_strategy == 'no-login':
            return '已使用未登录模式抓取抖音视频流'

    if platform == 'bilibili':
        return '已从 B 站播放接口提取视频与音频流'

    return '已完成当前链接的视频流探测'


def build_probe_summary(result: MediaFetchResult) -> dict[str, object]:
    if result.content_type == 'images':
        first = result.image_assets[0] if result.image_assets else None
        return {
            'qualityCount': 0,
            'imageCount': len(result.image_assets),
            'bestResolution': f'{first.width}×{first.height}' if first and first.width and first.height else None,
            'delivery': 'image-collection',
            'sourceHint': infer_source_hint(result),
            'deliveryHint': '将按原顺序逐张保存，并生成不二次压缩的 ZIP',
            'accessHint': infer_access_hint(result),
            'coverAvailable': bool(result.cover_url),
            'subtitleCount': 0,
            'downloadHint': f'已识别 {len(result.image_assets)} 张无水印图片，将保留平台返回的原始文件字节',
        }
    delivery = infer_probe_delivery(result)
    best = result.preferred_video
    best_filesize = best.filesize if best else None
    best_bitrate = best.bitrate if best else None
    return {
        'qualityCount': len(result.video_streams),
        'bestQualityLabel': result.preferred_video.quality_label if result.preferred_video else None,
        'bestResolution': f'{best.width}×{best.height}' if best and best.width and best.height else None,
        'bestContainer': best.container if best else None,
        'bestCodec': best.codec if best else None,
        'bestBitrate': best_bitrate,
        'bestBitrateLabel': f'{round(best_bitrate / 1000)} kbps' if best_bitrate else None,
        'bestFilesize': best_filesize,
        'bestFilesizeLabel': format_bytes(best_filesize) if best_filesize else None,
        'delivery': delivery,
        'sourceHint': infer_source_hint(result),
        'deliveryHint': '当前为 HLS 流，下载时会走 ffmpeg 合流' if delivery == 'hls' else '当前为直链视频流',
        'accessHint': infer_access_hint(result),
        'coverAvailable': bool(result.cover_url),
        'subtitleCount': len(result.subtitle_tracks),
        'downloadHint': (
            '平台未返回文件大小，下载耗时取决于当前 CDN 速度'
            if best and not best_filesize else
            '文件较大，建议确认网络稳定后下载'
            if best_filesize and best_filesize >= 100 * 1024 * 1024 else
            '资源体积较小或中等，可直接下载'
            if best else '未发现视频流'
        ),
    }


def serialize_probe_result(result: MediaFetchResult, *, deadline: float | None = None) -> dict[str, object]:
    from fetchers.registry import get_registered_adapters
    adapter = next((item for item in get_registered_adapters() if item.platform_name == result.platform), None)
    preferred_url = result.preferred_video.url if result.preferred_video else None
    serialized_video_streams = enrich_serialized_streams(
        [serialize_stream(stream) for stream in result.video_streams],
        preferred_url,
        headers=media_request_headers(result, adapter),
        deadline=deadline,
    )
    stream_by_url = {str(stream.get('url')): stream for stream in serialized_video_streams if stream.get('url')}
    ranked = recommendations([
        replace(stream, filesize=(stream_by_url.get(stream.url) or {}).get('filesize')
                if (stream_by_url.get(stream.url) or {}).get('resourceStatus') == 'sampled' else None)
        for stream in result.video_streams
    ])

    def recommendation(strategy: str) -> dict[str, object] | None:
        item = ranked[strategy]
        if item is None:
            return None
        serialized = stream_by_url.get(item.stream.url) or serialize_stream(item.stream)
        return {
            'strategy': strategy,
            'score': round(item.score, 2),
            'reason': item.reason,
            'stream': serialized,
        }

    probe_summary = build_probe_summary(result)
    if result.preferred_video and result.preferred_video.url in stream_by_url:
        preferred_stream = stream_by_url[result.preferred_video.url]
        probe_summary['resourceStatus'] = preferred_stream.get('resourceStatus', 'unverified')
        if preferred_stream.get('resourceStatus') == 'sampled':
            probe_summary['downloadHint'] = '资源前缀可读；完整下载与解码尚未验证'
        elif preferred_stream.get('resourceStatus') == 'invalid':
            probe_summary['downloadHint'] = '当前推荐流返回错误或非媒体内容，请更换候选流或稍后重试'
        else:
            probe_summary['downloadHint'] = '资源尚未核实；解析成功不代表文件可下载'
        if preferred_stream.get('resourceStatus') in {'sampled', 'declared'}:
            probe_summary['bestFilesize'] = preferred_stream.get('filesize')
            probe_summary['bestFilesizeLabel'] = preferred_stream.get('filesizeLabel')
            probe_summary['sizeSource'] = ('range-verified' if preferred_stream.get('resourceStatus') == 'sampled'
                                           else 'platform-declared')
        else:
            probe_summary['bestFilesize'] = None
            probe_summary['bestFilesizeLabel'] = None
            probe_summary['sizeSource'] = 'unknown'

    return {
        'success': True,
        'validationStages': {'metadataExtracted': True,
                             'resourceSampled': probe_summary.get('resourceStatus') == 'sampled',
                             'downloadValidated': False},
        'platform': result.platform,
        'title': result.title,
        'contentType': result.content_type,
        'sourceUrl': result.source_url,
        'finalUrl': result.final_url,
        'coverUrl': result.cover_url,
        'author': result.author,
        'metadata': safe_metadata(result.metadata),
        'videoInfo': infer_video_info(result),
        'subtitleTracks': [serialize_subtitle_track(track) for track in result.subtitle_tracks],
        'assetSummary': {
            'coverAvailable': bool(result.cover_url),
            'subtitleCount': len(result.subtitle_tracks),
            'imageCount': len(result.image_assets),
        },
        'imageAssets': [serialize_image_asset(image) for image in result.image_assets],
        'videoStreams': serialized_video_streams,
        'audioStreams': [serialize_stream(stream) for stream in result.audio_streams],
        'preferredVideoQuality': result.preferred_video.quality_label if result.preferred_video else None,
        'recommendations': {
            key: recommendation(key)
            for key in ('best_quality', 'best_compatibility', 'smallest_size')
        },
        'probeSummary': probe_summary,
    }


@contextmanager
def bilibili_cookie_env(raw_cookie: str | None = None, cookie_file: str | None = None):
    tokens = set_manual_cookie_overrides(raw_cookie, cookie_file)
    try:
        yield
    finally:
        reset_manual_cookie_overrides(tokens)


def build_subprocess_env(*, raw_cookie: str | None = None, cookie_file: str | None = None) -> dict[str, str]:
    env = network_subprocess_environment()
    env['PATH'] = augmented_path(env.get('PATH'))
    if raw_cookie:
        env['BILIBILI_COOKIE'] = raw_cookie
    else:
        env.pop('BILIBILI_COOKIE', None)
    if cookie_file:
        env['BILIBILI_COOKIE_FILE'] = cookie_file
    else:
        env.pop('BILIBILI_COOKIE_FILE', None)
    return env


def format_bytes(value: int) -> str:
    if value >= 1024 * 1024 * 1024:
        return f'{value / 1024 / 1024 / 1024:.1f}GB'
    if value >= 1024 * 1024:
        return f'{value / 1024 / 1024:.0f}MB'
    if value >= 1024:
        return f'{value / 1024:.0f}KB'
    return f'{value}B'


def public_error_message(raw_error: str | None, *, fallback: str = '操作失败') -> str:
    """Return a concise user-facing error without leaking a Python traceback."""
    return str(classify_error(raw_error, fallback=fallback)['message'])


async def save_upload_with_limits(
    upload: UploadFile,
    destination: Path,
    *,
    max_file_bytes: int | None = None,
    current_total_bytes: int = 0,
    max_total_bytes: int | None = None,
) -> int:
    effective_max_file_bytes = MAX_CONVERT_FILE_BYTES if max_file_bytes is None else max_file_bytes
    destination.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with destination.open('wb') as output:
        while True:
            chunk = await upload.read(UPLOAD_CHUNK_SIZE)
            if not chunk:
                break
            written += len(chunk)
            if written > effective_max_file_bytes:
                raise HTTPException(
                    status_code=413,
                    detail=f'上传文件超过单文件上限 {format_bytes(effective_max_file_bytes)}：{upload.filename or "input"}',
                )
            if max_total_bytes is not None and current_total_bytes + written > max_total_bytes:
                raise HTTPException(
                    status_code=413,
                    detail=f'批量上传总大小超过上限 {format_bytes(max_total_bytes)}',
                )
            output.write(chunk)
    return written


def run_media_fetch(payload: dict[str, object]) -> dict[str, object]:
    command = [
        sys.executable,
        str(SCRIPT_PATH),
        '--link', str(payload.get('link') or ''),
        '--outputPath', str(payload.get('outputPath') or ''),
        '--outputType', str(payload.get('outputType') or ''),
    ]
    video_quality = str(payload.get('videoQuality') or '').strip()
    if video_quality:
        command.extend(['--videoQuality', video_quality])
    if bool(payload.get('saveAssets')):
        command.append('--saveAssets')
    subtitle_strategy = str(payload.get('subtitleStrategy') or '').strip()
    if subtitle_strategy:
        command.extend(['--subtitleStrategy', subtitle_strategy])
    task_id = str(payload.get('_taskId') or '').strip()
    should_defer_subtitles = (
        bool(task_id)
        and bool(payload.get('saveAssets'))
        and str(payload.get('outputType') or '') in {'mp4', 'mkv', 'mov', 'webm'}
        and (subtitle_strategy or 'native-asr-ocr') in {'native-asr', 'native-asr-ocr', 'ocr'}
    )
    if should_defer_subtitles:
        command.append('--deferGeneratedSubtitles')

    env = build_subprocess_env(
        raw_cookie=str(payload.get('bilibiliCookie') or '').strip() or None,
        cookie_file=str(payload.get('bilibiliCookieFile') or '').strip() or None,
    )
    auth_temp_path: Path | None = None
    profile_id = str(payload.get('authProfileId') or '').strip()
    if profile_id:
        profile = media_auth_profile(str(payload.get('link') or ''), profile_id,
                                     int(payload['authVersion']) if payload.get('authVersion') is not None else None)
        if profile is None:
            raise ValueError('平台授权配置已失效')
        fd, filename = tempfile.mkstemp(prefix='streamdock-media-auth-')
        auth_temp_path = Path(filename)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as auth_file:
                json.dump(profile.__dict__, auth_file)
            os.chmod(auth_temp_path, 0o600)
        except Exception:
            auth_temp_path.unlink(missing_ok=True)
            raise
        env['STREAMDOCK_MEDIA_AUTH_TASK_FILE'] = str(auth_temp_path)
    if task_id:
        env['STREAMDOCK_TASK_ID'] = task_id
    try:
        if not task_id:
            completed = subprocess.run(
                command,
                cwd=str(BASE_DIR),
                text=True,
                capture_output=True,
                env=env,
                timeout=MEDIA_TIMEOUT_SECONDS,
            )
            returncode = completed.returncode
            stdout = completed.stdout.strip()
            stderr = completed.stderr.strip()
        else:
            process = subprocess.Popen(
                command,
                cwd=str(BASE_DIR),
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                start_new_session=True,
            )
            with _media_process_lock:
                _media_processes[task_id] = process
            stdout_lines: list[str] = []
            stderr_lines: list[str] = []

            def consume(stream, sink: list[str], *, report_progress: bool = False) -> None:
                if stream is None:
                    return
                for line in iter(stream.readline, ''):
                    clean = line.rstrip()
                    sink.append(clean)
                    if report_progress:
                        progress_update = parse_progress_update(clean)
                        if progress_update:
                            progress_value, stage = progress_update
                            current = task_store.get(task_id)
                            logs = list(current.logs if current else [])
                            if not logs or logs[-1] != stage:
                                logs.append(stage)
                            task_store.update(task_id, logs=logs[-40:], stage=stage, progress=progress_value)

            stdout_thread = Thread(target=consume, args=(process.stdout, stdout_lines), kwargs={'report_progress': True}, daemon=True)
            stderr_thread = Thread(target=consume, args=(process.stderr, stderr_lines), daemon=True)
            stdout_thread.start()
            stderr_thread.start()
            started = monotonic()
            last_activity = started
            observed_output_lines = 0
            try:
                while process.poll() is None:
                    current_output_lines = len(stdout_lines) + len(stderr_lines)
                    if current_output_lines > observed_output_lines:
                        last_activity = monotonic()
                        observed_output_lines = current_output_lines
                    now = monotonic()
                    if now - started > MEDIA_TIMEOUT_SECONDS:
                        terminate_media_process(task_id)
                        raise subprocess.TimeoutExpired(command, MEDIA_TIMEOUT_SECONDS)
                    if now - last_activity > MEDIA_IDLE_TIMEOUT_SECONDS:
                        terminate_media_process(task_id)
                        raise subprocess.TimeoutExpired(command, MEDIA_IDLE_TIMEOUT_SECONDS)
                    sleep(.2)
                stdout_thread.join(timeout=2)
                stderr_thread.join(timeout=2)
                returncode = process.returncode
                stdout = '\n'.join(stdout_lines).strip()
                stderr = '\n'.join(stderr_lines).strip()
            finally:
                with _media_process_lock:
                    _media_processes.pop(task_id, None)
    except subprocess.TimeoutExpired:
        if task_id:
            terminate_media_process(task_id)
            cleanup_task_partials(Path(str(payload.get('outputPath') or '')).expanduser(), task_id)
        return {
            'success': False,
            'stdout': '',
            'stderr': '',
            'returncode': None,
            'outputPath': None,
            'platform': None,
            'error': f'视频解析超时（timeout，总超时 {MEDIA_TIMEOUT_SECONDS} 秒 / 空闲超时 {MEDIA_IDLE_TIMEOUT_SECONDS} 秒），已终止任务',
        }
    finally:
        if auth_temp_path:
            auth_temp_path.unlink(missing_ok=True)

    output_file = extract_output_file(stdout)
    platform = extract_platform(stdout)
    title = extract_first_match(stdout, TITLE_PATTERN)
    cover_url = extract_first_match(stdout, COVER_URL_PATTERN)
    cover_file = extract_first_match(stdout, COVER_FILE_PATTERN)
    subtitle_files = extract_all_matches(stdout, SUBTITLE_FILE_PATTERN)
    subtitle_details = [
        {'source': match.group(1).strip(), 'quality': match.group(2).strip(), 'path': match.group(3).strip()}
        for match in SUBTITLE_DETAIL_PATTERN.finditer(stdout)
    ]
    subtitle_count_raw = extract_first_match(stdout, SUBTITLE_COUNT_PATTERN)
    subtitle_count = int(subtitle_count_raw) if subtitle_count_raw and subtitle_count_raw.isdigit() else len(subtitle_files)
    subtitle_pending_raw = extract_first_match(stdout, SUBTITLE_PENDING_PATTERN)
    subtitle_pending = str(subtitle_pending_raw or '').lower() == 'true'
    media_kind = extract_first_match(stdout, MEDIA_KIND_PATTERN)
    image_files = extract_all_matches(stdout, IMAGE_FILE_PATTERN)
    image_count_raw = extract_first_match(stdout, IMAGE_COUNT_PATTERN)
    image_count = int(image_count_raw) if image_count_raw and image_count_raw.isdigit() else len(image_files)
    success = returncode == 0
    validation = None
    if success and output_file:
        try:
            if media_kind == 'images':
                archive = Path(output_file)
                if not archive.is_file() or archive.suffix.lower() != '.zip':
                    raise RuntimeError('图片集输出压缩包不存在')
                with zipfile.ZipFile(archive) as bundle:
                    names = [name for name in bundle.namelist() if not name.endswith('/')]
                    if bundle.testzip() is not None or len(names) != image_count:
                        raise RuntimeError('图片集输出压缩包校验失败')
                validation = {
                    'valid': True,
                    'kind': 'images',
                    'imageCount': image_count,
                    'archiveFormat': 'zip',
                    'sizeBytes': archive.stat().st_size,
                }
            else:
                output_kind = 'video' if str(payload.get('outputType') or '') in {'mp4', 'mkv', 'mov', 'webm'} else 'audio'
                validation = validate_media_output(Path(output_file), expected_kind=output_kind)
        except Exception as exc:
            success = False
            stderr = str(exc)
    if media_kind == 'images':
        subtitle_job = {
            'status': 'skipped',
            'message': '图文作品不需要字幕处理',
            'strategy': None,
        }
    elif not bool(payload.get('saveAssets')):
        subtitle_job = {
            'status': 'not_requested',
            'message': '未开启字幕保存',
            'strategy': subtitle_strategy or 'native-asr-ocr',
        }
    elif subtitle_pending:
        subtitle_job = {
            'status': 'pending',
            'message': '视频已下载，字幕将在后台识别',
            'strategy': subtitle_strategy or 'native-asr-ocr',
        }
    elif subtitle_files:
        subtitle_job = {
            'status': 'completed',
            'message': '字幕已保存',
            'strategy': subtitle_strategy or 'native-asr-ocr',
        }
    elif str(payload.get('outputType') or '') not in {'mp4', 'mkv', 'mov', 'webm'}:
        subtitle_job = {
            'status': 'skipped',
            'message': '音频导出任务不生成画面字幕',
            'strategy': subtitle_strategy or 'native-asr-ocr',
        }
    else:
        subtitle_job = {
            'status': 'unavailable',
            'message': '当前策略未生成字幕',
            'strategy': subtitle_strategy or 'native-asr-ocr',
        }
    body: dict[str, object] = {
        'success': success,
        'downloadCompleted': success and bool(output_file),
        'stdout': stdout,
        'stderr': stderr,
        'returncode': returncode,
        'outputPath': output_file,
        'platform': platform,
        'title': title,
        'coverUrl': cover_url,
        'mediaKind': media_kind,
        'imageCount': image_count,
        'subtitleCount': len(subtitle_files),
        'availableSubtitleCount': subtitle_count,
        'scopeWarning': extract_first_match(stdout, re.compile(_MEDIA_RESULT_PREFIX + r'交付范围[：:]\s*(.+)$')),
        'coverFailed': bool(success and not cover_file and extract_first_match(
            stdout, re.compile(_MEDIA_RESULT_PREFIX + r'cover failed: (true)$'))),
        'subtitleJob': subtitle_job,
        'assets': {
            'cover': cover_file,
            'subtitles': subtitle_files,
            'subtitleDetails': subtitle_details,
            'images': image_files,
            'archive': output_file if media_kind == 'images' else None,
        },
        'validation': validation,
    }
    if not success:
        error_info = classify_error(stderr or stdout, fallback='解析失败')
        for line in stdout.splitlines():
            prefix = '[douyin-fetch] error info: '
            if line.startswith(prefix):
                try:
                    candidate = json.loads(line[len(prefix):])
                except (ValueError, TypeError):
                    continue
                if isinstance(candidate, dict) and isinstance(candidate.get('code'), str) and isinstance(candidate.get('message'), str):
                    error_info = candidate
        body['error'] = error_info['message']
        body['errorCode'] = error_info['code']
        body['errorInfo'] = error_info
        # 不把完整 Python traceback 传给前端或任务中心。
        body['stderr'] = body['error']
        if 'traceback (most recent call last)' in stdout.lower():
            body['stdout'] = ''
    return body


def terminate_media_process(task_id: str) -> bool:
    with _media_process_lock:
        process = _media_processes.get(task_id)
    if process is None or process.poll() is not None:
        return False
    try:
        if sys.platform != 'win32':
            os.killpg(process.pid, signal.SIGTERM)
        else:
            process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            if sys.platform != 'win32':
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        return True
    except (OSError, ProcessLookupError):
        return False


def terminate_pdf_process(task_id: str) -> bool:
    with _pdf_process_lock:
        process = _pdf_processes.get(task_id)
    if process is None or process.poll() is not None:
        return False
    try:
        if sys.platform != 'win32':
            os.killpg(process.pid, signal.SIGTERM)
        else:
            process.terminate()
        return True
    except (OSError, ProcessLookupError):
        return False


def run_subtitle_recognition(payload: dict[str, object]) -> dict[str, object]:
    """Generate optional subtitle sidecars without delaying the completed video task."""
    video_path = Path(str(payload.get('inputPath') or '')).expanduser().resolve()
    if not video_path.exists() or not video_path.is_file():
        raise FileNotFoundError('视频文件不存在，无法继续识别字幕')
    strategy = str(payload.get('strategy') or 'native-asr-ocr').strip().lower()
    output_dir = video_path.parent
    base_name = video_path.stem
    subtitles: list[str] = []
    details: list[dict[str, object]] = []
    errors: list[str] = []

    if strategy in {'native-asr', 'native-asr-ocr'}:
        if asr_available():
            try:
                asr_path = available_output_path(output_dir, f'{base_name}_subtitle_asr', 'srt')
                generated = generate_asr_subtitle_file(
                    video_path,
                    asr_path,
                    language=str(payload.get('language') or '').strip() or None,
                )
                if generated:
                    subtitles.append(str(generated))
                    details.append({
                        'path': str(generated),
                        'source': 'speech-asr',
                        'quality': 'medium',
                        'needsReview': True,
                        'language': str(payload.get('language') or '').strip() or os.getenv('STREAMDOCK_SUBTITLE_ASR_LANG', 'zh'),
                        'label': '语音识别字幕（需校对）',
                    })
            except Exception as exc:
                errors.append(f'语音识别失败：{exc}')
        else:
            errors.append('本机未安装可用的 Whisper 语音识别引擎')

    if not subtitles and strategy in {'native-asr-ocr', 'ocr'}:
        if ocr_available():
            try:
                ocr_path = available_output_path(output_dir, f'{base_name}_subtitle_ocr', 'srt')
                generated = generate_ocr_subtitle_file(video_path, ocr_path)
                if generated:
                    subtitles.append(str(generated))
                    details.append({
                        'path': str(generated),
                        'source': 'screen-ocr',
                        'quality': 'low',
                        'language': os.getenv('STREAMDOCK_SUBTITLE_OCR_LANG', 'chi_sim+eng'),
                        'label': '画面 OCR 字幕（可能不准确）',
                    })
            except Exception as exc:
                errors.append(f'画面字幕识别失败：{exc}')
        elif strategy == 'ocr':
            errors.append('本机未安装可用的 OCR 字幕引擎')

    if not subtitles and strategy == 'native-asr-ocr':
        try:
            title = str(payload.get('title') or base_name).strip()
            source_url = str(payload.get('sourceUrl') or '').strip()
            platform = str(payload.get('platform') or 'unknown').strip()
            fallback_result = MediaFetchResult(
                platform=platform,
                content_type='video',
                title=title,
                source_url=source_url,
                final_url=source_url,
                cover_url=None,
                author=None,
                metadata={'description': title},
            )
            validation = payload.get('validation') if isinstance(payload.get('validation'), dict) else {}
            duration = float((validation or {}).get('durationSeconds') or 0)
            text_path = available_output_path(output_dir, f'{base_name}_subtitle_text', 'srt')
            generated = generate_metadata_subtitle_file(fallback_result, text_path, duration_seconds=duration)
            if generated:
                subtitles.append(str(generated))
                details.append({
                    'path': str(generated),
                    'source': 'metadata-text',
                    'quality': 'low',
                    'language': None,
                    'label': '平台文案兜底（无可识别语音/字幕轨）',
                })
        except Exception as exc:
            errors.append(f'平台文案兜底失败：{exc}')

    if subtitles:
        source = str(details[0].get('source') or '') if details else ''
        message = {
            'speech-asr': '语音字幕已生成，请校对识别内容；生成完成不代表逐字准确',
            'screen-ocr': '画面字幕识别完成，字幕文件已保存',
            'metadata-text': '未获得可用识别字幕，已保存平台文案兜底',
        }.get(source, '字幕文件已保存')
        return {
            'status': 'completed',
            'message': message,
            'subtitles': subtitles,
            'subtitleDetails': details,
        }

    return {
        'status': 'unavailable',
        'message': '未生成字幕，视频文件仍可正常打开',
        'error': '；'.join(errors) if errors else None,
        'subtitles': [],
        'subtitleDetails': [],
    }


def enqueue_subtitle_after_media_success(
    task_id: str,
    payload: dict[str, object],
    result: dict[str, object],
) -> None:
    subtitle_job = result.get('subtitleJob') if isinstance(result.get('subtitleJob'), dict) else {}
    if subtitle_job.get('status') != 'pending':
        return
    subtitle_queue.submit(task_id, {
        'inputPath': result.get('outputPath'),
        'strategy': subtitle_job.get('strategy') or payload.get('subtitleStrategy') or 'native-asr-ocr',
        'title': result.get('title'),
        'platform': result.get('platform'),
        'sourceUrl': payload.get('link'),
        'validation': result.get('validation') or {},
    })


def run_pdf_task(payload: dict[str, object]) -> dict[str, object]:
    task_id = str(payload.get('_taskId') or '')
    input_path = Path(str(payload.get('inputPath') or '')).expanduser().resolve()
    output_dir = Path(str(payload.get('outputPath') or '')).expanduser().resolve()
    requested_mode = PdfParseMode(str(payload.get('mode') or 'auto'))

    def register_process(process: subprocess.Popen[str]) -> None:
        with _pdf_process_lock:
            _pdf_processes[task_id] = process
        current = task_store.get(task_id)
        logs = list(current.logs if current else [])
        current_mode = str(payload.get('_currentMode') or requested_mode.value)
        task_store.update(task_id, logs=[*logs, '文档模型已启动'], stage=f'{current_mode.upper()} 解析中', progress=None)

    try:
        analysis = analyze_pdf(input_path)
        if requested_mode == PdfParseMode.AUTO:
            first_mode = analysis.recommended_mode if analysis.recommended_mode != PdfParseMode.AUTO else PdfParseMode.FAST
            attempts = [first_mode]
            if first_mode == PdfParseMode.FAST:
                attempts.append(PdfParseMode.OCR)
            attempts.append(PdfParseMode.PRECISE)
        else:
            attempts = [requested_mode]
        attempts = list(dict.fromkeys(attempts))
        fallback_history: list[dict[str, object]] = []
        parsed = None
        quality = None
        for index, attempt_mode in enumerate(attempts):
            payload['_currentMode'] = attempt_mode.value
            if output_dir.exists():
                shutil.rmtree(output_dir)
            task_store.update(task_id, stage=f'{attempt_mode.value.upper()} 解析中', progress=None, logs=[f'策略 {index + 1}/{len(attempts)}：{attempt_mode.value}'])
            parsed = parse_pdf(input_path, output_dir, attempt_mode, process_callback=register_process)
            task_store.update(task_id, stage='正在校验解析结果', progress=88 + index * 2)
            quality = evaluate_pdf_result(output_dir)
            fallback_history.append({'mode': attempt_mode.value, 'score': quality['score'], 'valid': quality['valid']})
            if quality['valid']:
                break
        if parsed is None or quality is None or not quality['valid']:
            raise RuntimeError('PDF 解析结果质量校验未通过')
        markdown = next(iter(output_dir.rglob('*.md')), None)
        preview = markdown.read_text(encoding='utf-8', errors='replace')[:6000] if markdown else ''
        return {
            'success': True,
            'provider': parsed.provider,
            'mode': parsed.mode.value,
            'outputPath': parsed.output_dir,
            'files': parsed.files,
            'metadata': parsed.metadata,
            'quality': quality,
            'strategy': {'requestedMode': requested_mode.value, 'attempts': fallback_history, 'finalMode': parsed.mode.value},
            'preview': preview,
            'logs': [f'生成 {len(parsed.files)} 个文件', f'质量评分 {quality["score"]}'],
        }
    finally:
        with _pdf_process_lock:
            _pdf_processes.pop(task_id, None)


subtitle_queue = SubtitleQueue(task_store, run_subtitle_recognition)
media_queue = MediaQueue(task_store, run_media_fetch, success_hook=enqueue_subtitle_after_media_success)
pdf_queue = PdfQueue(task_store, run_pdf_task)
web_archive_queue = WebArchiveQueue(task_store, run_web_archive)


@app.get('/auth', response_class=HTMLResponse)
def server_login_page():
    config = deployment_security()
    if not config.server:
        return RedirectResponse('/', status_code=303)
    return HTMLResponse('''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>StreamDock 服务器登录</title><style>body{font-family:system-ui,sans-serif;max-width:32rem;margin:12vh auto;padding:0 1.5rem;color:#172033}form{display:grid;gap:1rem}input,button{font:inherit;padding:.8rem}button{cursor:pointer}</style></head>
<body><h1>StreamDock</h1><p>请输入服务器访问令牌。令牌仅用于建立 HttpOnly 会话，不会写入 URL。</p>
<form method="post" action="/auth"><label for="apiToken">访问令牌</label><input id="apiToken" name="apiToken" type="password" autocomplete="current-password" required><button type="submit">登录</button></form></body></html>''')


@app.post('/auth')
def server_login(request: Request, apiToken: str = Form(...)):
    config = deployment_security()
    if not config.server:
        return RedirectResponse('/', status_code=303)
    if config.errors:
        return HTMLResponse('服务器配置无效', status_code=503)
    if not config.token_matches(apiToken):
        return HTMLResponse('访问令牌无效', status_code=401)
    response = RedirectResponse('/', status_code=303)
    response.set_cookie(
        SESSION_COOKIE,
        config.token or '',
        httponly=True,
        secure=request.url.scheme == 'https' or os.getenv('STREAMDOCK_SECURE_COOKIE', '0') == '1',
        samesite='strict',
        max_age=8 * 60 * 60,
        path='/',
    )
    return response


@app.post('/auth/logout')
def server_logout():
    response = RedirectResponse('/auth', status_code=303)
    response.delete_cookie(SESSION_COOKIE, path='/', samesite='strict')
    return response


@app.get('/api/health')
@app.get('/api/health/live')
def health():
    """Cheap liveness probe: no subprocesses, directory creation or file I/O."""
    config = deployment_security()
    return JSONResponse({
        'success': True,
        'status': 'live',
        'service': 'streamdock',
        'mode': config.mode,
        'configured': not config.errors,
    })


@app.get('/api/health/ready')
def readiness(outputPath: str | None = None):
    payload = environment_health(outputPath)
    return JSONResponse({'success': payload['healthy'], **payload}, status_code=200 if payload['healthy'] else 503)


@app.post('/api/health/browser/refresh')
def refresh_browser_health():
    from fetchers.browser_runtime import browser_capability
    return JSONResponse({'success': True, 'browser': browser_capability(refresh=True),
                         'mediaQueuePaused': media_queue.is_paused()})


_network_check_lock = Lock()
_CHECK_HOSTS = {
    'youtube': 'www.youtube.com', 'bilibili': 'www.bilibili.com', 'douyin': 'www.douyin.com',
    'weibo': 'weibo.com', 'twitter_x': 'x.com', 'tiktok': 'www.tiktok.com',
    'xiaohongshu': 'www.xiaohongshu.com', 'kuaishou': 'www.kuaishou.com', 'channels': 'channels.weixin.qq.com',
}


@app.post('/api/health/network/{platform}')
def check_platform_network(platform: str):
    host = _CHECK_HOSTS.get(platform)
    if not host:
        return JSONResponse({'success': False, 'error': '请选择支持的平台。'}, status_code=400)
    if not _network_check_lock.acquire(blocking=False):
        return JSONResponse({'success': False, 'error': '正在检查网络，请稍后再试。'}, status_code=429)
    try:
        # A prepared request avoids .netrc and task cookies while retaining proxy and CA settings.
        with requests.Session() as session:
            url = f'https://{host}/'
            req = requests.Request('GET', url).prepare()
            settings = session.merge_environment_settings(url, {}, True, True, None)
            with session.send(req, allow_redirects=False, timeout=(4, 5), **settings) as response:
                status = response.status_code
        detail = f'运行服务的设备已连接 {host}（HTTP {status}）。'
        detail += '平台未接受本次请求。' if status >= 400 else '仅检查首页连接，不代表作品可下载或已登录。'
        return {'success': True, 'detail': detail}
    except requests.RequestException as exc:
        info = classify_probe_exception(exc)
        return {'success': False, 'error': info['title'] + '。' + ' '.join(info['steps'])}
    finally:
        _network_check_lock.release()


@app.get('/api/platform-status')
def platform_status():
    from fetchers.browser_runtime import browser_capability
    ttl_hours = max(1, min(168, int(os.getenv('STREAMDOCK_PLATFORM_STATUS_TTL_HOURS', '24'))))
    def fresh(value: object) -> bool:
        try:
            timestamp = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
            return 0 <= (datetime.now(timezone.utc) - timestamp).total_seconds() <= ttl_hours * 3600
        except (TypeError, ValueError):
            return False
    registered = {'douyin', 'kuaishou', 'bilibili', 'xiaohongshu', 'weibo', 'channels', 'youtube', 'tiktok', 'twitter_x'}
    latest: dict[str, dict[str, object]] = {}
    latest_probe: dict[str, dict[str, object]] = {}
    diagnostics = [task.result or {} for task in task_store.list(TaskKind.DIAGNOSTIC)]
    for run in diagnostics:
        for result in reversed(run.get('results') or []):
            platform = str(result.get('platform') or '')
            if platform and platform not in latest_probe:
                latest_probe[platform] = {'lastProbeStatus': ('success' if result.get('success') else 'failed') if fresh(result.get('checkedAt')) else 'stale',
                                          'lastProbeAt': result.get('checkedAt'),
                                          'lastResourceStatus': result.get('resourceStatus'),
                                          'lastFullDownloadValidated': result.get('downloadValidated') if fresh(result.get('checkedAt')) else None,
                                          'lastFullDownloadAt': result.get('checkedAt') if result.get('downloadValidated') is not None else None}
    for task in task_store.list(TaskKind.MEDIA):
        result = task.result or {}
        platform = str(result.get('platform') or task.payload.get('platform') or '').strip()
        if not platform or platform in latest:
            continue
        latest[platform] = {
            'lastStatus': task.status.value,
            'lastCheckedAt': task.updated_at,
            'validationPassed': bool((result.get('validation') or {}).get('valid')),
        }
    rows = []
    browser = browser_capability()
    auth_rows = {item['platform']: item for item in auth_store.list_public()}
    for platform in sorted(registered):
        recent = latest.get(platform)
        rows.append({
            'platform': platform,
            'registered': True,
            'runtimeStatus': (
                'verified' if recent and recent['lastStatus'] == 'completed' and recent['validationPassed'] and fresh(recent['lastCheckedAt'])
                else 'unverified'
            ),
            'browserStatus': browser['status'],
            'authStatus': auth_rows.get(platform, {}).get('verificationStatus', 'not_configured'),
            **latest_probe.get(platform, {}),
            **(recent or {}),
        })
    return JSONResponse({'success': True, 'platforms': rows})


@app.get('/', response_class=HTMLResponse)
def home(request: Request):
    return templates.TemplateResponse(
        request=request,
        name='home.html',
        context={
            'request': request,
            'title': 'StreamDock · 多平台媒体解析工具',
            'active_nav': 'home',
        },
    )


@app.get('/use', response_class=HTMLResponse)
def use_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name='use.html',
        context={
            'request': request,
            'title': 'StreamDock · 在线使用',
            'active_nav': 'use',
            'server_mode': deployment_security().server,
        },
    )


@app.get('/platforms', response_class=HTMLResponse)
def platforms_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name='platforms.html',
        context={
            'request': request,
            'title': 'StreamDock · 支持平台',
            'active_nav': 'platforms',
        },
    )


@app.get('/about', response_class=HTMLResponse)
def about_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name='about.html',
        context={
            'request': request,
            'title': 'StreamDock · 产品介绍',
            'active_nav': '',
        },
    )


@app.get('/updates', response_class=HTMLResponse)
def updates_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name='updates.html',
        context={
            'request': request,
            'title': 'StreamDock · 更新日志',
            'active_nav': 'updates',
        },
    )


@app.get('/convert', response_class=HTMLResponse)
def convert_page(request: Request):
    security = deployment_security()
    return templates.TemplateResponse(
        request=request,
        name='convert.html',
        context={
            'request': request,
            'title': 'StreamDock · 文件转换',
            'active_nav': 'convert',
            'deployment_mode': security.mode,
            'default_output_path': str(security.output_root) if security.server and security.output_root else '~/Downloads/StreamDock',
        },
    )


@app.get('/pdf', response_class=HTMLResponse)
def pdf_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name='pdf.html',
        context={
            'request': request,
            'title': 'StreamDock · PDF 智能解析',
            'active_nav': 'pdf',
        },
    )


@app.get('/subtitles', response_class=HTMLResponse)
def subtitles_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name='subtitles.html',
        context={'request': request, 'title': 'StreamDock · 字幕工作台', 'active_nav': 'subtitles'},
    )


@app.get('/web-archive', response_class=HTMLResponse)
def web_archive_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name='web-archive.html',
        context={'request': request, 'title': 'StreamDock · 网页存档', 'active_nav': 'web-archive'},
    )


def decode_subtitle_bytes(content: bytes) -> str:
    if len(content) > MAX_SUBTITLE_FILE_BYTES:
        raise ValueError('字幕文件不能超过 5MB')
    encodings = ('utf-16',) if content.startswith((b'\xff\xfe', b'\xfe\xff')) else ('utf-8-sig', 'gb18030')
    for encoding in encodings:
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError('字幕文件编码无法识别，请转换为 UTF-8 后重试')


@app.post('/api/subtitles/import')
async def subtitle_import(file: UploadFile = File(...)):
    filename = Path(file.filename or 'subtitle.srt').name
    try:
        normalize_subtitle_format(filename)
        content = await file.read(MAX_SUBTITLE_FILE_BYTES + 1)
        document = parse_subtitles(decode_subtitle_bytes(content), filename=filename)
    except ValueError as exc:
        return JSONResponse({'success': False, 'error': str(exc)}, status_code=400)
    return JSONResponse({'success': True, 'document': document.to_dict()})


@app.post('/api/subtitles/parse')
def subtitle_parse_text(payload: SubtitleTextRequest):
    try:
        document = parse_subtitles(payload.text, filename=Path(payload.filename).name, format=payload.format)
    except ValueError as exc:
        return JSONResponse({'success': False, 'error': str(exc)}, status_code=400)
    return JSONResponse({'success': True, 'document': document.to_dict()})


@app.post('/api/subtitles/export')
def subtitle_export(payload: SubtitleExportRequest):
    try:
        target_format = normalize_subtitle_format(f'subtitle.{payload.format}', payload.format)
        content = export_subtitles([cue.model_dump() for cue in payload.cues], target_format)
    except (OverflowError, TypeError, ValueError) as exc:
        return JSONResponse({'success': False, 'error': str(exc)}, status_code=400)
    safe_name = re.sub(r'[^\w\-.\u4e00-\u9fff]+', '_', Path(payload.filename).stem).strip('._') or 'subtitle'
    download_name = f'{safe_name}.{target_format}'
    ascii_name = re.sub(r'[^A-Za-z0-9_.-]+', '_', download_name).strip('._') or f'subtitle.{target_format}'
    media_type = 'text/vtt' if target_format == 'vtt' else 'text/plain'
    headers = {'Content-Disposition': f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(download_name, safe='')}"}
    return Response(content.encode('utf-8'), media_type=f'{media_type}; charset=utf-8', headers=headers)


@app.post('/api/subtitles/simplify')
def subtitle_simplify(payload: SubtitleExportRequest):
    try:
        from subtitles.service import validate_cues
        cues = validate_cues([cue.model_dump() for cue in payload.cues])
        rows = [{'start': cue.start, 'end': cue.end, 'text': to_simplified(cue.text)} for cue in cues]
    except (OverflowError, TypeError, ValueError) as exc:
        return JSONResponse({'success': False, 'error': str(exc)}, status_code=400)
    return JSONResponse({'success': True, 'cues': rows})


_asset_lock = Lock()


@app.post('/api/media/tasks/{task_id}/cover/retry')
def retry_media_cover(task_id: str):
    from deployment_security import enforce_server_output_root
    from fetchers.cover_retry import save_cover

    if not _asset_lock.acquire(blocking=False):
        return JSONResponse({'success': False, 'error': '正在处理附件，请稍后重试。'}, status_code=409)
    try:
        task = task_store.get(task_id)
        result = (task.result or {}) if task else {}
        if (not task or task.kind != TaskKind.MEDIA or task.status != TaskStatus.COMPLETED
                or not result.get('downloadCompleted') or not result.get('coverFailed')
                or (result.get('assets') or {}).get('cover')
                or (result.get('subtitleJob') or {}).get('status') in ('pending', 'running')):
            return JSONResponse({'success': False, 'error': '任务不存在、附件处理中或无需补存封面。'}, status_code=409)
        output = Path(result.get('outputPath') or '').expanduser()
        if not output.is_file() or output.is_symlink():
            return JSONResponse({'success': False, 'error': '原文件已移动或清理。'}, status_code=404)
        folder = enforce_server_output_root(output.resolve().parent)
        url = result.get('coverUrl') or ''
        cover = save_cover(url, folder, media_cover_headers(url))
        try:
            updated = task_store.patch_result(task_id, {
                'assets': {**(result.get('assets') or {}), 'cover': str(cover)}, 'coverFailed': False})
            if not updated:
                raise RuntimeError('任务已删除')
        except Exception:
            cover.unlink(missing_ok=True)
            raise
        return {'success': True}
    except (ValueError, OSError, RuntimeError, requests.RequestException) as exc:
        info = classify_error(str(exc))
        message = info['message'] if info['code'] != 'unknown_error' else '未能补存封面，请检查网络和输出目录，或重新识别作品。'
        return JSONResponse({'success': False, 'error': message}, status_code=400)
    finally:
        _asset_lock.release()


@app.post('/api/media/tasks/{task_id}/subtitles/regenerate')
def regenerate_media_subtitles(task_id: str, payload: SubtitleRegenerateRequest):
    if not _asset_lock.acquire(blocking=False):
        return JSONResponse({'success': False, 'error': '正在处理附件，请稍后重试。'}, status_code=409)
    try:
        return _submit_subtitle_retry(task_id, payload)
    finally:
        _asset_lock.release()


def _submit_subtitle_retry(task_id: str, payload: SubtitleRegenerateRequest):
    task = task_store.get(task_id)
    if task is None or task.kind != TaskKind.MEDIA or task.status != TaskStatus.COMPLETED:
        return JSONResponse({'success': False, 'error': '已完成的视频任务不存在'}, status_code=404)
    result = dict(task.result or {})
    output = Path(str(result.get('outputPath') or '')).expanduser().resolve()
    validation = result.get('validation') if isinstance(result.get('validation'), dict) else {}
    if not output.is_file() or str((validation or {}).get('kind') or '') != 'video':
        return JSONResponse({'success': False, 'error': '只有已完成的视频文件可以生成字幕'}, status_code=400)
    current_job = result.get('subtitleJob') if isinstance(result.get('subtitleJob'), dict) else {}
    if str((current_job or {}).get('status') or '') in {'pending', 'running'}:
        return JSONResponse({'success': False, 'error': '字幕任务正在执行，请勿重复提交'}, status_code=409)
    job = {
        'status': 'pending',
        'message': '视频已可用，字幕等待后台识别',
        'strategy': payload.strategy,
        'language': payload.language,
    }
    task_store.patch_result(task_id, {'subtitleJob': job}, logs=[*task.logs, '已单独提交字幕生成任务'])
    accepted = subtitle_queue.submit(task_id, {
        'inputPath': str(output),
        'strategy': payload.strategy,
        'language': payload.language,
        'title': result.get('title'),
        'platform': result.get('platform'),
        'sourceUrl': task.payload.get('link'),
        'validation': validation,
    })
    if not accepted:
        task_store.patch_result(task_id, {'subtitleJob': {**job, 'status': 'failed', 'message': '字幕任务提交失败'}})
        return JSONResponse({'success': False, 'error': '字幕任务提交失败'}, status_code=409)
    return JSONResponse({'success': True, 'taskId': task_id, 'subtitleJob': job}, status_code=202)


@app.post('/api/media/tasks/{task_id}/subtitles/save')
def save_media_subtitle_version(task_id: str, payload: TaskSubtitleSaveRequest):
    task = task_store.get(task_id)
    if task is None or task.kind != TaskKind.MEDIA or task.status != TaskStatus.COMPLETED:
        return JSONResponse({'success': False, 'error': '已完成的视频任务不存在'}, status_code=404)
    result = dict(task.result or {})
    output = Path(str(result.get('outputPath') or '')).expanduser().resolve()
    if not output.is_file():
        return JSONResponse({'success': False, 'error': '来源视频文件不存在'}, status_code=404)
    try:
        target_format = normalize_subtitle_format(f'subtitle.{payload.format}', payload.format)
        content = export_subtitles([cue.model_dump() for cue in payload.cues], target_format)
    except (OverflowError, TypeError, ValueError) as exc:
        return JSONResponse({'success': False, 'error': str(exc)}, status_code=400)
    target = available_output_path(output.parent, f'{output.stem}_subtitle_edited', target_format)
    target.write_text(content, encoding='utf-8')
    assets = dict(result.get('assets') or {})
    subtitles = list(dict.fromkeys([*(str(item) for item in assets.get('subtitles') or [] if item), str(target)]))
    details = [*(item for item in assets.get('subtitleDetails') or [] if isinstance(item, dict)), {
        'path': str(target), 'source': 'manual-edit', 'quality': 'reviewed',
        'label': f'人工修订版（来源：{Path(payload.sourcePath).name if payload.sourcePath else "字幕工作台"}）',
    }]
    task_store.patch_result(task_id, {
        'assets': {**assets, 'subtitles': subtitles, 'subtitleDetails': details},
        'subtitleCount': len(subtitles),
    }, logs=[*task.logs, f'字幕修订版已保存：{target.name}'])
    return JSONResponse({'success': True, 'path': str(target), 'version': len(subtitles)})


def select_output_directory_with_system_dialog() -> tuple[bool, str | None, str | None]:
    if sys.platform != 'darwin':
        return False, None, '当前仅支持在 macOS 本地弹出目录选择窗口'

    script = (
        'set selectedFolder to choose folder with prompt "选择 StreamDock 保存目录"\n'
        'return POSIX path of selectedFolder'
    )
    try:
        completed = subprocess.run(
            ['osascript', '-e', script],
            text=True,
            capture_output=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        return False, None, '目录选择超时，请重新点击选择目录'
    except OSError as exc:
        return False, None, f'无法打开系统目录选择窗口：{exc}'

    selected_path = completed.stdout.strip()
    if completed.returncode != 0 or not selected_path:
        return False, None, '已取消目录选择'
    return True, selected_path.rstrip('/'), None


@app.post('/api/select-output-dir')
def select_output_dir():
    success, selected_path, error = select_output_directory_with_system_dialog()
    return JSONResponse(
        {
            'success': success,
            'path': selected_path,
            'error': error,
        }
    )


@app.get('/api/convert/capabilities')
def convert_capabilities():
    capabilities = [cap.to_dict() for cap in list_capabilities()]
    return JSONResponse({'success': True, 'release': release_status(), 'capabilities': capabilities})


@app.get('/api/convert/release-status')
def convert_release_status():
    return JSONResponse({'success': True, 'release': release_status()})


@app.post('/api/convert/probe')
async def convert_probe(file: UploadFile = File(...)):
    filename = file.filename or 'input'
    declared_source = infer_input_format(filename)
    with tempfile.TemporaryDirectory(prefix='streamdock_probe_') as tmp_dir:
        input_path = Path(tmp_dir) / Path(filename).name
        try:
            await save_upload_with_limits(file, input_path)
        finally:
            await file.close()
        valid, detected_source = validate_declared_format(input_path, declared_source)
    if not valid:
        return JSONResponse(
            {
                'success': False,
                'error': f'文件内容与扩展名不一致：扩展名为 {declared_source.upper()}，内容识别为 {(detected_source or "未知").upper()}',
                'filename': filename,
                'source': declared_source,
                'detectedSource': detected_source,
                'options': [],
                'supported': False,
            },
            status_code=400,
        )
    source = declared_source
    options = [cap.to_dict() for cap in targets_for_source(source)]
    return JSONResponse(
        {
            'success': True,
            'filename': filename,
            'source': source,
            'detectedSource': detected_source,
            'options': options,
            'supported': bool(options),
        }
    )


@app.post('/api/convert/batch-probe')
async def convert_batch_probe(files: list[UploadFile] = File(...)):
    if len(files) > MAX_CONVERT_BATCH_FILES:
        for file in files:
            await file.close()
        raise HTTPException(status_code=413, detail=f'批量转换一次最多选择 {MAX_CONVERT_BATCH_FILES} 个文件')
    filenames = [file.filename or 'input' for file in files]
    if not filenames:
        return JSONResponse({'success': False, 'error': '请先选择至少一个文件', 'files': []})
    response_files: list[dict[str, object]] = []
    total_bytes = 0
    with tempfile.TemporaryDirectory(prefix='streamdock_batch_probe_') as tmp_dir:
        tmp_path = Path(tmp_dir)
        for index, (upload, name) in enumerate(zip(files, filenames)):
            declared = infer_input_format(name)
            input_path = tmp_path / f'{index}_{Path(name).name}'
            try:
                written = await save_upload_with_limits(
                    upload,
                    input_path,
                    current_total_bytes=total_bytes,
                    max_total_bytes=MAX_CONVERT_BATCH_TOTAL_BYTES,
                )
            finally:
                await upload.close()
            total_bytes += written
            valid, detected = validate_declared_format(input_path, declared)
            response_files.append({'filename': Path(name).name, 'source': declared, 'detectedSource': detected, 'valid': valid})

    invalid_files = [item for item in response_files if not item['valid']]
    if invalid_files:
        names = '、'.join(str(item['filename']) for item in invalid_files)
        return JSONResponse({'success': False, 'error': f'以下文件内容与扩展名不一致：{names}', 'files': response_files}, status_code=400)

    sources = sorted({str(item['source']) for item in response_files})
    if len(sources) != 1:
        return JSONResponse(
            {
                'success': False,
                'error': '批量转换第一版要求所有文件使用同一种输入格式',
                'files': response_files,
            }
        )

    source = sources[0]
    options = [cap.to_dict() for cap in targets_for_source(source)]
    return JSONResponse(
        {
            'success': True,
            'fileCount': len(filenames),
            'source': source,
            'files': response_files,
            'options': options,
            'supported': bool(options),
        }
    )


@app.post('/api/convert/run')
async def convert_run(
    file: UploadFile = File(...),
    outputType: str = Form(...),
    outputPath: str = Form(...),
    inputType: str | None = Form(None),
    namingStrategy: str = Form('append'),
    imageQuality: int = Form(90),
    audioBitrateKbps: int = Form(192),
    audioSampleRate: int = Form(0),
    videoMaxWidth: int = Form(0),
    videoFrameRate: int = Form(0),
    videoBitrateKbps: int = Form(0),
    videoCrf: int = Form(22),
    hardwareAcceleration: str = Form('software'),
    archivePassword: str = Form(''),
):
    filename = file.filename or 'input'
    source = inputType or infer_input_format(filename)
    target = outputType
    media_options = _normalized_media_options(audioBitrateKbps, audioSampleRate, videoMaxWidth, videoFrameRate, videoBitrateKbps, videoCrf, hardwareAcceleration)
    archive_options = {'password': archivePassword} if archivePassword else {}
    manifest: dict | None = None
    capability = find_capability(source, target)
    if capability is None:
        await file.close()
        return JSONResponse({'success': False, 'error': f'暂不支持 {source.upper()} → {target.upper()} 转换路径', 'logs': []})
    comparison: dict | None = None
    with tempfile.TemporaryDirectory(prefix='streamdock_convert_') as tmp_dir:
        input_path = Path(tmp_dir) / Path(filename).name
        try:
            await save_upload_with_limits(file, input_path)
        finally:
            await file.close()
        valid, detected = validate_declared_format(input_path, source)
        if not valid:
            return JSONResponse(
                {'success': False, 'errorInfo': classify_error('文件内容与输入格式不一致'),
                 'error': f'文件内容与输入格式不一致：声明为 {source.upper()}，内容识别为 {(detected or "未知").upper()}', 'logs': []},
                status_code=400,
            )
        task = task_store.create(
            TaskKind.CONVERT,
            f'{Path(filename).name} → {normalize_format(target).upper()}',
            {'filename': Path(filename).name, 'source': source, 'target': target, 'outputPath': outputPath, 'namingStrategy': namingStrategy, 'imageQuality': max(1, min(100, imageQuality)), 'mediaOptions': media_options, 'archiveEncrypted': bool(archivePassword)},
        )
        _retain_convert_input(task.id, filename, input_path)
        task_store.update(task.id, status=TaskStatus.RUNNING, logs=['正在转换文件'], stage='转换中', progress=15)
        result = await asyncio.to_thread(
            convert_file_with_timeout,
            input_path,
            filename,
            source,
            target,
            task_output_dir(task.id),
            timeout_seconds=CONVERT_TIMEOUT_SECONDS,
            naming_strategy=namingStrategy,
            image_quality=imageQuality,
            media_options=media_options,
            archive_options=archive_options,
        )
        if result.success and result.output_path:
            comparison = build_conversion_comparison(source, target, input_path, result.output_path)
            try:
                manifest = seal_artifact(task.id, result.output_path)
                published = publish_artifact(
                    result.output_path,
                    Path(outputPath).expanduser(),
                    result.output_path.name,
                    collision_strategy=namingStrategy,
                )
                result.output_path = published
            except Exception as exc:
                result.success = False
                result.error = f'发布转换结果失败：{exc}'
                result.output_path = None
    body = result.to_dict()
    if result.success and result.output_path and manifest is not None:
        body['artifact'] = artifact_summary(manifest)
    if comparison is not None:
        body['comparison'] = comparison
    if not result.success:
        body['errorInfo'] = contextual(guidance(classify_error(result.error), 'convert', task.id), source=source, target=target)
    body['capability'] = capability.to_dict()
    task_store.update(
        task.id,
        status=TaskStatus.COMPLETED if result.success else TaskStatus.FAILED,
        logs=list(result.logs),
        result=body,
        error=result.error,
        stage='已完成' if result.success else '失败',
        progress=100 if result.success else None,
    )
    body['task'] = task_store.get(task.id).to_dict() if task_store.get(task.id) else None
    return JSONResponse(body)


@app.post('/api/convert/folder-run')
async def convert_folder_run(
    files: list[UploadFile] = File(...),
    relativePaths: str = Form(...),
    directoryPaths: str = Form('[]'),
    folderName: str = Form('folder'),
    outputType: str = Form(...),
    outputPath: str = Form(...),
    namingStrategy: str = Form('append'),
):
    """Pack a browser-selected directory while preserving its relative tree."""
    capability = find_capability('folder', outputType)
    if capability is None:
        for upload in files:
            await upload.close()
        return JSONResponse({'success': False, 'error': f'暂不支持 FOLDER → {normalize_format(outputType).upper()} 转换路径'}, status_code=400)
    try:
        relative_paths = json.loads(relativePaths)
        directory_paths = json.loads(directoryPaths)
    except json.JSONDecodeError:
        relative_paths, directory_paths = [], []
    if not isinstance(relative_paths, list) or not isinstance(directory_paths, list) or len(relative_paths) != len(files):
        for upload in files:
            await upload.close()
        return JSONResponse({'success': False, 'error': '文件夹成员路径与上传文件不匹配'}, status_code=400)
    if len(files) > 2000:
        for upload in files:
            await upload.close()
        raise HTTPException(status_code=413, detail='单个文件夹最多包含 2000 个文件')

    def safe_relative(raw: object) -> Path:
        value = str(raw or '').replace('\\', '/').strip('/')
        candidate = PurePosixPath(value)
        if not value or candidate.is_absolute() or any(part in {'', '.', '..'} for part in candidate.parts):
            raise ValueError(f'文件夹包含非法成员路径：{raw}')
        return Path(*candidate.parts)

    safe_folder_name = re.sub(r'[^\w\-.一-鿿]+', '_', Path(folderName).name).strip('._') or 'folder'
    task = task_store.create(
        TaskKind.CONVERT,
        f'{safe_folder_name} → {normalize_format(outputType).upper()}',
        {'filename': safe_folder_name, 'source': 'folder', 'target': normalize_format(outputType), 'outputPath': outputPath,
         'namingStrategy': namingStrategy, 'fileCount': len(files), 'directoryCount': len(directory_paths)},
    )
    task_store.update(task.id, status=TaskStatus.RUNNING, logs=['正在重建文件夹目录树'], stage='打包中', progress=10)
    manifest: dict | None = None
    with tempfile.TemporaryDirectory(prefix='streamdock_folder_convert_') as tmp_dir:
        source_root = Path(tmp_dir) / safe_folder_name
        source_root.mkdir(parents=True, exist_ok=True)
        try:
            for raw_directory in directory_paths if isinstance(directory_paths, list) else []:
                (source_root / safe_relative(raw_directory)).mkdir(parents=True, exist_ok=True)
            total_bytes = 0
            for upload, raw_relative in zip(files, relative_paths):
                target_path = source_root / safe_relative(raw_relative)
                target_path.parent.mkdir(parents=True, exist_ok=True)
                try:
                    written = await save_upload_with_limits(
                        upload, target_path, current_total_bytes=total_bytes,
                        max_total_bytes=MAX_CONVERT_BATCH_TOTAL_BYTES,
                    )
                finally:
                    await upload.close()
                total_bytes += written
        except (HTTPException, ValueError) as exc:
            for upload in files:
                await upload.close()
            task_store.update(task.id, status=TaskStatus.FAILED, error=str(getattr(exc, 'detail', exc)), stage='失败')
            if isinstance(exc, HTTPException):
                raise
            return JSONResponse({'success': False, 'error': str(exc), 'task': task_store.get(task.id).to_dict()}, status_code=400)

        result = await asyncio.to_thread(
            convert_file_with_timeout,
            source_root,
            safe_folder_name,
            'folder',
            outputType,
            task_output_dir(task.id),
            timeout_seconds=CONVERT_TIMEOUT_SECONDS,
            naming_strategy=namingStrategy,
        )
        if result.success and result.output_path:
            try:
                manifest = seal_artifact(task.id, result.output_path)
                result.output_path = publish_artifact(
                    result.output_path, Path(outputPath).expanduser(), result.output_path.name,
                    collision_strategy=namingStrategy,
                )
            except Exception as exc:
                result.success = False
                result.error = f'发布打包结果失败：{exc}'
                result.output_path = None
    body = result.to_dict()
    if result.success and result.output_path and manifest is not None:
        body['artifact'] = artifact_summary(manifest)
    body['capability'] = capability.to_dict()
    task_store.update(
        task.id,
        status=TaskStatus.COMPLETED if result.success else TaskStatus.FAILED,
        logs=list(result.logs), result=body, error=result.error,
        stage='已完成' if result.success else '失败', progress=100 if result.success else None,
    )
    body['task'] = task_store.get(task.id).to_dict()
    return JSONResponse(body)


@app.post('/api/convert/batch-run')
async def convert_batch_run(
    files: list[UploadFile] = File(...),
    outputType: str = Form(...),
    outputPath: str = Form(...),
    inputType: str | None = Form(None),
    namingStrategy: str = Form('append'),
    imageQuality: int = Form(90),
    audioBitrateKbps: int = Form(192),
    audioSampleRate: int = Form(0),
    videoMaxWidth: int = Form(0),
    videoFrameRate: int = Form(0),
    videoBitrateKbps: int = Form(0),
    videoCrf: int = Form(22),
    hardwareAcceleration: str = Form('software'),
    archivePassword: str = Form(''),
):
    filenames = [file.filename or 'input' for file in files]
    if len(files) > MAX_CONVERT_BATCH_FILES:
        for file in files:
            await file.close()
        raise HTTPException(status_code=413, detail=f'批量转换一次最多选择 {MAX_CONVERT_BATCH_FILES} 个文件')
    validation = validate_batch_route(filenames, outputType, input_type=inputType)
    if not validation.success:
        for file in files:
            await file.close()
        return JSONResponse(validation.to_dict())
    if validation.capability and validation.capability.level == ConversionLevel.VENDOR:
        for file in files:
            await file.close()
        return JSONResponse(
            {
                **validation.to_dict(),
                'success': False,
                'error': '该批量转换属于推荐厂商能力，不执行本地转换',
                'vendorRecommendations': list(validation.capability.vendors),
            }
        )

    target = normalize_format(outputType)
    media_options = _normalized_media_options(audioBitrateKbps, audioSampleRate, videoMaxWidth, videoFrameRate, videoBitrateKbps, videoCrf, hardwareAcceleration)
    archive_options = {'password': archivePassword} if archivePassword else {}
    try:
        output_dir = enforce_server_output_root(Path(outputPath))
    except RuntimeError as exc:
        return JSONResponse({'success': False, 'error': str(exc)}, status_code=400)
    batch_id = uuid4().hex
    tasks = []
    comparisons: dict[str, dict] = {}
    with tempfile.TemporaryDirectory(prefix='streamdock_batch_convert_') as tmp_dir:
        tmp_path = Path(tmp_dir)
        batch_inputs: list[BatchInput] = []
        source_inputs = make_batch_inputs(filenames, input_type=inputType)
        total_bytes = 0
        try:
            for upload, source_input in zip(files, source_inputs):
                safe_name = Path(source_input.filename).name
                if re.search(r'\.part\d+\.rar$', safe_name, re.I):
                    input_path = tmp_path / 'split-archive' / safe_name
                    input_path.parent.mkdir(parents=True, exist_ok=True)
                else:
                    input_path = tmp_path / f'{len(batch_inputs):04d}_{safe_name}'
                try:
                    written = await save_upload_with_limits(
                        upload,
                        input_path,
                        current_total_bytes=total_bytes,
                        max_total_bytes=MAX_CONVERT_BATCH_TOTAL_BYTES,
                    )
                finally:
                    await upload.close()
                total_bytes += written
                batch_inputs.append(BatchInput(filename=safe_name, source=source_input.source, input_path=input_path))
        except HTTPException:
            for upload in files:
                await upload.close()
            raise

        try:
            batch_inputs = list(collapse_split_archive_inputs(batch_inputs))
        except RuntimeError as exc:
            return JSONResponse({'success': False, 'error': str(exc), 'tasks': []}, status_code=400)

        for batch_index, item in enumerate(batch_inputs):
            valid, detected = validate_declared_format(item.input_path, item.source)
            if not valid:
                return JSONResponse(
                    {
                        'success': False,
                        'error': f'{item.filename} 的内容与声明格式 {item.source.upper()} 不一致，内容识别为 {(detected or "未知").upper()}',
                        'tasks': [],
                    },
                    status_code=400,
                )

        for batch_index, item in enumerate(batch_inputs):
            task = task_store.create(
                TaskKind.CONVERT,
                f'{item.filename} → {target.upper()}',
                {'filename': item.filename, 'source': item.source, 'target': target, 'outputPath': str(output_dir), 'namingStrategy': namingStrategy, 'imageQuality': max(1, min(100, imageQuality)), 'mediaOptions': media_options, 'archiveEncrypted': bool(archivePassword), 'batchId': batch_id, 'batchIndex': batch_index, 'batchSize': len(batch_inputs)},
            )
            _retain_convert_input(task.id, item.filename, item.input_path)
            task_store.update(task.id, status=TaskStatus.RUNNING, logs=['正在等待批量转换执行'], stage='等待批量转换', progress=5)
            tasks.append(task)

        result = await asyncio.to_thread(
            convert_batch_files,
            batch_inputs,
            target,
            output_dir,
            timeout_seconds=CONVERT_TIMEOUT_SECONDS,
            naming_strategy=namingStrategy,
            image_quality=imageQuality,
            media_options=media_options,
            archive_options=archive_options,
            output_dirs=[task_output_dir(task.id) for task in tasks],
        )
        for task, row, item in zip(tasks, result.get('results', []), batch_inputs):
            if row.get('success') and row.get('outputPath') and item.input_path:
                artifact_output = Path(str(row['outputPath']))
                comparisons[task.id] = build_conversion_comparison(item.source, target, item.input_path, artifact_output)
                try:
                    row['artifact'] = artifact_summary(seal_artifact(task.id, artifact_output))
                    published = publish_artifact(
                        artifact_output,
                        output_dir,
                        artifact_output.name,
                        collision_strategy=namingStrategy,
                    )
                    row['outputPath'] = str(published)
                except Exception as exc:
                    row['success'] = False
                    row['error'] = f'发布转换结果失败：{exc}'

    rows = result.get('results', [])
    success_count = sum(1 for row in rows if row.get('success'))
    result['successCount'] = success_count
    result['failedCount'] = len(rows) - success_count
    result['success'] = success_count == len(rows)

    for task, row, item in zip(tasks, rows, batch_inputs):
        row['taskId'] = task.id
        if not row.get('success'):
            row['errorInfo'] = contextual(classify_error(row.get('error')), source=item.source, target=target)
        if task.id in comparisons:
            row['comparison'] = comparisons[task.id]
        status = TaskStatus.COMPLETED if row.get('success') else TaskStatus.FAILED
        task_store.update(
            task.id,
            status=status,
            logs=list(row.get('logs') or []),
            result=dict(row),
            error=str(row.get('error') or '') or None,
            stage='已完成' if row.get('success') else '失败',
            progress=100 if row.get('success') else None,
        )

    batch_tasks = [stored.to_dict() for task in tasks if (stored := task_store.get(task.id))]
    return JSONResponse(
        {
            **result,
            'batches': summarize_batches(batch_tasks),
            'batchId': batch_id,
            'capability': validation.capability.to_dict() if validation.capability else None,
            'tasks': batch_tasks,
        }
    )


@app.post('/api/convert/select-output-dir')
def convert_select_output_dir():
    success, selected_path, error = select_output_directory_with_system_dialog()
    return JSONResponse({'success': success, 'path': selected_path, 'error': error})


def _completed_convert_output(task_id: str) -> tuple[object, Path]:
    """Resolve a downloadable output strictly from its completed conversion task."""
    task = task_store.get(task_id)
    if task is None or task.kind != TaskKind.CONVERT:
        raise HTTPException(status_code=404, detail='转换任务不存在')
    if task.status != TaskStatus.COMPLETED:
        raise HTTPException(status_code=409, detail='转换任务尚未成功完成，暂时不能下载')
    if not (task.result or {}).get('artifact'):
        raise HTTPException(status_code=404, detail='任务没有可下载的输出文件')
    try:
        output, _ = resolve_artifact(task_id)
    except (FileNotFoundError, ValueError, OSError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=404, detail=f'转换结果已不存在、被替换或已被清理：{exc}') from exc
    return task, output


def _retain_convert_input(task_id: str, filename: str, source: Path) -> Path:
    return retain_input(task_id, filename, source)


def _cleanup_convert_retry_input(task_id: str) -> None:
    input_dir = task_workspace(task_id) / 'input'
    shutil.rmtree(input_dir, ignore_errors=True)


def _cleanup_convert_preview(task_id: str) -> None:
    shutil.rmtree(CONVERT_PREVIEW_ROOT / task_id, ignore_errors=True)


def _media_preview(output: Path, task_id: str) -> Path:
    preview_dir = CONVERT_PREVIEW_ROOT / task_id
    preview_dir.mkdir(parents=True, exist_ok=True)
    preview = preview_dir / 'preview.jpg'
    if preview.is_file() and preview.stat().st_mtime >= output.stat().st_mtime:
        return preview
    ffmpeg = resolve_tool_path('ffmpeg')
    video = subprocess.run(
        [ffmpeg, '-y', '-ss', '0.1', '-i', str(output), '-frames:v', '1', '-vf', 'scale=960:-2', str(preview)],
        capture_output=True,
        timeout=60,
    )
    if video.returncode == 0 and preview.is_file() and preview.stat().st_size:
        return preview
    preview.unlink(missing_ok=True)
    audio = subprocess.run(
        [ffmpeg, '-y', '-i', str(output), '-filter_complex', 'aformat=channel_layouts=mono,showwavespic=s=960x360:colors=0x2f6fed', '-frames:v', '1', str(preview)],
        capture_output=True,
        timeout=60,
    )
    if audio.returncode != 0 or not preview.is_file() or not preview.stat().st_size:
        raise RuntimeError('无法生成音视频预览缩略图')
    return preview


def _download_archive(outputs: list[tuple[str, Path]], filename: str) -> FileResponse:
    """Package task-owned outputs and remove the temporary archive after send."""
    temp_file = tempfile.NamedTemporaryFile(prefix='streamdock_convert_download_', suffix='.zip', delete=False)
    archive_path = Path(temp_file.name)
    temp_file.close()
    try:
        with zipfile.ZipFile(archive_path, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            for task_id, output in outputs:
                # Prefix members so same-named batch results cannot overwrite
                # one another after extraction.
                prefix = Path(f'{task_id}_{output.stem}')
                if output.is_file():
                    archive.write(output, prefix / output.name)
                    continue
                for candidate in output.rglob('*'):
                    if not candidate.is_file() or candidate.is_symlink():
                        continue
                    archive.write(candidate, prefix / candidate.relative_to(output))
    except Exception:
        archive_path.unlink(missing_ok=True)
        raise
    return FileResponse(
        archive_path,
        media_type='application/zip',
        filename=filename,
        background=BackgroundTask(lambda: archive_path.unlink(missing_ok=True)),
    )


@app.get('/api/convert/tasks/{task_id}/download')
def download_convert_task(task_id: str):
    """Download one task output without accepting a server-local path."""
    _, output = _completed_convert_output(task_id)
    if output.is_file():
        return FileResponse(output, filename=output.name)
    return _download_archive([(task_id, output)], f'{output.name}.zip')


@app.get('/api/convert/tasks/download')
def download_convert_tasks(task_id: list[str] = Query(..., alias='taskId')):
    """Package successful, task-owned conversion results for batch download."""
    unique_ids = list(dict.fromkeys(task_id))
    if not unique_ids:
        raise HTTPException(status_code=400, detail='请至少提供一个转换任务 ID')
    outputs = [(item, _completed_convert_output(item)[1]) for item in unique_ids]
    return _download_archive(outputs, 'streamdock-conversion-results.zip')


@app.delete('/api/convert/tasks/{task_id}/result')
def cleanup_convert_task_result(task_id: str):
    """Delete only the output owned by one completed conversion task."""
    task, output = _completed_convert_output(task_id)
    try:
        remove_task_workspace(task_id)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f'清理转换结果失败：{exc}') from exc
    result = dict(task.result or {})
    result.update({'artifact': None, 'outputDeleted': True, 'outputName': output.name})
    updated = task_store.update(
        task_id,
        result=result,
        logs=[*(task.logs or []), f'已清理转换结果：{output.name}'],
    )
    _cleanup_convert_retry_input(task_id)
    _cleanup_convert_preview(task_id)
    return JSONResponse({'success': True, 'task': updated.to_dict() if updated else None})


@app.get('/api/convert/tasks/{task_id}/comparison')
def get_convert_task_comparison(task_id: str):
    task = task_store.get(task_id)
    if task is None or task.kind != TaskKind.CONVERT:
        return JSONResponse({'success': False, 'error': '转换任务不存在'}, status_code=404)
    comparison = (task.result or {}).get('comparison')
    if not isinstance(comparison, dict):
        return JSONResponse({'success': False, 'error': '该任务没有可用的前后对比'}, status_code=404)
    return JSONResponse({'success': True, 'comparison': comparison})


@app.get('/api/convert/tasks/{task_id}/preview')
def get_convert_task_preview(task_id: str):
    _, output = _completed_convert_output(task_id)
    suffix = output.suffix.lower()
    if suffix in {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp', '.tif', '.tiff'}:
        return FileResponse(output)
    if suffix in {'.mp3', '.wav', '.m4a', '.aac', '.flac', '.ogg', '.opus', '.aiff', '.wma', '.amr', '.mp4', '.mov', '.mkv', '.webm', '.avi', '.flv', '.m4v', '.3gp', '.ts'}:
        try:
            return FileResponse(_media_preview(output, task_id), media_type='image/jpeg')
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            return JSONResponse({'success': False, 'error': str(exc)}, status_code=400)
    return JSONResponse({'success': False, 'error': '该结果类型暂不支持可视化预览'}, status_code=400)


@app.get('/api/tasks')
def list_tasks(kind: str | None = None):
    kind_filter: TaskKind | None = None
    if kind:
        try:
            kind_filter = TaskKind(kind)
        except ValueError:
            return JSONResponse({'success': False, 'error': '未知任务类型', 'tasks': []}, status_code=400)
    body: dict[str, object] = {'success': True, 'tasks': [task.to_dict() for task in task_store.list(kind_filter)]}
    body['batches'] = summarize_batches(body['tasks'])
    if kind_filter in {None, TaskKind.MEDIA}:
        body['mediaQueue'] = {'paused': media_queue.is_paused()}
    return JSONResponse(body)


@app.get('/api/tasks/{task_id}')
def get_task(task_id: str):
    task = task_store.get(task_id)
    if task is None:
        return JSONResponse({'success': False, 'error': '任务不存在'}, status_code=404)
    return JSONResponse({'success': True, 'task': task.to_dict()})


@app.delete('/api/tasks/{task_id}')
def cancel_task(task_id: str):
    task = task_store.get(task_id)
    if task is None:
        return JSONResponse({'success': False, 'error': '任务不存在'}, status_code=404)
    if task.status in {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.SKIPPED, TaskStatus.CANCELLED}:
        subtitle_job = (task.result or {}).get('subtitleJob')
        if isinstance(subtitle_job, dict) and subtitle_job.get('status') in {'pending', 'running'}:
            return JSONResponse({'success': False, 'error': '视频已可用，但字幕仍在后台识别；请等待字幕任务结束后再删除记录'}, status_code=409)
        deleted = task_store.delete(task_id)
        if task.kind == TaskKind.CONVERT:
            remove_task_workspace(task_id)
            _cleanup_convert_preview(task_id)
        return JSONResponse({'success': True, 'deleted': True, 'task': deleted.to_dict() if deleted else None})
    if task.kind == TaskKind.DIAGNOSTIC:
        with _diagnostic_lock:
            cancel_event = _diagnostic_cancels.get(task_id)
            future = _diagnostic_futures.get(task_id)
            if task_id in _diagnostic_runs:
                _diagnostic_runs[task_id]['status'] = 'cancelled'
                _diagnostic_runs[task_id]['completedAt'] = datetime.now(timezone.utc).isoformat()
            snapshot = dict(_diagnostic_runs.get(task_id) or {})
        if cancel_event:
            cancel_event.set()
        cancelled_before_start = bool(future and future.cancel())
        if cancelled_before_start:
            with _diagnostic_lock:
                _diagnostic_cancels.pop(task_id, None)
                _diagnostic_futures.pop(task_id, None)
        task_store.update(task_id, status=TaskStatus.CANCELLED, stage='已取消', error='媒体诊断已取消',
                          result=snapshot or None)
        current = task_store.get(task_id)
        return JSONResponse({'success': True, 'task': current.to_dict() if current else None})
    if task.kind == TaskKind.PDF:
        if not pdf_queue.cancel(task_id):
            return JSONResponse({'success': False, 'error': '任务已结束，无需取消'}, status_code=409)
        terminate_pdf_process(task_id)
        current = task_store.get(task_id)
        return JSONResponse({'success': True, 'task': current.to_dict() if current else None})
    if task.kind == TaskKind.WEB_ARCHIVE:
        if not web_archive_queue.cancel(task_id):
            return JSONResponse({'success': False, 'error': '任务已结束，无需取消'}, status_code=409)
        current = task_store.get(task_id)
        return JSONResponse({'success': True, 'task': current.to_dict() if current else None})
    if task.kind != TaskKind.MEDIA:
        return JSONResponse({'success': False, 'error': '当前转换任务已同步执行，无法取消'}, status_code=409)
    if not media_queue.cancel(task_id):
        return JSONResponse({'success': False, 'error': '任务已结束，无需取消'}, status_code=409)
    terminate_media_process(task_id)
    cleanup_task_partials(Path(str(task.payload.get('outputPath') or '')).expanduser(), task_id)
    current = task_store.get(task_id)
    return JSONResponse({'success': True, 'task': current.to_dict() if current else None})


@app.post('/api/tasks/{task_id}/retry')
def retry_task(task_id: str):
    task = task_store.get(task_id)
    if task is None:
        return JSONResponse({'success': False, 'error': '任务不存在'}, status_code=404)
    if task.status not in {TaskStatus.FAILED, TaskStatus.CANCELLED, TaskStatus.SKIPPED}:
        return JSONResponse({'success': False, 'error': '只有失败、取消或跳过的任务可以重新执行'}, status_code=409)
    if task.kind == TaskKind.CONVERT:
        if bool(task.payload.get('archiveEncrypted')):
            return JSONResponse({'success': False, 'error': '为安全起见未保存压缩包密码，请重新选择文件并输入密码'}, status_code=409)
        filename = str(task.payload.get('filename') or 'input')
        input_dir = task_workspace(task.id) / 'input'
        stored_candidates = [p for p in input_dir.iterdir()
                             if p.is_file() and re.fullmatch(r'\d{4}_', p.name[:5])
                             and p.name[5:] == Path(filename).name] if input_dir.is_dir() else []
        stored = stored_candidates[0] if stored_candidates else None
        if stored is None or not stored.is_file():
            return JSONResponse({'success': False, 'error': '原始上传文件已被清理，请重新选择文件后执行'}, status_code=409)
        source, target = str(task.payload.get('source') or ''), str(task.payload.get('target') or '')
        output_dir = Path(str(task.payload.get('outputPath') or '')).expanduser()
        retry = task_store.create(TaskKind.CONVERT, task.title, {**task.payload, 'retryOf': task.id})
        retry_input = _retain_convert_input(retry.id, filename, stored)
        task_store.update(retry.id, status=TaskStatus.RUNNING, logs=['正在重新执行转换'], stage='转换中', progress=15)
        naming_strategy = str(task.payload.get('namingStrategy') or 'append')
        result = convert_file_with_timeout(retry_input, filename, source, target, task_output_dir(retry.id), timeout_seconds=CONVERT_TIMEOUT_SECONDS, naming_strategy=naming_strategy, image_quality=int(task.payload.get('imageQuality') or 90), media_options=dict(task.payload.get('mediaOptions') or {}))
        body = result.to_dict()
        if result.success and result.output_path:
            try:
                body['artifact'] = artifact_summary(seal_artifact(retry.id, result.output_path))
                result.output_path = publish_artifact(result.output_path, output_dir, result.output_path.name, collision_strategy=naming_strategy)
                body['outputPath'] = str(result.output_path)
            except Exception as exc:
                result.success = False
                result.error = f'发布转换结果失败：{exc}'
                result.output_path = None
                body = result.to_dict()
        task_store.update(retry.id, status=TaskStatus.COMPLETED if result.success else TaskStatus.FAILED, logs=result.logs, result=body, error=result.error, stage='已完成' if result.success else '失败', progress=100 if result.success else None)
        return JSONResponse({'success': result.success, 'mode': 'convert-retry', 'task': task_store.get(retry.id).to_dict(), **body})
    if task.kind != TaskKind.MEDIA:
        return JSONResponse({'success': False, 'error': '当前任务类型不支持重新执行'}, status_code=409)
    payload = dict(task.payload)
    for key in ('bilibiliCookie', 'bilibiliCookieFile'):
        if payload.get(key) == '[REDACTED]':
            payload[key] = None
    payload['retryOf'] = task.id
    submitted = media_queue.submit([payload])
    return JSONResponse({'success': True, 'mode': 'reprobe', 'task': submitted[0]})


@app.post('/api/tasks/media/pause')
def pause_media_tasks():
    media_queue.pause()
    return JSONResponse({'success': True, 'paused': True})


@app.post('/api/tasks/media/resume')
def resume_media_tasks():
    media_queue.resume()
    return JSONResponse({'success': True, 'paused': False})


@app.delete('/api/task-actions/clear-finished')
def clear_finished_tasks(kind: str | None = None):
    kind_filter = None
    if kind:
        try:
            kind_filter = TaskKind(kind)
        except ValueError:
            return JSONResponse({'success': False, 'error': '未知任务类型'}, status_code=400)
    finished = {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.SKIPPED, TaskStatus.CANCELLED}
    retry_task_ids = [
        task.id for task in task_store.list(kind_filter)
        if task.kind == TaskKind.CONVERT and task.status in finished
    ]
    deleted = task_store.clear_finished(kind_filter)
    for task_id in retry_task_ids:
        remove_task_workspace(task_id)
        _cleanup_convert_preview(task_id)
    return JSONResponse({'success': True, 'deleted': deleted})


@app.post('/api/open-output-path')
def open_output_path(path: str = Form('')):
    if not path or not path.strip():
        return JSONResponse({'success': False, 'error': '输出目录为空，请先完成提取任务'}, status_code=400)
    target = Path(path).expanduser().resolve()
    if target == Path.cwd():
        return JSONResponse({'success': False, 'error': '输出目录未就绪，请稍后重试'}, status_code=400)
    directory = target if target.is_dir() else target.parent
    if not directory.exists():
        return JSONResponse({'success': False, 'error': '输出目录不存在'}, status_code=404)
    try:
        if sys.platform == 'darwin':
            subprocess.Popen(['open', str(directory)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif sys.platform.startswith('linux'):
            subprocess.Popen(['xdg-open', str(directory)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            return JSONResponse({'success': False, 'error': '当前系统不支持自动打开目录'}, status_code=400)
    except OSError as exc:
        return JSONResponse({'success': False, 'error': f'打开目录失败：{exc}'}, status_code=500)
    return JSONResponse({'success': True, 'path': str(directory)})


@app.post('/api/open-output-file')
def open_output_file(path: str = Form(...)):
    target = Path(path).expanduser().resolve()
    if not target.exists() or not target.is_file():
        return JSONResponse({'success': False, 'error': '输出文件不存在'}, status_code=404)
    try:
        if sys.platform == 'darwin':
            subprocess.Popen(['open', str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif sys.platform.startswith('linux'):
            subprocess.Popen(['xdg-open', str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            return JSONResponse({'success': False, 'error': '当前系统不支持自动打开文件'}, status_code=400)
    except OSError as exc:
        return JSONResponse({'success': False, 'error': f'打开文件失败：{exc}'}, status_code=500)
    return JSONResponse({'success': True, 'path': str(target)})


@app.post('/api/reveal-output-file')
def reveal_output_file(path: str = Form(...)):
    target = Path(path).expanduser().resolve()
    if not target.exists() or not target.is_file():
        return JSONResponse({'success': False, 'error': '输出文件不存在'}, status_code=404)
    try:
        if sys.platform == 'darwin':
            subprocess.Popen(['open', '-R', str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif sys.platform.startswith('linux'):
            subprocess.Popen(['xdg-open', str(target.parent)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            return JSONResponse({'success': False, 'error': '当前系统不支持定位输出文件'}, status_code=400)
    except OSError as exc:
        return JSONResponse({'success': False, 'error': f'定位输出文件失败：{exc}'}, status_code=500)
    return JSONResponse({'success': True, 'path': str(target)})


@app.post('/api/probe')
def probe(payload: ProbeRequest):
    started = monotonic()
    budget_seconds = max(5, min(180, int(os.getenv('STREAMDOCK_MEDIA_PROBE_TIMEOUT_MS', '90000')) / 1000))
    deadline = started + budget_seconds
    try:
        if deployment_security().server and (payload.bilibiliCookie or payload.bilibiliCookieFile):
            raise ValueError('服务器模式请使用平台授权配置，不接受探测请求中的原始 Cookie 或文件路径')
        profile = media_auth_profile(payload.link, payload.authProfileId)
        # Desktop probes also need a killable total budget. A browser abort
        # cannot stop an unbounded synchronous parser running in an API thread.
        from fetchers.probe_worker import probe_with_budget
        remaining_ms = int((deadline - monotonic()) * 1000)
        if remaining_ms <= 0:
            raise MediaProbeError('network_timeout', 'probe_budget', '媒体解析超过总时间预算', retryable=True)
        result = probe_with_budget(
            payload.link, profile, timeout_ms=remaining_ms,
            cookie=payload.bilibiliCookie, cookie_file=payload.bilibiliCookieFile,
        )
    except Exception as exc:
        error_info = classify_probe_exception(exc)
        error_info['platform'] = error_info.get('platform') or platform_for_link(payload.link)
        trace_id = uuid4().hex
        logging.getLogger(__name__).warning(
            'media_probe_failure trace_id=%s code=%s stage=%s causes=%s',
            trace_id, error_info['code'], error_info.get('stage'), error_info.get('causes', []),
        )
        return JSONResponse(
            {
                'success': False,
                'error': error_info['message'],
                'errorCode': error_info['code'],
                'errorInfo': contextual(guidance(error_info, 'media', trace_id), platform=error_info['platform']),
                'traceId': trace_id,
                'platform': error_info.get('platform'),
                'videoStreams': [],
                'audioStreams': [],
            }
        )
    # Resource sampling happens during serialization, after the parser's own
    # auth context has ended. Keep the same scoped profile for that request.
    with use_auth(profile):
        serialized = serialize_probe_result(result, deadline=deadline)
        return JSONResponse(serialized)


@app.post('/api/media/probe')
def media_probe(payload: ProbeRequest):
    """Stable media-module endpoint; /api/probe remains for compatibility."""
    return probe(payload)


@app.get('/api/media/auth')
def list_media_auth():
    return JSONResponse({'success': True, 'profiles': auth_store.list_public()})


@app.put('/api/media/auth/{platform}')
def put_media_auth(platform: str, payload: MediaAuthRequest, request: Request):
    if deployment_security().server and request.url.scheme != 'https':
        return JSONResponse({'success': False, 'error': '服务器导入平台凭据必须使用 HTTPS'}, status_code=403)
    try:
        profile = auth_store.put(platform, payload.cookie, save=payload.save)
    except (ValueError, RuntimeError) as exc:
        return JSONResponse({'success': False, 'error': str(exc)}, status_code=400)
    return JSONResponse({'success': True, 'profile': profile.public()})


@app.post('/api/media/auth/{platform}/import')
async def import_media_auth_file(platform: str, request: Request, file: UploadFile = File(...), save: bool = Form(False)):
    if deployment_security().server and request.url.scheme != 'https':
        return JSONResponse({'success': False, 'error': '服务器导入平台凭据必须使用 HTTPS'}, status_code=403)
    try:
        contents = await file.read(32 * 1024 + 1)
        cookie, scopes = parse_cookie_file(platform, contents, with_scopes=True)
        profile = auth_store.put(platform, cookie, save=save, cookie_scopes=scopes)
    except (ValueError, RuntimeError) as exc:
        return JSONResponse({'success': False, 'error': str(exc)}, status_code=400)
    finally:
        await file.close()
    return JSONResponse({'success': True, 'profile': profile.public()})


@app.delete('/api/media/auth/{platform}')
def delete_media_auth(platform: str):
    try:
        auth_store.delete(platform)
    except ValueError as exc:
        return JSONResponse({'success': False, 'error': str(exc)}, status_code=400)
    return JSONResponse({'success': True})


@app.post('/api/media/auth/{platform}/verify')
def verify_media_auth(platform: str):
    if platform not in PLATFORM_DOMAINS:
        return JSONResponse({'success': False, 'error': '不支持的平台'}, status_code=404)
    profile = auth_store.get(platform)
    if profile is None:
        return JSONResponse({'success': False, 'status': 'not_configured'}, status_code=409)
    if auth_store.verification_recent(platform):
        return JSONResponse({'success': False, 'status': 'rate_limited', 'error': '授权验证每平台每分钟最多一次'},
                            status_code=429, headers={'Retry-After': '60'})
    if platform != 'bilibili':
        auth_store.set_verification(platform, profile.version, 'unknown')
        return JSONResponse({'success': True, 'status': 'unknown', 'profileId': profile.id,
                             'message': '已配置，但该平台尚无可靠的登录态专用验证接口；公开内容解析成功不代表授权有效'})
    try:
        with use_auth(profile):
            response = scoped_request('get', 'https://api.bilibili.com/x/web-interface/nav', timeout=10,
                                      allow_redirects=False)
        response.raise_for_status()
        data = response.json()
        status = 'valid' if data.get('code') == 0 and (data.get('data') or {}).get('isLogin') is True else 'unknown'
        auth_store.set_verification(platform, profile.version, status)
        return JSONResponse({'success': True, 'status': status, 'profileId': profile.id,
                             'message': '已确认登录有效' if status == 'valid' else '未能确认已登录；不能单凭本次结果判定 Cookie 已过期'})
    except Exception:
        auth_store.set_verification(platform, profile.version, 'unknown')
        return JSONResponse({'success': True, 'status': 'unknown', 'profileId': profile.id,
                             'message': '网络或接口检查未完成，不能据此判定授权过期'})


def _run_media_diagnostic(run_id: str, links: list[str], full_download: bool,
                          auth_refs: list[tuple[str, int] | None] | None = None) -> None:
    from fetchers.registry import get_registered_adapters
    from fetchers.pipeline import detect_platform_adapter
    from fetchers.probe_worker import probe_with_budget
    rows: list[dict[str, object]] = []
    with _diagnostic_lock:
        _diagnostic_runs[run_id]['status'] = 'running'
        cancel_event = _diagnostic_cancels[run_id]
    task_store.update(run_id, status=TaskStatus.RUNNING, stage='解析诊断中')
    for index, link in enumerate(links):
        if cancel_event.is_set():
            break
        started = monotonic()
        row: dict[str, object] = {'inputId': hashlib.sha256(link.encode()).hexdigest()[:16]}
        try:
            row['platform'] = detect_platform_adapter(link).platform_name
            reference = auth_refs[index] if auth_refs is not None else None
            profile = (media_auth_profile(link, reference[0], reference[1]) if reference
                       else None if auth_refs is not None else media_auth_profile(link))
            row['authVersion'] = profile.version if profile else None
            result = probe_with_budget(link, profile, cancel_event=cancel_event)
            if cancel_event.is_set():
                break
            row.update(success=True, platform=result.platform,
                       browserRuntime=result.metadata.get('browser_runtime'),
                       strategy=safe_metadata(result.metadata).get('resolve_method') or safe_metadata(result.metadata).get('capture_strategy'))
            adapter = next((a for a in get_registered_adapters() if a.platform_name == result.platform), None)
            request_headers = media_request_headers(result, adapter)
            with use_auth(profile):
                if result.preferred_video:
                    resource = probe_stream_http_info(result.preferred_video.url, headers=request_headers)
                    row['resourceStatus'] = resource.get('resourceStatus', 'unverified')
                    row['sampledSizeBytes'] = resource.get('contentLength')
                    if full_download:
                        from fetchers.diagnostic_download import validate_full_download
                        try:
                            row['downloadValidation'] = validate_full_download(result,
                                user_agent=request_headers['User-Agent'], referer=request_headers['Referer'],
                                cancel_event=cancel_event)
                            row['downloadValidated'] = True
                        except Exception as exc:
                            row['downloadValidated'] = False
                            row['downloadError'] = classify_error(str(exc), fallback='完整文件校验失败')['message']
                else:
                    row['resourceStatus'] = 'not_sampled'
                    if full_download and result.content_type == 'images':
                        from fetchers.diagnostic_download import validate_full_download
                        try:
                            row['downloadValidation'] = validate_full_download(result,
                                user_agent=request_headers['User-Agent'], referer=request_headers['Referer'],
                                cancel_event=cancel_event)
                            row['downloadValidated'] = True
                        except Exception as exc:
                            row['downloadValidated'] = False
                            row['downloadError'] = classify_error(str(exc), fallback='图文集合校验失败')['message']
        except Exception as exc:
            error = classify_probe_exception(exc)
            row.update(success=False, errorCode=error['code'], errorStage=error['stage'],
                       traceId=uuid4().hex, message=error['message'])
            if error.get('causes'):
                row['stageCauses'] = error['causes']
        row['elapsedMs'] = round((monotonic() - started) * 1000)
        row['checkedAt'] = datetime.now(timezone.utc).isoformat()
        rows.append(row)
        with _diagnostic_lock:
            _diagnostic_runs[run_id]['results'] = list(rows)
            snapshot = dict(_diagnostic_runs[run_id])
        if not cancel_event.is_set():
            task_store.update(run_id, result=snapshot, progress=100 * len(rows) / len(links),
                              stage=f'已诊断 {len(rows)}/{len(links)} 条')
    with _diagnostic_lock:
        _diagnostic_runs[run_id]['status'] = 'cancelled' if cancel_event.is_set() else 'completed'
        _diagnostic_runs[run_id]['completedAt'] = datetime.now(timezone.utc).isoformat()
        snapshot = dict(_diagnostic_runs[run_id])
        _diagnostic_futures.pop(run_id, None)
        _diagnostic_cancels.pop(run_id, None)
    task_store.update(run_id, status=TaskStatus.CANCELLED if cancel_event.is_set() else TaskStatus.COMPLETED,
                      stage='已取消' if cancel_event.is_set() else '诊断完成', result=snapshot,
                      progress=100 if not cancel_event.is_set() else None)


@app.post('/api/media/diagnostics')
def create_media_diagnostics(payload: MediaDiagnosticsRequest):
    if payload.fullDownload and len(payload.links) > 2:
        return JSONResponse({'success': False, 'error': '完整下载诊断每次最多 2 条链接'}, status_code=400)
    auth_refs: list[tuple[str, int] | None] = []
    for link in payload.links:
        try:
            profile = media_auth_profile(link)
        except ValueError:
            profile = None
        auth_refs.append((profile.id, profile.version) if profile else None)
    with _diagnostic_lock:
        active = sum(row['status'] in {'queued', 'running'} for row in _diagnostic_runs.values())
        if active >= 4:
            return JSONResponse({'success': False, 'error': '诊断队列已满'}, status_code=429)
        task = task_store.create(TaskKind.DIAGNOSTIC, '媒体解析诊断', {
            'inputIds': [hashlib.sha256(link.encode()).hexdigest()[:16] for link in payload.links],
            'linkCount': len(payload.links), 'fullDownload': payload.fullDownload,
            'authRefs': [{'profileId': ref[0], 'version': ref[1]} if ref else None for ref in auth_refs],
        })
        run_id = task.id
        _diagnostic_cancels[run_id] = Event()
        _diagnostic_runs[run_id] = {'id': run_id, 'status': 'queued', 'createdAt': datetime.now(timezone.utc).isoformat(),
                                    'results': [], 'linkCount': len(payload.links), 'fullDownload': payload.fullDownload,
                                    'buildVersion': os.getenv('STREAMDOCK_BUILD_VERSION', 'unknown'),
                                    'network': {
                                        key: urlparse(value).hostname
                                        for key in ('http_proxy', 'https_proxy')
                                        if (value := network_subprocess_environment().get(key))
                                    }}
        while len(_diagnostic_runs) > 40:
            oldest = next((key for key, value in _diagnostic_runs.items() if value['status'] == 'completed'), None)
            if oldest is None:
                break
            _diagnostic_runs.pop(oldest)
    future = _diagnostic_executor.submit(_run_media_diagnostic, run_id, payload.links, payload.fullDownload, auth_refs)
    with _diagnostic_lock:
        if not future.done():
            _diagnostic_futures[run_id] = future
    return JSONResponse({'success': True, 'diagnostic': {'id': run_id, 'status': 'queued'}}, status_code=202)


@app.get('/api/media/diagnostics/{run_id}')
def get_media_diagnostics(run_id: str):
    with _diagnostic_lock:
        row = _diagnostic_runs.get(run_id)
        snapshot = dict(row) if row else None
    if snapshot is None:
        task = task_store.get(run_id)
        if task is None or task.kind != TaskKind.DIAGNOSTIC:
            return JSONResponse({'success': False, 'error': '诊断任务不存在'}, status_code=404)
        snapshot = dict(task.result or {'id': run_id, 'status': task.status.value,
                                        'results': [], 'linkCount': task.payload.get('linkCount')})
        if task.status in {TaskStatus.FAILED, TaskStatus.CANCELLED} and snapshot.get('status') in {'queued', 'running'}:
            snapshot.update(status=task.status.value, error=task.error)
    return JSONResponse({'success': True, 'diagnostic': snapshot})




@app.get('/api/media/cover-proxy')
def media_cover_proxy(url: str):
    """Proxy remote platform covers so hotlink protections (notably Bilibili) do not break local previews."""
    try:
        remote_url = normalize_remote_image_url(url)
    except ValueError as exc:
        return JSONResponse({'success': False, 'error': str(exc)}, status_code=400)
    try:
        response = requests.get(remote_url, headers=media_cover_headers(remote_url), timeout=15, allow_redirects=True)
        response.raise_for_status()
    except requests.RequestException as exc:
        return JSONResponse({'success': False, 'error': f'封面加载失败：{exc}'}, status_code=502)
    content = response.content[:8 * 1024 * 1024]
    raw_content_type = response.headers.get('content-type', '').split(';', 1)[0].strip().lower()
    content_type = raw_content_type if raw_content_type.startswith('image/') else sniff_image_media_type(content, raw_content_type or 'image/jpeg')
    if not content_type or not content_type.startswith('image/'):
        return JSONResponse({'success': False, 'error': '远端资源不是图片'}, status_code=415)
    if content_type == 'image/svg+xml':
        return JSONResponse({'success': False, 'error': '为避免执行主动内容，SVG 封面不提供同源预览'}, status_code=415)
    headers = {
        'Cache-Control': 'public, max-age=3600',
        'X-Content-Type-Options': 'nosniff',
        'Content-Security-Policy': "default-src 'none'; sandbox",
    }
    return Response(content=content, media_type=content_type, headers=headers)


@app.get('/api/pdf/health')
def pdf_health():
    return JSONResponse({'success': True, **MinerUProvider().health()})


@app.post('/api/media/quality/deep')
async def media_deep_quality(path: str = Form(...)):
    target = Path(path).expanduser().resolve()
    if not target.exists() or not target.is_file():
        return JSONResponse({'success': False, 'error': '视频文件不存在'}, status_code=404)
    try:
        report = await asyncio.to_thread(deep_media_quality, target)
    except RuntimeError as exc:
        return JSONResponse({'success': False, 'error': str(exc)}, status_code=400)
    return JSONResponse({'success': True, 'report': report})


@app.post('/api/pdf/tasks/{task_id}/archive')
def archive_pdf_result(task_id: str):
    task = task_store.get(task_id)
    if task is None or task.kind != TaskKind.PDF or task.status != TaskStatus.COMPLETED:
        return JSONResponse({'success': False, 'error': '已完成的 PDF 任务不存在'}, status_code=404)
    output = Path(str((task.result or {}).get('outputPath') or '')).expanduser().resolve()
    if not output.is_dir():
        return JSONResponse({'success': False, 'error': '解析结果目录不存在'}, status_code=404)
    archive_path = shutil.make_archive(str(output), 'zip', root_dir=str(output))
    return JSONResponse({'success': True, 'path': archive_path})





@app.get('/api/media/tasks/{task_id}/asset')
def get_media_task_asset(task_id: str, path: str):
    task = task_store.get(task_id)
    if task is None or task.kind != TaskKind.MEDIA:
        return JSONResponse({'success': False, 'error': '视频任务不存在'}, status_code=404)
    result = task.result or {}
    assets = result.get('assets') if isinstance(result.get('assets'), dict) else {}
    allowed = []
    output_path = str(result.get('outputPath') or '').strip()
    if output_path:
        allowed.append(Path(output_path).expanduser().resolve())
    cover = str((assets or {}).get('cover') or '').strip()
    if cover:
        allowed.append(Path(cover).expanduser().resolve())
    for subtitle in (assets or {}).get('subtitles') or []:
        if subtitle:
            allowed.append(Path(str(subtitle)).expanduser().resolve())
    for item in (assets or {}).get('subtitleDetails') or []:
        if isinstance(item, dict) and item.get('path'):
            allowed.append(Path(str(item.get('path'))).expanduser().resolve())
    for image in (assets or {}).get('images') or []:
        if image:
            allowed.append(Path(str(image)).expanduser().resolve())

    requested = Path(path).expanduser().resolve()
    if requested not in allowed:
        return JSONResponse({'success': False, 'error': '该资源不属于当前任务'}, status_code=403)
    if not requested.exists() or not requested.is_file():
        return JSONResponse({'success': False, 'error': '资源文件不存在'}, status_code=404)
    allowed_suffixes = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp', '.vtt', '.srt', '.ass', '.ssa', '.txt', '.json', '.mp4', '.mkv', '.mov', '.webm', '.mp3', '.m4a', '.wav', '.flac', '.ogg', '.opus'}
    if requested.suffix.lower() not in allowed_suffixes:
        return JSONResponse({'success': False, 'error': '不支持预览该资源类型'}, status_code=400)
    return FileResponse(requested)


@app.get('/api/pdf/tasks/{task_id}/asset')
def get_pdf_result_asset(task_id: str, path: str):
    task = task_store.get(task_id)
    if task is None or task.kind != TaskKind.PDF or task.status != TaskStatus.COMPLETED:
        return JSONResponse({'success': False, 'error': '已完成的 PDF 任务不存在'}, status_code=404)
    output = Path(str((task.result or {}).get('outputPath') or '')).expanduser().resolve()
    if not output.is_dir():
        return JSONResponse({'success': False, 'error': '解析结果目录不存在'}, status_code=404)

    requested = Path(path)
    image_suffixes = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp', '.tif', '.tiff'}
    if requested.suffix.lower() not in image_suffixes:
        return JSONResponse({'success': False, 'error': '仅允许预览图片资源'}, status_code=400)

    candidates: list[Path] = []
    if not requested.is_absolute():
        candidates.append((output / requested).resolve())
    # Some engines place Markdown in a subdirectory and use image paths relative to it.
    candidates.extend(path.resolve() for path in output.rglob(requested.name))

    for candidate in candidates:
        try:
            candidate.relative_to(output)
        except ValueError:
            continue
        if candidate.is_file() and candidate.suffix.lower() in image_suffixes:
            return FileResponse(candidate)
    return JSONResponse({'success': False, 'error': '图片资源不存在'}, status_code=404)


@app.get('/api/pdf/tasks/{task_id}/content')
def get_pdf_result_content(task_id: str):
    """Return the complete Markdown result instead of the short task-list preview."""
    task = task_store.get(task_id)
    if task is None or task.kind != TaskKind.PDF or task.status != TaskStatus.COMPLETED:
        return JSONResponse({'success': False, 'error': '已完成的 PDF 任务不存在'}, status_code=404)
    output = Path(str((task.result or {}).get('outputPath') or '')).expanduser().resolve()
    if not output.is_dir():
        return JSONResponse({'success': False, 'error': '解析结果目录不存在'}, status_code=404)
    markdown_files = sorted(output.rglob('*.md'), key=lambda path: (-path.stat().st_size, str(path)))
    if not markdown_files:
        return JSONResponse({'success': False, 'error': '没有找到 Markdown 结果'}, status_code=404)

    sections: list[str] = []
    sources: list[str] = []
    for markdown_path in markdown_files:
        content = markdown_path.read_text(encoding='utf-8', errors='replace')
        if len(markdown_files) > 1:
            sections.append(f'# {markdown_path.stem}\n\n{content}')
        else:
            sections.append(content)
        sources.append(str(markdown_path.relative_to(output)))
    markdown = '\n\n'.join(sections)
    headings = [
        {
            'level': len(match.group(1)),
            'title': re.sub(r'\s+#+\s*$', '', match.group(2)).strip(),
            'offset': match.start(),
        }
        for match in re.finditer(r'(?m)^(#{1,6})\s+(.+?)\s*$', markdown)
    ]
    return JSONResponse({
        'success': True,
        'content': markdown,
        'headings': headings,
        'sources': sources,
        'characters': len(markdown),
    })


@app.post('/api/pdf/analyze')
async def pdf_analyze(file: UploadFile = File(...)):
    suffix = Path(file.filename or '').suffix.lower()
    if suffix != '.pdf':
        raise HTTPException(status_code=400, detail='请选择 PDF 文件')
    with tempfile.TemporaryDirectory(prefix='streamdock-pdf-analyze-') as temp_dir:
        input_path = Path(temp_dir) / (Path(file.filename or 'document.pdf').name)
        await save_upload_with_limits(file, input_path)
        try:
            analysis = await asyncio.to_thread(analyze_pdf, input_path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    payload = asdict(analysis)
    payload['recommended_mode'] = analysis.recommended_mode.value
    return JSONResponse({'success': True, 'analysis': payload, 'engine': MinerUProvider().health()})


@app.post('/api/pdf/parse')
async def pdf_parse(
    file: UploadFile = File(...),
    outputPath: str = Form(...),
    mode: str = Form('auto'),
):
    try:
        parse_mode = PdfParseMode(mode)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail='不支持的 PDF 解析模式') from exc
    try:
        output_root = enforce_server_output_root(Path(outputPath))
    except RuntimeError as exc:
        return JSONResponse({'success': False, 'error': str(exc)}, status_code=400)
    prepare_output_directory(output_root)
    safe_name = re.sub(r'[^\w\-.\u4e00-\u9fff]+', '_', Path(file.filename or 'document.pdf').stem).strip('._') or 'document'
    task_token = uuid4().hex[:10]
    result_dir = output_root / f'{safe_name}_parsed_{task_token}'
    input_root = Path.home() / '.streamdock' / 'pdf-inputs'
    input_path = input_root / f'{task_token}_{safe_name}.pdf'
    try:
        await save_upload_with_limits(file, input_path)
        analyze_pdf(input_path)
        task = pdf_queue.submit({
            'filename': file.filename or f'{safe_name}.pdf',
            'inputPath': str(input_path),
            'outputPath': str(result_dir),
            'mode': parse_mode.value,
        })
    except (ValueError, RuntimeError, HTTPException):
        input_path.unlink(missing_ok=True)
        raise
    return JSONResponse({'success': True, 'queued': True, 'task': task})


@app.post('/api/fetch')
def fetch(payload: FetchRequest):
    if deployment_security().server and (payload.bilibiliCookie or payload.bilibiliCookieFile):
        return JSONResponse({'success': False, 'error': '服务器模式请使用平台授权配置'}, status_code=400)
    try:
        profile = media_auth_profile(payload.link, payload.authProfileId)
    except ValueError as exc:
        return JSONResponse({'success': False, 'error': str(exc)}, status_code=400)
    item = payload.model_dump()
    if profile:
        item.update(authProfileId=profile.id, authVersion=profile.version)
    return JSONResponse(run_media_fetch(item))


@app.post('/api/fetch/batch')
def fetch_batch(payload: BatchFetchRequest):
    if deployment_security().server and (payload.bilibiliCookie or payload.bilibiliCookieFile):
        return JSONResponse({'success': False, 'error': '服务器模式请使用平台授权配置'}, status_code=400)
    items = []
    try:
        for link in payload.links:
            if not link.strip():
                continue
            profile_id = None
            if payload.authProfiles:
                from fetchers.pipeline import detect_platform_adapter
                profile_id = payload.authProfiles.get(detect_platform_adapter(link).platform_name)
            profile = media_auth_profile(link, profile_id)
            item = {
            'link': link.strip(),
            'outputPath': payload.outputPath,
            'outputType': payload.outputType,
            'videoQuality': payload.videoQuality,
            'bilibiliCookie': payload.bilibiliCookie,
            'bilibiliCookieFile': payload.bilibiliCookieFile,
            'saveAssets': payload.saveAssets,
            'subtitleStrategy': payload.subtitleStrategy,
            }
            if profile:
                item.update(authProfileId=profile.id, authVersion=profile.version)
            items.append(item)
    except ValueError as exc:
        return JSONResponse({'success': False, 'error': str(exc)}, status_code=400)
    if not items:
        return JSONResponse({'success': False, 'error': '请至少输入一个有效链接', 'tasks': []}, status_code=400)
    batch_id = uuid4().hex
    for index, item in enumerate(items):
        item.update(batchId=batch_id, batchIndex=index, batchSize=len(items))
    tasks = media_queue.submit(items)
    return JSONResponse({'success': True, 'tasks': tasks, 'batchId': batch_id, 'batches': summarize_batches(tasks)})


@app.post('/api/web-archive/extract')
def web_archive_extract(payload: ExtractRequest):
    try:
        task = web_archive_queue.submit({
            'url': payload.url,
            'outputPath': payload.outputPath,
            'cookie': payload.cookie,
        })
        return JSONResponse({'success': True, 'task': task})
    except ValueError as exc:
        return JSONResponse({'success': False, 'error': str(exc)}, status_code=400)


@app.get('/api/web-archive/tasks/{task_id}/asset')
def get_web_archive_asset(task_id: str, path: str):
    task = task_store.get(task_id)
    if task is None or task.kind != TaskKind.WEB_ARCHIVE or task.status != TaskStatus.COMPLETED:
        return JSONResponse({'success': False, 'error': '已完成的网页存档任务不存在'}, status_code=404)
    output_dir = Path(str((task.result or {}).get('outputDir') or '')).expanduser().resolve()
    if not output_dir.is_dir():
        return JSONResponse({'success': False, 'error': '存档结果目录不存在'}, status_code=404)

    requested = Path(path)
    if requested.is_absolute() or '..' in requested.parts:
        return JSONResponse({'success': False, 'error': '非法路径'}, status_code=400)

    target = (output_dir / requested).resolve()
    try:
        target.relative_to(output_dir)
    except ValueError:
        return JSONResponse({'success': False, 'error': '路径超出存档目录'}, status_code=400)

    if not target.is_file():
        return JSONResponse({'success': False, 'error': '文件不存在'}, status_code=404)

    allowed_suffixes = {'.md', '.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg', '.bmp', '.avif'}
    if target.suffix.lower() not in allowed_suffixes:
        return JSONResponse({'success': False, 'error': '仅允许访问 Markdown 和图片文件'}, status_code=400)

    headers = {
        'X-Content-Type-Options': 'nosniff',
        'Content-Security-Policy': "default-src 'none'; sandbox",
    }
    if target.suffix.lower() == '.svg':
        return FileResponse(
            target,
            filename=target.name,
            content_disposition_type='attachment',
            media_type='application/octet-stream',
            headers=headers,
        )
    return FileResponse(target, headers=headers)


if __name__ == '__main__':
    import uvicorn

    uvicorn.run(
        app,
        host=os.getenv('STREAMDOCK_HOST', '127.0.0.1'),
        port=int(os.getenv('STREAMDOCK_PORT', '8002')),
    )
