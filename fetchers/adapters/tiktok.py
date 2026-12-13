from __future__ import annotations

import json
import os
from typing import Any
from urllib.parse import urlparse

import requests

from fetchers.adapters.base import BasePlatformAdapter
from fetchers.adapters.common import (
    capture_media_with_browser,
    collect_subtitle_tracks_from_payload,
    ensure_supported_host,
    extract_first_url,
    extract_script_json_by_id,
    get_url_host,
    host_matches,
)
from fetchers.downloader import resolve_ytdlp_command
from fetchers.errors import MediaProbeError
from fetchers.models import MediaFetchResult, MediaStream, SubtitleTrack
from fetchers.ytdlp_runtime import run_ytdlp

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36"
)


class TiktokAdapter(BasePlatformAdapter):
    platform_name = "tiktok"
    supported_hosts = ("tiktok.com",)
    download_user_agent = USER_AGENT
    download_referer = "https://www.tiktok.com/"

    def can_handle(self, raw_link: str) -> bool:
        try:
            candidate = extract_first_url(raw_link)
        except ValueError:
            candidate = raw_link
        host = get_url_host(candidate)
        parsed = urlparse(candidate)
        return host_matches(host, self.supported_hosts) and "/video/" in parsed.path

    def normalize_link(self, raw_link: str) -> str:
        candidate = extract_first_url(raw_link).strip()
        ensure_supported_host(candidate, self.supported_hosts, "TikTok")
        if "/video/" not in urlparse(candidate).path:
            raise ValueError(f"Unsupported TikTok video URL: {candidate}")
        return candidate

    def fetch_media(self, normalized_link: str) -> MediaFetchResult:
        try:
            from fetchers.read_retry import retry_read
            response = retry_read(requests.get,
                normalized_link,
                headers={"User-Agent": USER_AGENT, "Referer": self.download_referer},
                timeout=30,
            )
            response.raise_for_status()
            payload = json.loads(extract_script_json_by_id(response.text, "__NEXT_DATA__"))
            return self._build_structured_result(normalized_link, response.url, payload)
        except MediaProbeError:
            raise
        except Exception:
            try:
                return self._build_ytdlp_result(normalized_link)
            except MediaProbeError as exc:
                if exc.code != 'parser_failed':
                    raise
                try:
                    capture = self._capture_with_retries(normalized_link)
                except MediaProbeError as browser_error:
                    previous_causes = exc.causes or [f'{exc.stage}/{exc.code}: metadata extraction had no usable video']
                    browser_error.causes = (previous_causes + browser_error.causes)[:6]
                    raise
                return self._build_fallback_result(normalized_link, capture)
            except Exception:
                capture = self._capture_with_retries(normalized_link)
                return self._build_fallback_result(normalized_link, capture)

    def _build_structured_result(
        self,
        normalized_link: str,
        final_url: str,
        payload: dict[str, Any],
    ) -> MediaFetchResult:
        item = ((((payload.get("props") or {}).get("pageProps") or {}).get("itemInfo") or {}).get("itemStruct") or {})
        if item.get('id') is not None and str(item['id']) != self._extract_video_id(normalized_link):
            raise MediaProbeError('resource_unverified', 'metadata', 'TikTok 页面返回的作品 ID 与目标不符')
        video = item.get("video") or {}
        music = item.get("music") or {}

        video_url = video.get("downloadAddr") or video.get("playAddr")
        if not video_url:
            raise RuntimeError("No TikTok video stream found")

        video_streams = [
            MediaStream(
                url=video_url,
                stream_type="video",
                container="mp4",
            )
        ]
        audio_streams = (
            [MediaStream(url=music["playUrl"], stream_type="audio", container="m4a")]
            if music.get("playUrl")
            else []
        )
        return MediaFetchResult(
            platform=self.platform_name,
            content_type="video",
            title=item.get("desc") or "tiktok_video",
            source_url=normalized_link,
            final_url=final_url,
            cover_url=video.get("cover"),
            author=((item.get("author") or {}).get("nickname")),
            video_streams=video_streams,
            audio_streams=audio_streams,
            preferred_video=video_streams[0],
            preferred_audio=audio_streams[0] if audio_streams else None,
            subtitle_tracks=collect_subtitle_tracks_from_payload(
                item,
                source="tiktok-native",
                base_url=final_url,
                default_format="vtt",
            ),
            metadata={
                "resolve_method": "next-data",
                "raw_platform_id": item.get("id"),
            },
        )

    def _build_fallback_result(self, normalized_link: str, capture: dict[str, Any]) -> MediaFetchResult:
        final_id = self._extract_video_id(capture.get('final_url') or normalized_link)
        if final_id is not None and final_id != self._extract_video_id(normalized_link):
            raise MediaProbeError('resource_unverified', 'browser_capture', 'TikTok 浏览器页面的作品 ID 与目标不符')
        video_streams = [MediaStream(url=capture["video_url"], stream_type="video", container="mp4")]
        audio_streams = (
            [MediaStream(url=capture["audio_url"], stream_type="audio", container="m4a")]
            if capture.get("audio_url")
            else []
        )
        return MediaFetchResult(
            platform=self.platform_name,
            content_type="video",
            title=capture.get("title") or "tiktok_video",
            source_url=normalized_link,
            final_url=capture.get("final_url") or normalized_link,
            cover_url=capture.get("cover_url"),
            author=capture.get("author"),
            video_streams=video_streams,
            audio_streams=audio_streams,
            preferred_video=video_streams[0],
            preferred_audio=audio_streams[0] if audio_streams else None,
            subtitle_tracks=collect_subtitle_tracks_from_payload(
                capture,
                source="tiktok-browser",
                base_url=capture.get("final_url") or normalized_link,
                default_format="vtt",
            ),
            metadata={
                "resolve_method": "playwright-fallback",
                "raw_platform_id": self._extract_video_id(normalized_link),
            },
        )


    def _extract_ytdlp_info(self, normalized_link: str) -> dict[str, Any]:
        completed = run_ytdlp(
            [*resolve_ytdlp_command(), '--skip-download', '--dump-json', normalized_link],
            phase='metadata', capture_stdout=True,
            timeout=int(os.getenv('STREAMDOCK_YTDLP_METADATA_TIMEOUT', '25')),
        )
        try:
            info = json.loads(completed.stdout or '')
        except (TypeError, json.JSONDecodeError):
            raise MediaProbeError('parser_failed', 'metadata', 'yt-dlp 未返回有效媒体 JSON') from None
        self._validate_ytdlp_info(normalized_link, info)
        return info

    def _validate_ytdlp_info(self, normalized_link: str, info: Any) -> None:
        if not isinstance(info, dict) or not info or info.get('_type') not in (None, 'video') or 'entries' in info:
            raise MediaProbeError('parser_failed', 'metadata', 'yt-dlp 未返回目标视频对象')
        requested_id = self._extract_video_id(normalized_link)
        if not requested_id or str(info.get('id') or '') != requested_id:
            raise MediaProbeError('resource_unverified', 'metadata', 'yt-dlp 返回的作品 ID 缺失或与目标不符')
        candidates = [info]
        for field in ('formats', 'requested_formats'):
            if isinstance(info.get(field), list):
                candidates.extend(info[field])
        webpage_urls = {value for value in (normalized_link, info.get('webpage_url'), info.get('original_url'))
                        if isinstance(value, str)}
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            url = candidate.get('url')
            codec = candidate.get('vcodec')
            if not isinstance(url, str) or not isinstance(codec, str) or codec.strip().lower() in ('', 'none'):
                continue
            try:
                parsed = urlparse(url)
            except ValueError:
                continue
            if parsed.scheme in ('http', 'https') and parsed.netloc and url not in webpage_urls:
                return
        raise MediaProbeError('parser_failed', 'metadata', 'yt-dlp 未返回可用 HTTP(S) 视频格式')

    def _subtitle_tracks_from_ytdlp_info(self, info: dict[str, Any]) -> list[SubtitleTrack]:
        tracks: list[SubtitleTrack] = []
        for source_name, collection in (
            ('tiktok-ytdlp-subtitle', info.get('subtitles') or {}),
            ('tiktok-ytdlp-auto-caption', info.get('automatic_captions') or {}),
        ):
            if not isinstance(collection, dict):
                continue
            for language, entries in collection.items():
                if not isinstance(entries, list):
                    continue
                for entry in entries:
                    if not isinstance(entry, dict) or not entry.get('url'):
                        continue
                    ext = entry.get('ext') or entry.get('format') or 'vtt'
                    tracks.append(SubtitleTrack(
                        url=str(entry['url']),
                        language=str(language),
                        label=entry.get('name') or str(language),
                        format=str(ext),
                        source=source_name,
                    ))
                    break
        return tracks

    def _build_ytdlp_result(self, normalized_link: str) -> MediaFetchResult:
        video_id = self._extract_video_id(normalized_link)
        info = self._extract_ytdlp_info(normalized_link)
        self._validate_ytdlp_info(normalized_link, info)
        title = str(info.get('title') or info.get('description') or f"tiktok_{video_id or 'video'}").strip()
        return MediaFetchResult(
            platform=self.platform_name,
            content_type="video",
            title=title or f"tiktok_{video_id or 'video'}",
            source_url=normalized_link,
            final_url=normalized_link,
            cover_url=info.get('thumbnail'),
            author=info.get('uploader') or info.get('creator'),
            video_streams=[
                MediaStream(
                    url=f"ytdlp:{normalized_link}",
                    stream_type="video",
                    container="mp4",
                    quality_label="yt-dlp",
                )
            ],
            audio_streams=[],
            preferred_video=MediaStream(
                url=f"ytdlp:{normalized_link}",
                stream_type="video",
                container="mp4",
                quality_label="yt-dlp",
            ),
            preferred_audio=None,
            subtitle_tracks=self._subtitle_tracks_from_ytdlp_info(info),
            metadata={
                "resolve_method": "yt-dlp",
                "raw_platform_id": str(info['id']),
                "description": info.get('description'),
            },
        )

    def _capture_with_retries(self, normalized_link: str) -> dict[str, Any]:
        last_error: Exception | None = None
        for wait_ms in (10_000, 18_000, 26_000):
            try:
                return capture_media_with_browser(normalized_link, user_agent=USER_AGENT, wait_ms=wait_ms)
            except MediaProbeError:
                raise
            except Exception as exc:
                last_error = exc
        raise RuntimeError(f"TikTok 页面未捕获到目标视频流：{last_error}")

    def _extract_video_id(self, normalized_link: str) -> str | None:
        parts = [part for part in urlparse(normalized_link).path.split("/") if part]
        if "video" not in parts:
            return None
        video_index = parts.index("video")
        return parts[video_index + 1] if len(parts) > video_index + 1 else None
