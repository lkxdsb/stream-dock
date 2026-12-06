from __future__ import annotations

import json
import re
from urllib.parse import SplitResult, urlsplit

import requests
from fetchers.auth_context import scoped_request

from fetchers.adapters.base import BasePlatformAdapter
from fetchers.adapters.common import collect_subtitle_tracks_from_payload
from fetchers.models import MediaFetchResult, MediaStream
from fetchers.errors import MediaProbeError

URL_PATTERN = re.compile(r"https?://[^\s]+", re.I)
SCHEME_PATTERN = re.compile(r"^([a-z][a-z0-9+.-]*):", re.I)
DNS_LABEL_PATTERN = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
SHORT_VIDEO_PATH_PATTERN = re.compile(r"^/short-video/([^/?#]+)")
PC_SHARE_PATH_PATTERN = re.compile(r"^/f/([^/?#]+)")
MOBILE_VIDEO_PATH_PATTERN = re.compile(r"/fw/(?:photo|long-video)/([^/?#]+)/?")
DESKTOP_HOSTS = frozenset({"www.kuaishou.com", "kuaishou.com"})
MOBILE_HOSTS = frozenset({"m.gifshow.com", "www.gifshow.com", "chenzhongtech.com"})
USER_AGENT = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"
)
PHOTO_UNAVAILABLE_RESULTS = {
    223: "获取失败，作品可能已被删除或尚未上传。",
    226: "作品在审核中，请稍后观看。",
    20113: "当前用户已注销，去首页看看吧。",
}


def extract_first_url(raw_text: str) -> str:
    stripped = raw_text.strip()
    scheme = SCHEME_PATTERN.match(stripped)
    if scheme:
        if scheme.group(1).lower() in {"http", "https"}:
            if not URL_PATTERN.match(stripped):
                raise ValueError("Invalid Kuaishou HTTP URL")
        elif not stripped[scheme.end():scheme.end() + 1].isspace():
            # A URI body touches its scheme; "Share: https://..." is prose.
            raise ValueError("Unsupported Kuaishou URL scheme")
    match = URL_PATTERN.search(raw_text)
    if not match:
        raise ValueError("No URL found in input link text")
    return match.group(0)


def _classify_url(candidate: str) -> tuple[SplitResult, str]:
    """Validate one whole URL; redirect targets are never share text."""
    if (not isinstance(candidate, str) or not candidate
            or any(ord(char) <= 32 or ord(char) == 127 for char in candidate)
            or "\\" in candidate):
        raise ValueError("Invalid Kuaishou URL")
    parsed = urlsplit(candidate)
    host = (parsed.hostname or "").lower()
    if (parsed.scheme.lower() not in {"http", "https"}
            or parsed.username is not None or parsed.password is not None
            or parsed.netloc.lower() != host or len(host) > 253
            or not all(DNS_LABEL_PATTERN.fullmatch(label) for label in host.split("."))):
        raise ValueError(f"Invalid Kuaishou URL authority: {candidate}")
    if host == "v.kuaishou.com":
        return parsed, "share"
    if host in DESKTOP_HOSTS:
        if SHORT_VIDEO_PATH_PATTERN.search(parsed.path):
            return parsed, "desktop-video"
        if PC_SHARE_PATH_PATTERN.search(parsed.path):
            return parsed, "share"
        raise ValueError(f"Unsupported Kuaishou page: {candidate}")
    if host in MOBILE_HOSTS or host.endswith(".m.chenzhongtech.com"):
        match = MOBILE_VIDEO_PATH_PATTERN.fullmatch(parsed.path)
        if match and match.group(1) not in {".", ".."}:
            return parsed, "mobile-video"
        raise ValueError(f"Unsupported Kuaishou mobile page: {candidate}")
    raise ValueError(f"Unsupported Kuaishou host: {candidate}")


def normalize_kuaishou_bitrate(value: object) -> int | None:
    """Real manifests use kbps; older variants may already report bps."""
    try:
        bitrate = int(value) if value is not None else 0
    except (TypeError, ValueError):
        return None
    if bitrate <= 0:
        return None
    return bitrate * 1000 if bitrate < 100_000 else bitrate


class KuaishouAdapter(BasePlatformAdapter):
    platform_name = "kuaishou"
    supported_hosts = ("kuaishou.com", "v.kuaishou.com", "m.gifshow.com", "www.gifshow.com", "chenzhongtech.com")
    download_user_agent = USER_AGENT
    download_referer = "https://m.gifshow.com/"

    def can_handle(self, raw_link: str) -> bool:
        try:
            _classify_url(extract_first_url(raw_link))
        except ValueError:
            return False
        return True

    def normalize_link(self, raw_link: str) -> str:
        candidate = extract_first_url(raw_link).strip()
        parsed, kind = _classify_url(candidate)
        if kind == "share":
            response = scoped_request('get',
                candidate,
                headers={"User-Agent": USER_AGENT},
                timeout=30,
            )
            response.raise_for_status()
            candidate = response.url
            parsed, kind = _classify_url(candidate)
            if kind == "share":
                raise ValueError(f"Unresolved Kuaishou share URL: {candidate}")
        if kind == "desktop-video":
            match = SHORT_VIDEO_PATH_PATTERN.search(parsed.path)
            query = f"?{parsed.query}" if parsed.query else ""
            return f"https://m.gifshow.com/fw/photo/{match.group(1)}{query}"
        return candidate

    def fetch_media(self, normalized_link: str) -> MediaFetchResult:
        response = scoped_request('get',
            normalized_link,
            headers={"User-Agent": USER_AGENT},
            timeout=30,
        )
        response.raise_for_status()
        state = self._extract_init_state(response.text)
        photo = self._extract_photo_payload(state)
        if photo.get("singlePicture") or photo.get("type") != 1:
            raise RuntimeError("Kuaishou page is not a normal video")

        video_streams = self._build_video_streams(photo)
        if not video_streams:
            raise RuntimeError("No Kuaishou video streams found")
        preferred_video = max(
            video_streams,
            key=lambda stream: (
                stream.height or 0,
                stream.width or 0,
                stream.bitrate or 0,
            ),
        )

        return MediaFetchResult(
            platform=self.platform_name,
            content_type="video",
            title=photo.get("caption") or photo.get("photoId") or "kuaishou_video",
            source_url=normalized_link,
            final_url=response.url,
            cover_url=((photo.get("coverUrls") or [{}])[0].get("url")),
            author=photo.get("userName"),
            video_streams=video_streams,
            audio_streams=[],
            preferred_video=preferred_video,
            preferred_audio=None,
            subtitle_tracks=collect_subtitle_tracks_from_payload(
                photo,
                source="kuaishou-native",
                base_url=response.url,
                default_format="json",
            ),
            metadata={
                "capture_strategy": "mobile-init-state",
                "media_kind": "video",
                "photo_id": photo.get("photoId"),
            },
        )

    def _extract_init_state(self, html: str) -> dict[str, object]:
        needle = "window.INIT_STATE = "
        idx = html.find(needle)
        if idx == -1:
            raise RuntimeError("Failed to locate Kuaishou INIT_STATE")
        start = html.find("{", idx)
        if start == -1:
            raise RuntimeError("Failed to locate Kuaishou INIT_STATE JSON start")

        level = 0
        in_string = False
        escaped = False
        end = None
        for offset, ch in enumerate(html[start:], start):
            if in_string:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_string = False
            else:
                if ch == '"':
                    in_string = True
                elif ch == "{":
                    level += 1
                elif ch == "}":
                    level -= 1
                    if level == 0:
                        end = offset + 1
                        break
        if end is None:
            raise RuntimeError("Failed to locate Kuaishou INIT_STATE JSON end")
        return json.loads(html[start:end])

    def _extract_photo_payload(self, state: dict[str, object]) -> dict[str, object]:
        for value in state.values():
            if isinstance(value, dict) and isinstance(value.get("photo"), dict):
                return value["photo"]
        # INIT_STATE cache keys in the archived mobile page shift every character
        # by one. Inspect only the observed photo-detail endpoint, never unrelated
        # user/share errors. A usable photo above always takes precedence.
        for key, value in state.items():
            if not isinstance(key, str) or not isinstance(value, dict):
                continue
            decoded_key = ''.join(chr(ord(char) - 1) if ord(char) else char for char in key)
            if decoded_key.split('?', 1)[0] != 'string-/rest/wd/ugH5App/photo/simple/info':
                continue
            result = value.get('result')
            if isinstance(result, int) and result in PHOTO_UNAVAILABLE_RESULTS:
                raise MediaProbeError(
                    'content_unavailable', 'metadata',
                    f'快手返回 {result}：{PHOTO_UNAVAILABLE_RESULTS[result]}',
                    platform=self.platform_name,
                    causes=[f'metadata: photo/simple/info result={result}; no usable photo'],
                )
        raise RuntimeError("Failed to extract Kuaishou photo payload")

    def _extract_preferred_representation(self, photo: dict[str, object]) -> dict[str, object]:
        manifest = photo.get("manifest") or {}
        adaptation_sets = manifest.get("adaptationSet") or []
        best: dict[str, object] | None = None
        for adaptation in adaptation_sets:
            if not isinstance(adaptation, dict):
                continue
            for representation in adaptation.get("representation") or []:
                if not isinstance(representation, dict):
                    continue
                if best is None:
                    best = representation
                    continue
                current_score = (
                    representation.get("height") or 0,
                    representation.get("width") or 0,
                    representation.get("avgBitrate") or 0,
                )
                best_score = (
                    best.get("height") or 0,
                    best.get("width") or 0,
                    best.get("avgBitrate") or 0,
                )
                if current_score > best_score:
                    best = representation
        return best or {}

    def _build_video_streams(self, photo: dict[str, object]) -> list[MediaStream]:
        manifest = photo.get("manifest") or {}
        adaptation_sets = manifest.get("adaptationSet") or []
        streams: list[MediaStream] = []
        seen_urls: set[str] = set()

        for adaptation in adaptation_sets:
            if not isinstance(adaptation, dict):
                continue
            for representation in adaptation.get("representation") or []:
                if not isinstance(representation, dict):
                    continue
                stream_url = representation.get("url")
                if not stream_url or stream_url in seen_urls:
                    continue
                streams.append(
                    MediaStream(
                        url=stream_url,
                        stream_type="video",
                        container="m3u8" if str(stream_url).lower().endswith(".m3u8") else "mp4",
                        codec=representation.get("videoCodec") or representation.get("codecs"),
                        width=representation.get("width") or photo.get("width"),
                        height=representation.get("height") or photo.get("height"),
                        bitrate=normalize_kuaishou_bitrate(representation.get("avgBitrate")),
                        filesize=None,
                        quality_label=representation.get("qualityLabel"),
                    )
                )
                seen_urls.add(stream_url)

        if len(streams) > 1:
            return streams

        main_mv_urls = photo.get("mainMvUrls") or []
        video_url = next(
            (
                item.get("url")
                for item in main_mv_urls
                if isinstance(item, dict) and item.get("url")
            ),
            None,
        )
        if not video_url:
            return streams

        representation = self._extract_preferred_representation(photo)
        return [
            MediaStream(
                url=video_url,
                stream_type="video",
                container="mp4",
                codec=representation.get("videoCodec") or representation.get("codecs"),
                width=representation.get("width") or photo.get("width"),
                height=representation.get("height") or photo.get("height"),
                bitrate=normalize_kuaishou_bitrate(representation.get("avgBitrate")),
                filesize=None,
                quality_label=representation.get("qualityLabel"),
            )
        ]
