from __future__ import annotations

import contextvars
import json
import os
import re
from html import unescape
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse

import browser_cookie3
import requests
from fetchers.auth_context import current_auth

from fetchers.adapters.base import BasePlatformAdapter
from fetchers.adapters.common import ensure_supported_host, get_url_host, host_matches
from fetchers.errors import MediaProbeError
from fetchers.models import MediaFetchResult, MediaStream, SubtitleTrack

URL_PATTERN = re.compile(r"https?://[^\s]+")
INITIAL_STATE_PATTERN = re.compile(r"window\.__INITIAL_STATE__\s*=\s*(\{.*?\});", re.S)
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36"
)
CURL_USER_AGENT = "curl/8.7.1"
REQUEST_STRATEGY_ENV = "STREAMDOCK_BILIBILI_REQUEST_STRATEGY"
COMPATIBILITY_STATUSES = {403, 412}
PLAYURL_ENDPOINT = "https://api.bilibili.com/x/player/playurl"
PLAYER_V2_ENDPOINT = "https://api.bilibili.com/x/player/v2"
VIEW_ENDPOINT = "https://api.bilibili.com/x/web-interface/view"
BVID_PATTERN = re.compile(r"^/video/(BV[0-9A-Za-z]{10})/?$")
AID_PATTERN = re.compile(r"^/video/av([0-9]+)/?$", re.I)

MANUAL_COOKIE_ENV = "BILIBILI_COOKIE"
MANUAL_COOKIE_FILE_ENV = "BILIBILI_COOKIE_FILE"
MANUAL_COOKIE_OVERRIDE = contextvars.ContextVar("bilibili_manual_cookie_override", default=None)
MANUAL_COOKIE_FILE_OVERRIDE = contextvars.ContextVar("bilibili_manual_cookie_file_override", default=None)

EXPLICIT_DENIAL_MESSAGES = {
    "authentication_required": "平台要求登录",
    "verification_required": "平台要求交互验证",
    "content_entitlement_required": "当前账号无权访问该视频",
    "rate_limited": "平台请求受限",
}


def _explicit_denial(text: str, *, api_code=None, include_verification: bool = True) -> str | None:
    text = text.casefold()
    if include_verification and (api_code == -352 or any(marker in text for marker in (
        "captcha", "security verification", "verification required", "challenge required",
        "验证码", "安全验证", "人机验证", "交互验证",
    ))):
        return "verification_required"
    if api_code in (-101, -401) or any(marker in text for marker in (
        "login required", "sign in required", "not logged in", "please log in", "please login",
        "需要登录", "要求登录", "请先登录", "请登录", "未登录", "登录态已失效",
    )):
        return "authentication_required"
    if api_code in (-102, -104) or any(marker in text for marker in (
        "permission denied", "insufficient permission", "membership required", "members only",
        "无权访问", "没有权限", "权限不足", "专属内容", "仅限大会员", "会员专享",
    )):
        return "content_entitlement_required"
    if api_code in (-429, 429) or any(marker in text for marker in (
        "rate limit", "too many requests", "请求过于频繁", "请求频率", "访问频繁", "请求过频",
    )):
        return "rate_limited"
    return None


def _page_denial(html: str, *, include_button_denials: bool = False) -> str | None:
    text = html[:8192].lstrip(' \t\r\n\ufeff')
    if not text.startswith('<'):
        return _explicit_denial(text, include_verification=False) or _explicit_denial(text)
    # Strip non-visible content before looking for apparent headings or controls:
    # a JavaScript template can itself contain <title> or <button> markup.
    content = re.sub(r'<!--.*?(?:-->|$)', ' ', text, flags=re.S)
    content = re.sub(r'<(script|style)\b[^>]*>.*?(?:</\1\s*>|$)', ' ', content, flags=re.I | re.S)
    headings = ' '.join(re.findall(
        r'<(?:title|h[12])\b[^>]*>([^<]+)</(?:title|h[12])\s*>', content, flags=re.I))
    if not include_button_denials:
        content = re.sub(r'<(footer|nav|header)\b[^>]*>.*?(?:</\1\s*>|$)', ' ', content, flags=re.I | re.S)
    verification_buttons = ' '.join(re.findall(r'<button\b[^>]*>(.*?)</button\s*>', content, flags=re.I | re.S))
    button_denial = _explicit_denial(unescape(re.sub(r'<[^>]+>', ' ', verification_buttons)))
    visible = re.sub(r'<button\b[^>]*>.*?(?:</button\s*>|$)', ' ', content, flags=re.I | re.S)
    visible = unescape(re.sub(r'<[^>]+>', ' ', visible))
    # Strong visible access/limit messages outrank verification template text.
    return (_explicit_denial(visible, include_verification=False)
            or _explicit_denial(unescape(headings), include_verification=False)
            or _explicit_denial(unescape(headings))
            or _explicit_denial(visible)
            or (button_denial if include_button_denials else
                'verification_required' if button_denial == 'verification_required' else None))


def _upstream_failure(code: str, stage: str, message: str, *, retry_after: int | None = None) -> MediaProbeError:
    return MediaProbeError(
        code, stage, message, platform="bilibili", retry_after=retry_after,
        retryable=code in {"rate_limited", "network_unavailable", "network_timeout"},
        action="auth" if code in {"authentication_required", "content_entitlement_required"} else None,
    )


def _require_no_challenge(response, *, stage: str = 'metadata') -> None:
    if response.status_code not in (401, 429) and response.headers.get('CF-Mitigated', '').lower() == 'challenge':
        raise _upstream_failure('verification_required', stage, 'Bilibili 平台要求交互验证')


def _http_failure(error: Exception, *, stage: str, page_response: bool = False) -> tuple[int | None, MediaProbeError | None]:
    if not isinstance(error, requests.HTTPError) or error.response is None:
        return None, error if isinstance(error, MediaProbeError) else None
    response = error.response
    status = response.status_code
    retry_after = None
    if status == 401:
        code = "authentication_required"
    elif status == 429:
        code = "rate_limited"
    elif response.headers.get("CF-Mitigated", "").lower() == "challenge":
        code = "verification_required"
    else:
        body = response.text[:8192]
        payload = None
        if body.lstrip().startswith("{"):
            try:
                payload = json.loads(body)
            except json.JSONDecodeError:
                pass
        if isinstance(payload, dict):
            code = _explicit_denial(str(payload.get("message") or ""), api_code=payload.get("code"))
        else:
            # API routes can return the same HTML error template as webpages.
            # Class names or bundled scripts mentioning captcha are not an
            # interactive challenge; only visible denial text is meaningful.
            # An API's denied response can put the actual access requirement in
            # a visible button. Ordinary webpages may instead have a generic
            # login control while their public view API remains available.
            code = _page_denial(body, include_button_denials=not page_response)
        if code is None:
            if status in COMPATIBILITY_STATUSES:
                code = "upstream_access_rejected"
            elif status == 404:
                code = "content_unavailable"
            elif status >= 500:
                code = "network_unavailable"
            else:
                code = "parser_failed"
    if code == "rate_limited":
        raw_delay = response.headers.get("Retry-After", "")
        if raw_delay.isascii() and raw_delay.isdigit():
            retry_after = min(int(raw_delay.lstrip("0")[:6] or "0"), 86400)
    message = f"Bilibili {stage} received HTTP {status}"
    if code in EXPLICIT_DENIAL_MESSAGES:
        message = f"{message} ({EXPLICIT_DENIAL_MESSAGES[code]})"
    return status, _upstream_failure(code, stage, message, retry_after=retry_after)


def _metadata_reason(error: Exception, status: int | None) -> str:
    if status is not None:
        return f"HTTP {status}"
    if isinstance(error, json.JSONDecodeError):
        return "Invalid Bilibili metadata JSON"
    if isinstance(error, requests.RequestException) and not isinstance(error, requests.HTTPError):
        return type(error).__name__
    # Legacy errors without a response retain their text, with request details removed.
    reason = re.sub(r"https?://\S+", "[url]", str(error), flags=re.I)
    return re.sub(r"(?i)\b(?:cookie|authorization)\s*:.*|\b(?:SESSDATA|bili_jct)=[^\s;]+", "[credential]", reason)


def _business_failure(payload: object, *, endpoint: str, stage: str) -> RuntimeError:
    api_code = payload.get("code") if isinstance(payload, dict) else None
    message = str(payload.get("message") or "") if isinstance(payload, dict) else ""
    code = _explicit_denial(message, api_code=api_code)
    if code:
        return _upstream_failure(code, stage, f"Bilibili {endpoint} failed ({EXPLICIT_DENIAL_MESSAGES[code]})")
    reason = f"API code {api_code}" if isinstance(api_code, int) else "invalid response"
    return RuntimeError(f"Bilibili {endpoint} failed ({reason})")


def _ensure_bilibili_url(url: str, label: str) -> str:
    try:
        return ensure_supported_host(url, ("bilibili.com",), label)
    except ValueError:
        raise ValueError(f"Unsupported {label} host") from None


def _check_bilibili_redirect(url: str) -> None:
    path = urlparse(url).path
    if get_url_host(url) == "passport.bilibili.com" or re.search(r"/(login|signin|passport)(/|$)", path, re.I):
        raise _upstream_failure("authentication_required", "metadata", "Bilibili 平台要求登录")
    if re.search(r"/(captcha|verify|verification|challenge)(/|$)", path, re.I):
        raise _upstream_failure("verification_required", "metadata", "Bilibili 平台要求交互验证")


def _alternate_stream_urls(item: dict[str, Any], primary_url: str) -> list[str]:
    alternate_urls: list[str] = []
    for key in ("backup_url", "backupUrl"):
        urls = item.get(key)
        if not isinstance(urls, list):
            continue
        for url in urls:
            if isinstance(url, str) and get_url_host(url) and url != primary_url and url not in alternate_urls:
                alternate_urls.append(url)
                if len(alternate_urls) == 2:
                    return alternate_urls
    return alternate_urls


def _get_page_with_scoped_cookies(url: str, cookies: dict[str, str] | None, *, user_agent: str, max_redirects: int = 5):
    """Follow only Bilibili redirects before attaching cookies to the next hop."""
    current = _ensure_bilibili_url(url, "Bilibili")
    for _ in range(max_redirects + 1):
        response = requests.get(
            current,
            headers={"User-Agent": user_agent, "Referer": "https://www.bilibili.com/"},
            cookies=cookies,
            timeout=30,
            allow_redirects=False,
        )
        _require_no_challenge(response)
        if 300 <= int(getattr(response, 'status_code', 200)) < 400:
            location = str((getattr(response, 'headers', {}) or {}).get('location') or '').strip()
            if not location:
                response.raise_for_status()
                return response
            current = _ensure_bilibili_url(urljoin(current, location), "Bilibili redirect")
            _check_bilibili_redirect(current)
            continue
        return response
    raise RuntimeError('Bilibili 页面重定向次数过多')


def parse_cookie_header(raw_cookie: str) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for part in raw_cookie.split(";"):
        item = part.strip()
        if not item or "=" not in item:
            continue
        key, value = item.split("=", 1)
        key = key.strip()
        value = value.strip()
        if key:
            cookies[key] = value
    return cookies


def load_manual_cookies_for_bilibili() -> dict[str, str] | None:
    override_cookie = MANUAL_COOKIE_OVERRIDE.get()
    if isinstance(override_cookie, str) and override_cookie.strip():
        parsed = parse_cookie_header(override_cookie.strip())
        if parsed:
            return parsed

    override_cookie_file = MANUAL_COOKIE_FILE_OVERRIDE.get()
    if isinstance(override_cookie_file, str) and override_cookie_file.strip():
        try:
            content = open(override_cookie_file.strip(), "r", encoding="utf-8").read().strip()
        except OSError:
            return None
        parsed = parse_cookie_header(content)
        if parsed:
            return parsed

    profile = current_auth()
    if profile and profile.platform == 'bilibili':
        return parse_cookie_header(profile.cookie)

    raw_cookie = os.environ.get(MANUAL_COOKIE_ENV, "").strip()
    if raw_cookie:
        parsed = parse_cookie_header(raw_cookie)
        if parsed:
            return parsed

    cookie_file = os.environ.get(MANUAL_COOKIE_FILE_ENV, "").strip()
    if cookie_file:
        try:
            content = open(cookie_file, "r", encoding="utf-8").read().strip()
        except OSError:
            return None
        parsed = parse_cookie_header(content)
        if parsed:
            return parsed
    return None


def set_manual_cookie_overrides(raw_cookie: str | None = None, cookie_file: str | None = None) -> tuple[contextvars.Token, contextvars.Token]:
    return (
        MANUAL_COOKIE_OVERRIDE.set(raw_cookie),
        MANUAL_COOKIE_FILE_OVERRIDE.set(cookie_file),
    )


def reset_manual_cookie_overrides(tokens: tuple[contextvars.Token, contextvars.Token]) -> None:
    cookie_token, cookie_file_token = tokens
    MANUAL_COOKIE_OVERRIDE.reset(cookie_token)
    MANUAL_COOKIE_FILE_OVERRIDE.reset(cookie_file_token)


def try_load_browser_cookie(loader) -> Any | None:
    try:
        cookies = loader(domain_name="bilibili.com")
    except Exception:
        return None
    if cookies is None:
        return None
    try:
        if len(list(cookies)) == 0:
            return None
    except Exception:
        pass
    return cookies


def load_bilibili_cookies() -> tuple[Any | None, str | None]:
    manual_cookies = load_manual_cookies_for_bilibili()
    if manual_cookies:
        return manual_cookies, "manual"

    from deployment_security import deployment_security
    if deployment_security().server:
        return None, None
    if os.getenv('STREAMDOCK_ALLOW_DESKTOP_BROWSER_COOKIES', '0') != '1':
        return None, None

    browser_loaders = [
        ("chrome", browser_cookie3.chrome),
        ("edge", browser_cookie3.edge),
        ("brave", browser_cookie3.brave),
    ]
    for source, loader in browser_loaders:
        cookies = try_load_browser_cookie(loader)
        if cookies:
            return cookies, source
    return None, None


def extract_first_url(raw_text: str) -> str:
    match = URL_PATTERN.search(raw_text)
    if not match:
        raise ValueError("No URL found in input link text")
    return match.group(0)


def codec_rank(codec: str | None) -> int:
    if not codec:
        return 0
    lowered = codec.lower()
    if lowered.startswith("avc1"):
        return 3
    if lowered.startswith("hev1") or lowered.startswith("hvc1"):
        return 2
    if lowered.startswith("av01"):
        return 1
    return 0


class BilibiliAdapter(BasePlatformAdapter):
    platform_name = "bilibili"
    supported_hosts = ("bilibili.com", "b23.tv")
    download_user_agent = USER_AGENT

    def __init__(self) -> None:
        strategy = os.environ.get(REQUEST_STRATEGY_ENV, "auto").strip().lower()
        self.request_strategy = strategy if strategy in {"auto", "browser", "curl"} else "auto"
        self.metadata_user_agent = CURL_USER_AGENT if self.request_strategy == "curl" else USER_AGENT
        self.download_user_agent = USER_AGENT

    def can_handle(self, raw_link: str) -> bool:
        try:
            candidate = extract_first_url(raw_link)
        except ValueError:
            candidate = raw_link
        parsed = urlparse(candidate)
        host = get_url_host(candidate)
        if host_matches(host, ("b23.tv",)):
            return True
        if not host_matches(host, ("bilibili.com",)):
            return False
        return parsed.path.startswith("/video/")

    def normalize_link(self, raw_link: str) -> str:
        candidate = extract_first_url(raw_link).strip()
        parsed = urlparse(candidate)
        host = get_url_host(candidate)
        if host_matches(host, ("b23.tv",)):
            return self._resolve_short_link(candidate)
        if not (host_matches(host, ("bilibili.com",)) and parsed.path.startswith("/video/")):
            raise ValueError("Unsupported Bilibili page")
        return candidate

    def _resolve_short_link(self, url: str) -> str:
        for _ in range(6):
            response = requests.get(
                url,
                headers={"User-Agent": self.metadata_user_agent},
                timeout=30,
                allow_redirects=False,
            )
            try:
                response.raise_for_status()
            except requests.HTTPError as error:
                _, failure = _http_failure(error, stage="short-link")
                if failure:
                    raise failure from None
                raise
            location = response.headers.get("Location") if 300 <= response.status_code < 400 else None
            resolved = urljoin(url, location) if location else response.url
            if location and host_matches(get_url_host(resolved), ("b23.tv",)):
                url = resolved
                continue
            _ensure_bilibili_url(resolved, "Bilibili short link target")
            _check_bilibili_redirect(resolved)
            if not urlparse(resolved).path.startswith("/video/"):
                raise ValueError("Unsupported Bilibili short link target")
            return resolved
        raise ValueError("Bilibili 短链重定向次数过多")

    def fetch_media(self, normalized_link: str) -> MediaFetchResult:
        _ensure_bilibili_url(normalized_link, "Bilibili")
        requested_page = parse_qs(urlparse(normalized_link).query, keep_blank_values=True).get("p")
        page_number = None
        if requested_page:
            try:
                page_number = int(requested_page[0])
            except ValueError:
                raise ValueError("Bilibili 分 P 参数 p 必须为正整数") from None
            if page_number < 1:
                raise ValueError("Bilibili 分 P 参数 p 必须为正整数")

        cookies, cookie_source = load_bilibili_cookies()
        video_data, final_url, metadata_user_agent, page_failure = self._fetch_metadata(normalized_link, cookies=cookies)
        if page_failure is not None:
            capture_strategy = "api-view-fallback"
        else:
            capture_strategy = "web-playurl-cookie" if cookies else "web-playurl"
        bvid = video_data.get("bvid")
        cid = video_data.get("cid")
        pages = video_data.get("pages") or []
        if page_number is not None:
            if page_number > len(pages):
                raise ValueError("Bilibili 分 P 参数 p 超出视频分集范围")
            cid = pages[page_number - 1].get("cid")
        elif cid is None:
            if pages:
                cid = pages[0].get("cid")
        if not bvid or cid is None:
            raise RuntimeError("Failed to extract Bilibili bvid/cid from page state")

        playurl_payload = self._fetch_playurl(
            bvid=bvid, cid=cid, referer=final_url, cookies=cookies, user_agent=metadata_user_agent,
        )
        dash = (playurl_payload.get("dash") or {})
        video_streams = self._build_video_streams(
            dash.get("video") or [],
            playurl_payload.get("accept_quality") or [],
            playurl_payload.get("accept_description") or [],
        )
        audio_streams = self._build_audio_streams(dash.get("audio") or [])
        stream_layout = "dash"
        if not video_streams:
            durl_items = playurl_payload.get("durl") or []
            self._reject_truncated_preview(
                durl_items=durl_items,
                expected_duration_ms=playurl_payload.get("timelength"),
                is_upower_exclusive=bool(video_data.get("is_upower_exclusive")),
            )
            video_streams = self._build_progressive_streams(
                durl_items,
                quality=playurl_payload.get("quality"),
                support_formats=playurl_payload.get("support_formats") or [],
                container=playurl_payload.get("format"),
            )
            stream_layout = "progressive"
        subtitle_tracks = self._fetch_subtitle_tracks(
            bvid=bvid, cid=cid, referer=final_url, cookies=cookies, user_agent=metadata_user_agent,
        )
        if not video_streams:
            raise RuntimeError("No Bilibili video streams found in playurl response")
        if stream_layout == "dash" and not audio_streams:
            raise RuntimeError("No Bilibili audio streams found in playurl response")

        preferred_video = max(
            video_streams,
            key=lambda stream: (
                self._quality_value(stream),
                stream.width or 0,
                stream.height or 0,
                codec_rank(stream.codec),
                stream.bitrate or 0,
            ),
        )
        preferred_audio = (
            max(audio_streams, key=lambda stream: (stream.bitrate or 0, stream.quality_label or ""))
            if audio_streams
            else None
        )

        return MediaFetchResult(
            platform=self.platform_name,
            content_type="video",
            title=video_data.get("title") or "bilibili_video",
            source_url=normalized_link,
            final_url=final_url,
            cover_url=video_data.get("pic"),
            author=(video_data.get("owner") or {}).get("name"),
            video_streams=video_streams,
            audio_streams=audio_streams,
            preferred_video=preferred_video,
            preferred_audio=preferred_audio,
            subtitle_tracks=subtitle_tracks,
            metadata={
                "capture_strategy": capture_strategy,
                "metadata_fallback_reason": page_failure,
                "metadata_request_strategy": "curl" if metadata_user_agent == CURL_USER_AGENT else "browser",
                "cookie_source": cookie_source,
                "media_kind": "video",
                "stream_layout": stream_layout,
                "bvid": bvid,
                "cid": cid,
                "content_scope": 'interactive-node' if ((video_data.get('rights') or {}).get('is_stein_gate') or video_data.get('stein_guide')) else 'selected-page',
                "scope_warning": '互动视频仅导出当前节点，未包含其他剧情分支' if ((video_data.get('rights') or {}).get('is_stein_gate') or video_data.get('stein_guide')) else ('仅导出当前分 P，未包含其他分 P' if len(pages) > 1 else None),
            },
            request_user_agent=self.download_user_agent,
        )

    def _fetch_metadata(self, normalized_link: str, *, cookies) -> tuple[dict[str, Any], str, str, str | None]:
        path = urlparse(normalized_link).path
        can_use_view_api = BVID_PATTERN.fullmatch(path) or AID_PATTERN.fullmatch(path)
        user_agent = self.metadata_user_agent
        causes: list[str] = []
        final_url = normalized_link
        retry_api_only = False
        while True:
            strategy = "curl" if user_agent == CURL_USER_AGENT else "browser"
            if not retry_api_only:
                try:
                    response = _get_page_with_scoped_cookies(normalized_link, cookies, user_agent=user_agent)
                    response.raise_for_status()
                    final_url = _ensure_bilibili_url(response.url, "Bilibili redirect")
                    _check_bilibili_redirect(final_url)
                    data = self._extract_page_metadata(response.text)
                    return data, final_url, user_agent, None
                except (requests.RequestException, RuntimeError, json.JSONDecodeError) as error:
                    page_status, page_failure = _http_failure(error, stage="metadata", page_response=True)
                    page_reason = _metadata_reason(error, page_status)
                    causes.append(f"{strategy} web-page: {page_reason}")
                    # A webpage challenge is scoped to the page route. A separate
                    # public view API may still serve the requested video's data;
                    # that API's own verification/auth/limit denials remain fatal.
                    page_verification = bool(page_failure and page_failure.code == 'verification_required')
                    if page_failure and (not can_use_view_api or (
                            page_failure.code in EXPLICIT_DENIAL_MESSAGES and not page_verification)):
                        page_failure.causes = causes
                        raise page_failure from None
                    if not can_use_view_api:
                        raise
                    if page_verification:
                        final_url = normalized_link

            try:
                data = self._fetch_via_view_api(normalized_link, cookies=cookies, user_agent=user_agent)
                return data, final_url, user_agent, page_reason
            except (requests.RequestException, RuntimeError, json.JSONDecodeError) as error:
                api_status, api_failure = _http_failure(error, stage="metadata")
                api_reason = _metadata_reason(error, api_status)
                causes.append(f"{strategy} api-view-fallback: {api_reason}")
                if (
                    self.request_strategy == "auto"
                    and user_agent == USER_AGENT
                    and api_status in COMPATIBILITY_STATUSES
                    and api_failure and api_failure.code == "upstream_access_rejected"
                ):
                    # Retry only the independently rejected API. Replaying the
                    # page adds no metadata and could revisit a real page gate.
                    user_agent = CURL_USER_AGENT
                    retry_api_only = True
                    continue
                if api_failure:
                    api_failure.causes = causes
                    raise api_failure from None
                if page_status is not None or len(causes) > 2:
                    failure = _upstream_failure("parser_failed", "metadata", "Bilibili metadata acquisition failed")
                    failure.causes = causes
                    raise failure from None
                raise RuntimeError(
                    f"Bilibili metadata acquisition failed: web-page: {page_reason}; api-view-fallback: {api_reason}"
                ) from None

    def _extract_page_metadata(self, html: str) -> dict[str, Any]:
        try:
            initial_state = self._extract_initial_state(html)
            if not isinstance(initial_state, dict):
                raise RuntimeError("Invalid Bilibili initial state JSON")
            video_data = initial_state.get("videoData") or {}
            if not isinstance(video_data, dict) or not video_data.get("bvid") or not (
                video_data.get("cid") or video_data.get("pages")
            ):
                raise RuntimeError("Failed to extract Bilibili bvid/cid from page state")
        except (RuntimeError, json.JSONDecodeError):
            code = _page_denial(html)
            if code:
                raise _upstream_failure(code, "metadata", f"Bilibili {EXPLICIT_DENIAL_MESSAGES[code]}") from None
            raise
        return video_data

    def _extract_initial_state(self, html: str) -> dict[str, Any]:
        match = INITIAL_STATE_PATTERN.search(html)
        if not match:
            raise RuntimeError("Failed to locate Bilibili initial state JSON")
        return json.loads(match.group(1))

    def _fetch_via_view_api(self, normalized_link: str, *, cookies=None, user_agent: str | None = None) -> dict[str, Any]:
        """Fetch video metadata only; reuse the existing playurl/download path."""
        _ensure_bilibili_url(normalized_link, "Bilibili")
        path = urlparse(normalized_link).path
        bv_match = BVID_PATTERN.fullmatch(path)
        av_match = AID_PATTERN.fullmatch(path)
        if bv_match:
            params = {"bvid": bv_match.group(1)}
        elif av_match:
            params = {"aid": av_match.group(1)}
        else:
            raise ValueError("Unsupported Bilibili video identifier")
        response = requests.get(
            VIEW_ENDPOINT,
            params=params,
            headers={"User-Agent": user_agent or self.metadata_user_agent, "Referer": normalized_link},
            cookies=cookies,
            timeout=30,
            allow_redirects=False,
        )
        response.raise_for_status()
        if 300 <= response.status_code < 400:
            raise RuntimeError("Bilibili view API returned an unexpected redirect")
        _require_no_challenge(response)
        payload = response.json()
        if not isinstance(payload, dict) or payload.get("code") != 0:
            raise _business_failure(payload, endpoint="view API", stage="metadata")
        data = payload.get("data")
        if not isinstance(data, dict) or not data.get("bvid"):
            raise RuntimeError("Bilibili view API returned invalid video metadata")
        if bv_match and data["bvid"] != bv_match.group(1):
            raise RuntimeError("Bilibili view API returned a different bvid")
        pages = data.get("pages") or []
        if not isinstance(pages, list) or any(not isinstance(page, dict) for page in pages):
            raise RuntimeError("Bilibili view API returned invalid pages")
        if not data.get("cid") and not any(page.get("cid") for page in pages):
            raise RuntimeError("Bilibili view API returned no cid")
        return data

    def _fetch_playurl(self, *, bvid: str, cid: int, referer: str, cookies=None, user_agent: str | None = None) -> dict[str, Any]:
        response = requests.get(
            PLAYURL_ENDPOINT,
            params={
                "bvid": bvid,
                "cid": str(cid),
                "qn": "127",
                "fnval": "4048",
                "fourk": "1",
            },
            headers={
                "User-Agent": user_agent or self.metadata_user_agent,
                "Referer": referer,
            },
            cookies=cookies,
            timeout=30,
            allow_redirects=False,
        )
        try:
            response.raise_for_status()
        except requests.HTTPError as error:
            _, failure = _http_failure(error, stage="playurl")
            if failure:
                raise failure from None
            raise
        if 300 <= getattr(response, "status_code", 200) < 400:
            raise RuntimeError("Bilibili playurl API returned an unexpected redirect")
        payload = response.json()
        if not isinstance(payload, dict) or payload.get("code") != 0:
            raise _business_failure(payload, endpoint="playurl API", stage="playurl")
        return payload.get("data") or {}

    def _fetch_subtitle_tracks(self, *, bvid: str, cid: int, referer: str, cookies=None, user_agent: str | None = None) -> list[SubtitleTrack]:
        try:
            response = requests.get(
                PLAYER_V2_ENDPOINT,
                params={"bvid": bvid, "cid": str(cid)},
                headers={"User-Agent": user_agent or self.metadata_user_agent, "Referer": referer},
                cookies=cookies,
                timeout=30,
                allow_redirects=False,
            )
            response.raise_for_status()
            payload = response.json()
        except Exception:
            return []
        if payload.get("code") != 0:
            return []
        raw_tracks = (((payload.get("data") or {}).get("subtitle") or {}).get("subtitles") or [])
        tracks: list[SubtitleTrack] = []
        for item in raw_tracks:
            url = item.get("subtitle_url") or item.get("subtitleUrl")
            if not url:
                continue
            if str(url).startswith("//"):
                url = f"https:{url}"
            tracks.append(
                SubtitleTrack(
                    url=str(url),
                    language=item.get("lan") or item.get("language"),
                    label=item.get("lan_doc") or item.get("lanDoc") or item.get("title"),
                    format="json",
                    source="bilibili-player-v2",
                )
            )
        return tracks

    def _build_video_streams(
        self,
        raw_streams: list[dict[str, Any]],
        accept_quality: list[int],
        accept_description: list[str],
    ) -> list[MediaStream]:
        quality_map = dict(zip(accept_quality, accept_description))
        streams: list[MediaStream] = []
        for item in raw_streams:
            stream_url = item.get("base_url") or item.get("baseUrl")
            if not stream_url:
                continue
            quality_id = item.get("id")
            streams.append(
                MediaStream(
                    url=stream_url,
                    stream_type="video",
                    container="mp4",
                    codec=item.get("codecs"),
                    width=item.get("width"),
                    height=item.get("height"),
                    bitrate=item.get("bandwidth"),
                    filesize=item.get("size"),
                    quality_label=quality_map.get(quality_id, str(quality_id) if quality_id is not None else None),
                    alternate_urls=_alternate_stream_urls(item, stream_url),
                )
            )
        return streams

    def _build_audio_streams(self, raw_streams: list[dict[str, Any]]) -> list[MediaStream]:
        streams: list[MediaStream] = []
        for item in raw_streams:
            stream_url = item.get("base_url") or item.get("baseUrl")
            if not stream_url:
                continue
            streams.append(
                MediaStream(
                    url=stream_url,
                    stream_type="audio",
                    container="m4a",
                    codec=item.get("codecs"),
                    bitrate=item.get("bandwidth"),
                    filesize=item.get("size"),
                    quality_label=str(item.get("id")) if item.get("id") is not None else None,
                    alternate_urls=_alternate_stream_urls(item, stream_url),
                )
            )
        return streams

    def _build_progressive_streams(
        self,
        raw_streams: list[dict[str, Any]],
        *,
        quality: int | None,
        support_formats: list[dict[str, Any]],
        container: str | None,
    ) -> list[MediaStream]:
        # A durl entry is a muxed file (video + audio), unlike separate DASH tracks.
        # Multiple entries represent byte-independent media segments and need a concat
        # pipeline, so do not expose only the first segment as if it were complete.
        if len(raw_streams) != 1:
            return []
        item = raw_streams[0]
        stream_url = item.get("url")
        if not stream_url:
            return []
        format_info = next(
            (entry for entry in support_formats if entry.get("quality") == quality),
            {},
        )
        quality_label = (
            format_info.get("new_description")
            or format_info.get("display_desc")
            or (str(quality) if quality is not None else None)
        )
        return [
            MediaStream(
                url=str(stream_url),
                stream_type="video",
                container=str(container or "mp4").split(",", 1)[0],
                filesize=item.get("size"),
                quality_label=quality_label,
                alternate_urls=_alternate_stream_urls(item, stream_url),
            )
        ]

    def _reject_truncated_preview(
        self,
        *,
        durl_items: list[dict[str, Any]],
        expected_duration_ms: int | None,
        is_upower_exclusive: bool,
    ) -> None:
        try:
            expected = int(expected_duration_ms or 0)
            available = sum(int(item.get("length") or 0) for item in durl_items)
        except (TypeError, ValueError):
            return
        if expected <= 0 or available <= 0 or available >= expected * 0.9:
            return
        available_seconds = max(1, round(available / 1000))
        expected_seconds = max(1, round(expected / 1000))
        if is_upower_exclusive:
            raise RuntimeError(
                "Bilibili UP 主专属内容未解锁："
                f"当前登录态仅返回 {available_seconds} 秒试看流，完整视频约 {expected_seconds} 秒，无权访问完整资源"
            )
        raise RuntimeError(
            "Bilibili 仅返回了截断的试看流："
            f"可用 {available_seconds} 秒，完整视频约 {expected_seconds} 秒，需要登录态或内容权限"
        )

    def _quality_value(self, stream: MediaStream) -> int:
        if not stream.quality_label:
            return 0
        match = re.search(r"(\d+)", stream.quality_label)
        if match:
            return int(match.group(1))
        return 0
