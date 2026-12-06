from __future__ import annotations

import json
import html as html_lib
import re
from typing import Any
from urllib.parse import urlsplit

import requests
from fetchers.auth_context import scoped_request

from fetchers.adapters.base import BasePlatformAdapter
from fetchers.adapters.common import (
    collect_subtitle_tracks_from_payload,
    ensure_supported_host,
    extract_balanced_json_after,
    extract_first_url,
    get_url_host,
    host_matches,
    should_fallback_to_browser,
)
from fetchers.models import MediaFetchResult, MediaStream
from fetchers import browser_runtime
from fetchers.browser_runtime import BrowserUnavailableError
from fetchers.errors import MediaProbeError

EMPTY_SET_LITERAL = re.compile(r"(?<![\w$])new\s+Set\s*\(\s*\[\s*\]\s*\)")

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36"
)


class XiaohongshuAdapter(BasePlatformAdapter):
    platform_name = "xiaohongshu"
    supported_hosts = ("xiaohongshu.com", "rednote.com")
    short_link_hosts = ("xhslink.com", "xhslink.cn")
    download_user_agent = USER_AGENT
    download_referer = "https://www.xiaohongshu.com/"

    def can_handle(self, raw_link: str) -> bool:
        try:
            candidate = extract_first_url(raw_link)
        except ValueError:
            candidate = raw_link
        host = get_url_host(candidate)
        return host_matches(host, self.supported_hosts + self.short_link_hosts)

    def normalize_link(self, raw_link: str) -> str:
        candidate = extract_first_url(raw_link).strip()
        host = get_url_host(candidate)
        if host_matches(host, self.supported_hosts):
            self._check_page_url(candidate)
            return candidate
        if not host_matches(host, self.short_link_hosts):
            raise ValueError(f"Unsupported XiaoHongShu host: {candidate}")
        response = scoped_request('get',
            candidate,
            headers={"User-Agent": USER_AGENT, "Referer": self.download_referer},
            timeout=30,
        )
        response.raise_for_status()
        self._check_page_url(response.url)
        return response.url

    def fetch_media(self, normalized_link: str) -> MediaFetchResult:
        self._check_page_url(normalized_link)
        requested_note_id = self._extract_note_id(normalized_link)
        try:
            response = scoped_request('get',
                normalized_link,
                headers={"User-Agent": USER_AGENT, "Referer": self.download_referer},
                timeout=30,
            )
            response.raise_for_status()
            self._check_page_url(response.url, requested_note_id)
            try:
                payload = self._extract_initial_state(response.text)
                note = self._extract_note(payload, requested_note_id)
                return self._build_note_result(normalized_link, response.url, note, requested_note_id,
                                               page_html=response.text)
            except MediaProbeError:
                raise
            except (RuntimeError, ValueError):
                # Content may discuss gates; use page text only when no bound
                # structured video is available. Ignore translation scripts.
                visible_html = re.sub(r"<(script|style)\b[^>]*>.*?</\1\s*>", "", response.text,
                                      flags=re.IGNORECASE | re.DOTALL)
                title = re.search(r"<title\b[^>]*>(.*?)</title>", visible_html, re.IGNORECASE | re.DOTALL)
                self._check_page_content(
                    html_lib.unescape(title.group(1)) if title else "",
                    html_lib.unescape(re.sub(r"<[^>]+>", " ", visible_html)),
                )
                raise

        except Exception as exc:
            if not should_fallback_to_browser(exc):
                raise
            try:
                return self._fetch_browser_state(normalized_link, requested_note_id)
            except BrowserUnavailableError as browser_error:
                browser_error.causes.insert(0, f'http_parser: {type(exc).__name__}: {exc}')
                raise

    def _extract_initial_state(self, html: str) -> dict[str, Any]:
        raw_state = extract_balanced_json_after(html, "window.__INITIAL_STATE__=", "{")
        return json.loads(self._sanitize_js_object_literal(raw_state))

    def _extract_note(self, payload: dict[str, Any], requested_note_id: str) -> dict[str, Any]:
        direct_note = payload.get("note")
        if isinstance(direct_note, dict):
            if isinstance(direct_note.get("video"), dict) or isinstance(direct_note.get("imageList"), list):
                if direct_note.get("noteId") == requested_note_id:
                    return direct_note
                if "noteId" in direct_note:
                    raise MediaProbeError('resource_unverified', 'metadata', '小红书页面笔记 ID 与目标不符')

            note_detail_map = direct_note.get("noteDetailMap")
            if isinstance(note_detail_map, dict):
                detail = note_detail_map.get(requested_note_id)
                if isinstance(detail, dict) and isinstance(detail.get("note"), dict):
                    note = detail["note"]
                    if "noteId" in note and note["noteId"] != requested_note_id:
                        raise MediaProbeError('resource_unverified', 'metadata', '小红书页面笔记 ID 与目标不符')
                    return note

        raise RuntimeError("Failed to extract XiaoHongShu requested note payload")

    def _check_page_url(self, url: str, requested_note_id: str | None = None) -> None:
        ensure_supported_host(url, self.supported_hosts, "XiaoHongShu")
        path = urlsplit(url).path.lower()
        if path == '/404' or path.startswith('/404/'):
            raise MediaProbeError('content_unavailable', 'metadata', '当前笔记暂时无法浏览，平台未返回目标内容')
        if re.search(r"/(?:login|signin|passport)(?:/|$)", path):
            raise MediaProbeError('authentication_required', 'metadata', '小红书页面要求登录')
        if re.match(r"/(?:captcha|verify|verification)(?:/|$)", path):
            raise MediaProbeError('verification_required', 'metadata', '小红书页面要求交互验证，已停止自动解析')
        note_id = self._extract_note_id(url)
        if not note_id:
            raise MediaProbeError('resource_unverified', 'metadata', '小红书链接未包含可验证的目标笔记 ID')
        if requested_note_id is not None and note_id != requested_note_id:
            raise MediaProbeError('resource_unverified', 'metadata', '小红书跳转后的笔记 ID 与目标不符')

    @staticmethod
    def _check_page_content(title: str, visible_text: str) -> None:
        if any(marker in title.lower() for marker in (
            'captcha', 'security verification', '人机验证', '安全验证', '验证码',
        )):
            raise MediaProbeError('verification_required', 'metadata', '小红书页面要求交互验证，已停止自动解析')
        if '当前笔记暂时无法浏览' in visible_text:
            raise MediaProbeError('content_unavailable', 'metadata', '当前笔记暂时无法浏览，请在平台确认内容状态')

    def _fetch_browser_state(self, normalized_link: str, requested_note_id: str) -> MediaFetchResult:
        with browser_runtime.browser_context(user_agent=USER_AGENT) as (context, runtime, _version):
            page = context.new_page()
            response = page.goto(normalized_link, wait_until="domcontentloaded", timeout=120_000)
            if response is not None and response.status >= 400:
                # Preserve the shared typed HTTP handling, including Retry-After.
                failure = requests.Response()
                failure.status_code = response.status
                failure.url = page.url
                failure.headers.update(response.headers)
                failure.raise_for_status()
            page.wait_for_timeout(10_000)
            snapshot = page.evaluate("""() => ({
                state: window.__INITIAL_STATE__ || null,
                title: document.title,
                text: document.body?.innerText || '',
            })""")
            self._check_page_url(page.url, requested_note_id)
            payload = snapshot.get('state')
            try:
                if not isinstance(payload, dict):
                    raise RuntimeError('No matching XiaoHongShu structured state available')
                note = self._extract_note(payload, requested_note_id)
                result = self._build_note_result(normalized_link, page.url, note, requested_note_id,
                                                 resolve_method='playwright-fallback')
            except RuntimeError as exc:
                if isinstance(exc, MediaProbeError):
                    raise
                self._check_page_content(str(snapshot.get('title') or ''), str(snapshot.get('text') or ''))
                raise MediaProbeError(
                    'resource_unverified', 'browser_capture',
                    '小红书页面没有匹配目标笔记的可用结构化视频数据', causes=[str(exc)],
                ) from exc
            result.metadata['browser_runtime'] = runtime
            return result

    def _build_note_result(
        self, normalized_link: str, final_url: str, note: dict[str, Any], requested_note_id: str,
        *, page_html: str = "", resolve_method: str = "embedded-json",
    ) -> MediaFetchResult:
        media = ((note.get("video") or {}).get("media") or {})
        video_streams = self._build_video_streams(media.get("stream") or {})
        audio_streams = self._build_audio_streams(media.get("audioStream"))
        if not video_streams:
            raise RuntimeError("No XiaoHongShu video stream found")
        preferred_video = max(video_streams, key=lambda s: ((s.height or 0), (s.width or 0), (s.bitrate or 0)))
        preferred_audio = max(audio_streams, key=lambda s: (s.bitrate or 0)) if audio_streams else None
        return MediaFetchResult(
            platform=self.platform_name,
            content_type="video",
            title=note.get("title") or self._fallback_title(requested_note_id),
            source_url=normalized_link,
            final_url=final_url,
            cover_url=self._extract_cover_url(note) or self._extract_meta_cover_url(page_html),
            author=((note.get("user") or {}).get("nickname")),
            video_streams=video_streams,
            audio_streams=audio_streams,
            preferred_video=preferred_video,
            preferred_audio=preferred_audio,
            subtitle_tracks=collect_subtitle_tracks_from_payload(
                note,
                source="xiaohongshu-native" if resolve_method == "embedded-json" else "xiaohongshu-browser",
                base_url=final_url,
                default_format="json",
            ),
            metadata={"resolve_method": resolve_method, "raw_platform_id": requested_note_id},
        )

    def _sanitize_js_object_literal(self, raw_state: str) -> str:
        parts: list[str] = []
        index = 0
        in_string = False
        escaped = False

        while index < len(raw_state):
            ch = raw_state[index]
            if in_string:
                parts.append(ch)
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_string = False
                index += 1
                continue

            if ch == '"':
                in_string = True
                parts.append(ch)
                index += 1
                continue

            # Modern state includes empty Sets in unrelated application state.
            # Convert only this known data literal outside quoted strings.
            if raw_state.startswith("new", index):
                empty_set = EMPTY_SET_LITERAL.match(raw_state, index)
                if empty_set:
                    parts.append("[]")
                    index = empty_set.end()
                    continue

            if raw_state.startswith("undefined", index):
                prev_char = raw_state[index - 1] if index > 0 else ""
                next_index = index + len("undefined")
                next_char = raw_state[next_index] if next_index < len(raw_state) else ""
                if (not prev_char or not (prev_char.isalnum() or prev_char == "_")) and (
                    not next_char or not (next_char.isalnum() or next_char == "_")
                ):
                    parts.append("null")
                    index = next_index
                    continue

            parts.append(ch)
            index += 1

        return "".join(parts)

    def _build_video_streams(self, raw_stream_groups: dict[str, Any]) -> list[MediaStream]:
        streams: list[MediaStream] = []
        seen_urls: set[str] = set()
        for codec_name, raw_streams in raw_stream_groups.items():
            if not isinstance(raw_streams, list):
                continue
            for item in raw_streams:
                stream_url = item.get("masterUrl") or item.get("url")
                if not stream_url or stream_url in seen_urls:
                    continue
                streams.append(
                    MediaStream(
                        url=stream_url,
                        stream_type="video",
                        container="mp4",
                        codec=item.get("codec") or codec_name,
                        width=item.get("width"),
                        height=item.get("height"),
                        bitrate=item.get("avgBitrate") or item.get("bitrate"),
                        filesize=item.get("size"),
                        quality_label=item.get("qualityLabel"),
                    )
                )
                seen_urls.add(stream_url)
        return streams

    def _build_audio_streams(self, raw_audio: dict[str, Any] | None) -> list[MediaStream]:
        if not raw_audio:
            return []
        stream_url = raw_audio.get("url") or raw_audio.get("masterUrl")
        if not stream_url:
            return []
        return [
            MediaStream(
                url=stream_url,
                stream_type="audio",
                container="m4a",
                codec=raw_audio.get("codec"),
                bitrate=raw_audio.get("avgBitrate") or raw_audio.get("bitrate"),
                filesize=raw_audio.get("size"),
                quality_label=raw_audio.get("qualityLabel"),
            )
        ]

    @classmethod
    def _extract_cover_url(cls, note: dict[str, Any]) -> str | None:
        candidates: list[str] = []

        cover = note.get("cover")
        if isinstance(cover, str):
            candidates.append(cover)
        elif isinstance(cover, dict):
            candidates.extend(str(cover.get(key) or "") for key in ("url", "urlDefault", "urlPre"))

        for image in note.get("imageList") or []:
            if not isinstance(image, dict):
                continue
            # urlDefault is the full-size web image. urlPre/WB_PRV is only a
            # small preview and should be used after the default image.
            candidates.extend(str(image.get(key) or "") for key in ("url", "urlDefault"))
            info_list = [item for item in (image.get("infoList") or []) if isinstance(item, dict)]
            candidates.extend(
                str(item.get("url") or "")
                for item in info_list
                if str(item.get("imageScene") or "").upper() == "WB_DFT"
            )
            candidates.append(str(image.get("urlPre") or ""))
            candidates.extend(str(item.get("url") or "") for item in info_list)

        for candidate in candidates:
            normalized = cls._normalize_cover_url(candidate)
            if normalized:
                return normalized
        return None

    @classmethod
    def _extract_meta_cover_url(cls, page_html: str) -> str | None:
        for tag in re.findall(r"<meta\b[^>]*>", page_html or "", flags=re.IGNORECASE):
            attrs = {
                name.lower(): html_lib.unescape(value)
                for name, _quote, value in re.findall(
                    r"([:\w-]+)\s*=\s*(['\"])(.*?)\2",
                    tag,
                    flags=re.IGNORECASE | re.DOTALL,
                )
            }
            if str(attrs.get("property") or attrs.get("name") or "").lower() in {"og:image", "twitter:image"}:
                normalized = cls._normalize_cover_url(str(attrs.get("content") or ""))
                if normalized:
                    return normalized
        return None

    @staticmethod
    def _normalize_cover_url(raw_url: str) -> str | None:
        value = html_lib.unescape(str(raw_url or "")).strip()
        if value.startswith("//"):
            return f"https:{value}"
        if value.startswith("http://"):
            return f"https://{value.split('://', 1)[1]}"
        return value if value.startswith("https://") else None

    @staticmethod
    def _extract_note_id(normalized_link: str) -> str | None:
        match = re.fullmatch(r"/(?:explore|discovery/item)/([^/]+)/?", urlsplit(normalized_link).path)
        return match.group(1) if match else None

    @staticmethod
    def _fallback_title(note_id: str | None) -> str:
        clean_id = str(note_id or '').split('?', 1)[0].strip()
        return f'小红书视频_{clean_id[:12]}' if clean_id else '小红书视频'
