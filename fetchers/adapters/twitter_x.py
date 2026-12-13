from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlparse

import requests
from error_catalog import classify_probe_exception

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
from fetchers.models import MediaFetchResult, MediaStream
from fetchers.errors import MediaProbeError
from fetchers.x_syndication import fetch_syndication_metadata

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36"
)


class TwitterXAdapter(BasePlatformAdapter):
    platform_name = "twitter_x"
    supported_hosts = ("x.com", "twitter.com")
    download_user_agent = USER_AGENT
    download_referer = "https://x.com/"

    def can_handle(self, raw_link: str) -> bool:
        try:
            candidate = extract_first_url(raw_link)
        except ValueError:
            candidate = raw_link
        host = get_url_host(candidate)
        parsed = urlparse(candidate)
        return host_matches(host, self.supported_hosts) and "/status/" in parsed.path

    def normalize_link(self, raw_link: str) -> str:
        candidate = extract_first_url(raw_link).strip()
        ensure_supported_host(candidate, self.supported_hosts, "X")
        normalized = candidate.replace("://twitter.com/", "://x.com/").replace("://www.twitter.com/", "://x.com/")
        if "/status/" not in urlparse(normalized).path:
            raise ValueError(f"Unsupported X status URL: {candidate}")
        return normalized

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
        except Exception as exc:
            initial = classify_probe_exception(exc)
            if initial['code'] in {'verification_required', 'rate_limited', 'authentication_required', 'content_entitlement_required'}:
                raise
            page_cause = self._failure_cause('request', exc)
            try:
                return self._build_syndication_result(normalized_link)
            except MediaProbeError as sdk_exc:
                sdk_exc.platform = self.platform_name
                sdk_exc.causes = [page_cause, *sdk_exc.causes,
                                  self._failure_cause('syndication', sdk_exc)][:6]
                if sdk_exc.code not in {'parser_failed', 'dependency_unavailable'}:
                    raise
                sdk_failure = sdk_exc
            except Exception as sdk_exc:
                sdk_failure = MediaProbeError(
                    'parser_failed', 'metadata', 'X SDK 元数据结构无法解析',
                    causes=[page_cause, self._failure_cause('syndication', sdk_exc)],
                )
            try:
                capture = capture_media_with_browser(normalized_link, user_agent=USER_AGENT)
                return self._build_fallback_result(normalized_link, capture)
            except Exception as browser_exc:
                current = initial if isinstance(exc, requests.RequestException) else classify_probe_exception(browser_exc)
                raise MediaProbeError(
                    current['code'], current.get('stage', 'parser'), current['message'],
                    retryable=current.get('retryable', False), platform=self.platform_name,
                    causes=[*sdk_failure.causes, self._failure_cause('browser', browser_exc)][:6],
                    retry_after=current.get('retryAfter'), action=current.get('action'),
                ) from browser_exc

    @staticmethod
    def _failure_cause(phase: str, exc: Exception) -> str:
        # Reuse the error catalog's bounded URL/credential redaction for history.
        info = classify_probe_exception(MediaProbeError(
            'parser_failed', 'metadata', str(exc)))
        return f"{phase}: {type(exc).__name__}: {info['message']}"[:320]

    def _build_syndication_result(self, normalized_link: str) -> MediaFetchResult:
        status = fetch_syndication_metadata(self._extract_status_id(normalized_link))
        requested_id = self._extract_status_id(normalized_link)
        returned_id = status.get('id_str')
        if not isinstance(returned_id, str) or returned_id != requested_id:
            raise MediaProbeError('resource_unverified', 'metadata', 'X SDK 返回的实际作品 ID 缺失或与目标不符')
        details = status.get('mediaDetails')
        if not isinstance(details, list) or any(not isinstance(item, dict) for item in details):
            raise MediaProbeError('resource_unverified', 'metadata', 'X SDK 未提供可核实的原生媒体列表')
        native = [item for item in details if item.get('type') == 'video']
        if len(native) > 1:
            raise MediaProbeError('multiple_media_unsupported', 'metadata', 'X 作品含多个原生视频，当前无法作为单文件下载')
        if not native:
            raise MediaProbeError('resource_unverified', 'metadata', 'X 目标作品没有可核实的原生视频')
        media = native[0]
        video_info = media.get('video_info')
        variants = video_info.get('variants') if isinstance(video_info, dict) else None
        video_streams = self._build_video_streams(variants) if isinstance(variants, list) else []
        if not video_streams:
            raise MediaProbeError('resource_unverified', 'metadata', 'X 原生视频没有可用的 HTTP MP4 媒体流')
        user = status.get('user')
        duration = video_info.get('duration_millis')
        metadata = {'resolve_method': 'syndication-sdk', 'raw_platform_id': returned_id}
        if isinstance(duration, (int, float)) and not isinstance(duration, bool) and 0 <= duration < float('inf'):
            metadata['duration_seconds'] = duration / 1000
        title = status.get('full_text') or status.get('text')
        return MediaFetchResult(
            platform=self.platform_name, content_type='video',
            title=title if isinstance(title, str) and title else 'x_video',
            source_url=normalized_link, final_url=normalized_link,
            cover_url=media.get('media_url_https') if isinstance(media.get('media_url_https'), str) else None,
            author=user.get('name') if isinstance(user, dict) and isinstance(user.get('name'), str) else None,
            video_streams=video_streams, preferred_video=max(video_streams, key=lambda stream: stream.bitrate or 0),
            metadata=metadata, request_user_agent=USER_AGENT,
        )

    def _build_structured_result(
        self,
        normalized_link: str,
        final_url: str,
        payload: dict[str, Any],
    ) -> MediaFetchResult:
        status = (((payload.get("props") or {}).get("pageProps") or {}).get("status") or {})
        media_entities = status.get("mediaEntities") or []
        if not media_entities:
            raise RuntimeError("No X media entities found")

        media_entity = media_entities[0]
        variants = (((media_entity.get("video_info") or {}).get("variants")) or [])
        video_streams = self._build_video_streams(variants)
        if not video_streams:
            raise RuntimeError("No X video stream found")

        preferred_video = max(video_streams, key=lambda s: (s.bitrate or 0))
        return MediaFetchResult(
            platform=self.platform_name,
            content_type="video",
            title=status.get("text") or "x_video",
            source_url=normalized_link,
            final_url=final_url,
            cover_url=media_entity.get("media_url_https"),
            author=(((((status.get("core") or {}).get("user_results") or {}).get("result") or {}).get("legacy") or {}).get("name")),
            video_streams=video_streams,
            audio_streams=[],
            preferred_video=preferred_video,
            preferred_audio=None,
            subtitle_tracks=collect_subtitle_tracks_from_payload(
                media_entity,
                source="x-native",
                base_url=final_url,
                default_format="vtt",
            ),
            metadata={
                "resolve_method": "next-data",
                "raw_platform_id": status.get("rest_id"),
            },
        )

    def _build_video_streams(self, variants: list[dict[str, Any]]) -> list[MediaStream]:
        streams: list[MediaStream] = []
        for variant in variants:
            if not isinstance(variant, dict) or variant.get("content_type") != "video/mp4":
                continue
            stream_url = variant.get("url")
            if not isinstance(stream_url, str):
                continue
            try:
                parsed = urlparse(stream_url)
                if parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username or parsed.password:
                    continue
            except ValueError:
                continue
            bitrate = variant.get('bitrate')
            if not isinstance(bitrate, int) or isinstance(bitrate, bool) or bitrate < 0:
                bitrate = None
            streams.append(
                MediaStream(
                    url=stream_url,
                    stream_type="video",
                    container="mp4",
                    bitrate=bitrate,
                )
            )
        return streams

    def _build_fallback_result(self, normalized_link: str, capture: dict[str, Any]) -> MediaFetchResult:
        video_streams = [MediaStream(url=capture["video_url"], stream_type="video", container="mp4")]
        audio_streams = (
            [MediaStream(url=capture["audio_url"], stream_type="audio", container="m4a")]
            if capture.get("audio_url")
            else []
        )
        return MediaFetchResult(
            platform=self.platform_name,
            content_type="video",
            title=capture.get("title") or "x_video",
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
                source="x-browser",
                base_url=capture.get("final_url") or normalized_link,
                default_format="vtt",
            ),
            metadata={
                "resolve_method": "playwright-fallback",
                "raw_platform_id": self._extract_status_id(normalized_link),
            },
        )

    def _extract_status_id(self, normalized_link: str) -> str | None:
        parts = [part for part in urlparse(normalized_link).path.split("/") if part]
        if "status" not in parts:
            return None
        status_index = parts.index("status")
        return parts[status_index + 1] if len(parts) > status_index + 1 else None
