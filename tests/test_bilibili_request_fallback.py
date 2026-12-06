import json

import pytest
import requests

from fetchers.adapters.bilibili import (
    BilibiliAdapter,
    PLAYER_V2_ENDPOINT,
    PLAYURL_ENDPOINT,
    USER_AGENT,
    VIEW_ENDPOINT,
    _http_failure,
    reset_manual_cookie_overrides,
    set_manual_cookie_overrides,
)
from fetchers.errors import MediaProbeError


VIDEO_ID = 'BV1xx411c7mD'
URL = f'https://www.bilibili.com/video/{VIDEO_ID}/?p=2'
SHORT_URL = 'https://b23.tv/a1b2c3'
CURL_UA = 'curl/8.7.1'
VIDEO_DATA = {'bvid': VIDEO_ID, 'cid': 101, 'title': 'Fixture', 'pages': [{'cid': 101}, {'cid': 202}]}
PLAYBACK_DATA = {
    'dash': {
        'video': [{'base_url': 'https://cdn.example.test/video.m4s', 'id': 80, 'height': 1080}],
        'audio': [{'base_url': 'https://cdn.example.test/audio.m4s', 'id': 30280}],
    },
}
SIGNED_VALUE = 'privateSignedValue'
COOKIE_VALUE = 'local-session-token'
# Reduced from the real HTTP412 API body captured during round4. The only
# occurrences of captcha are presentation classes, not an interactive prompt.
SECURITY_POLICY_HTML = '''<!doctype html><html><head>
<title>出错啦! - bilibili.com</title>
<style>.captcha-content { display:none }.captcha-img { width: 100% }</style>
</head><body><div class="captcha-content"><img class="captcha-img"></div>
<p>错误号: 412</p><p>由于触发哔哩哔哩安全风控策略，该次访问请求被拒绝。</p>
</body></html>'''


def response(url, *, status=200, body='', payload=None, headers=None):
    result = requests.Response()
    result.url = url
    result.status_code = status
    result.headers.update(headers or {})
    result.encoding = 'utf-8'
    result._content = (json.dumps(payload) if payload is not None else body).encode('utf-8')
    return result


def video_page():
    return response(URL, body=f'window.__INITIAL_STATE__={json.dumps({"videoData": VIDEO_DATA})};')


def view_metadata():
    return response(VIEW_ENDPOINT, payload={'code': 0, 'data': VIDEO_DATA})


def playurl(data=PLAYBACK_DATA):
    return response(PLAYURL_ENDPOINT, payload={'code': 0, 'data': data})


def subtitles():
    return response(PLAYER_V2_ENDPOINT, payload={'code': 0, 'data': {'subtitle': {'subtitles': []}}})


@pytest.fixture
def transport(monkeypatch):
    monkeypatch.delenv('STREAMDOCK_BILIBILI_REQUEST_STRATEGY', raising=False)
    cookie_tokens = set_manual_cookie_overrides(f'SESSDATA={COOKIE_VALUE}; bili_jct=csrf-fixture')
    calls = []

    def arrange(*responses):
        remaining = iter(responses)

        def get(url, **kwargs):
            calls.append((url, kwargs))
            result = next(remaining)
            if isinstance(result, Exception):
                raise result
            return result

        monkeypatch.setattr('fetchers.adapters.bilibili.requests.get', get)
        return calls

    try:
        yield arrange
    finally:
        reset_manual_cookie_overrides(cookie_tokens)


def request_sequence(calls):
    return [(url, kwargs['headers']['User-Agent']) for url, kwargs in calls]


def test_auto_retries_metadata_once_with_curl_and_preserves_credentials_and_part(transport):
    calls = transport(response(URL, status=412), response(VIEW_ENDPOINT, status=403),
                      view_metadata(), playurl(), subtitles())

    result = BilibiliAdapter().fetch_media(URL)

    assert request_sequence(calls) == [
        (URL, USER_AGENT), (VIEW_ENDPOINT, USER_AGENT), (VIEW_ENDPOINT, CURL_UA),
        (PLAYURL_ENDPOINT, CURL_UA), (PLAYER_V2_ENDPOINT, CURL_UA),
    ]
    assert all(call['cookies'] == {'SESSDATA': COOKIE_VALUE, 'bili_jct': 'csrf-fixture'} for _, call in calls)
    assert calls[2][1]['headers']['Referer'] == URL
    assert calls[3][1]['params']['cid'] == calls[4][1]['params']['cid'] == '202'
    assert result.metadata['capture_strategy'] == 'api-view-fallback'
    assert result.metadata['cid'] == 202
    assert result.request_user_agent == USER_AGENT
    assert result.metadata['metadata_request_strategy'] == 'curl'


def test_successful_browser_request_uses_no_extra_metadata_attempts(transport):
    calls = transport(video_page(), playurl(), subtitles())

    result = BilibiliAdapter().fetch_media(URL)

    assert request_sequence(calls) == [(URL, USER_AGENT), (PLAYURL_ENDPOINT, USER_AGENT), (PLAYER_V2_ENDPOINT, USER_AGENT)]
    assert result.request_user_agent == USER_AGENT


def test_api_policy_html_with_captcha_classes_is_an_ordinary_access_rejection():
    denied = response(VIEW_ENDPOINT, status=412, body=SECURITY_POLICY_HTML)
    with pytest.raises(requests.HTTPError) as caught:
        denied.raise_for_status()

    status, failure = _http_failure(caught.value, stage='metadata')

    assert status == 412
    assert failure.code == 'upstream_access_rejected'


def test_auto_recovers_page_200_parse_failure_with_api_only_compatibility(transport):
    empty_page = response(URL, body='window.__INITIAL_STATE__={"videoData":{}};')
    calls = transport(empty_page, response(VIEW_ENDPOINT, status=412, body=SECURITY_POLICY_HTML),
                      view_metadata(), playurl(), subtitles())

    result = BilibiliAdapter().fetch_media(URL)

    assert result.title == 'Fixture'
    assert result.metadata['cid'] == 202
    assert result.metadata['capture_strategy'] == 'api-view-fallback'
    assert result.metadata['metadata_request_strategy'] == 'curl'
    assert result.request_user_agent == USER_AGENT
    assert request_sequence(calls) == [(URL, USER_AGENT), (VIEW_ENDPOINT, USER_AGENT),
                                       (VIEW_ENDPOINT, CURL_UA), (PLAYURL_ENDPOINT, CURL_UA),
                                       (PLAYER_V2_ENDPOINT, CURL_UA)]
    assert calls[2][1]['params'] == {'bvid': VIDEO_ID}
    assert calls[3][1]['params']['cid'] == '202'


def test_browser_strategy_keeps_existing_view_fallback_and_disables_curl_retry(monkeypatch, transport):
    monkeypatch.setenv('STREAMDOCK_BILIBILI_REQUEST_STRATEGY', 'browser')
    calls = transport(response(URL, status=412), response(VIEW_ENDPOINT, status=403))

    with pytest.raises(MediaProbeError) as caught:
        BilibiliAdapter().fetch_media(URL)

    assert caught.value.code == 'upstream_access_rejected'
    assert request_sequence(calls) == [(URL, USER_AGENT), (VIEW_ENDPOINT, USER_AGENT)]


def test_curl_strategy_applies_to_short_link_and_stays_local_to_adapter(monkeypatch, transport):
    browser_adapter = BilibiliAdapter()
    monkeypatch.setenv('STREAMDOCK_BILIBILI_REQUEST_STRATEGY', 'curl')
    curl_adapter = BilibiliAdapter()
    calls = transport(response(URL), video_page(), playurl(), subtitles(), video_page(), playurl(), subtitles())

    assert curl_adapter.fetch_media(curl_adapter.normalize_link(SHORT_URL)).request_user_agent == USER_AGENT
    assert browser_adapter.fetch_media(URL).request_user_agent == USER_AGENT

    assert request_sequence(calls) == [
        (SHORT_URL, CURL_UA), (URL, CURL_UA), (PLAYURL_ENDPOINT, CURL_UA), (PLAYER_V2_ENDPOINT, CURL_UA),
        (URL, USER_AGENT), (PLAYURL_ENDPOINT, USER_AGENT), (PLAYER_V2_ENDPOINT, USER_AGENT),
    ]


def test_successful_retry_does_not_change_future_fetches_on_same_adapter(transport):
    calls = transport(response(URL, status=403), response(VIEW_ENDPOINT, status=412), view_metadata(),
                      playurl(), subtitles(), video_page(), playurl(), subtitles())
    adapter = BilibiliAdapter()

    assert adapter.fetch_media(URL).request_user_agent == USER_AGENT
    assert adapter.fetch_media(URL).request_user_agent == USER_AGENT
    assert request_sequence(calls)[5:] == [(URL, USER_AGENT), (PLAYURL_ENDPOINT, USER_AGENT), (PLAYER_V2_ENDPOINT, USER_AGENT)]


@pytest.mark.parametrize(('status', 'body', 'expected_code'), [
    (401, '', 'authentication_required'),
    (429, '', 'rate_limited'),
    (412, '请先登录后再继续', 'authentication_required'),
    (403, '当前账号没有权限访问该视频', 'content_entitlement_required'),
    (403, '<html><body><div>请先登录后再继续</div></body></html>', 'authentication_required'),
    (403, '<html><body><div>当前账号没有权限访问该视频</div></body></html>', 'content_entitlement_required'),
    (412, '<html><p>请求过于频繁，请稍后再试</p></html>', 'rate_limited'),
    (412, '<html><title>安全验证</title><div>请先登录后再继续</div></html>', 'authentication_required'),
])
def test_explicit_page_denials_stop_metadata_search(transport, status, body, expected_code):
    calls = transport(response(URL, status=status, body=body))

    with pytest.raises(MediaProbeError) as caught:
        BilibiliAdapter().fetch_media(URL)

    assert caught.value.code == expected_code
    assert request_sequence(calls) == [(URL, USER_AGENT)]


@pytest.mark.parametrize(('status', 'body', 'headers'), [
    (403, '<title>CAPTCHA verification required</title>', {}),
    (412, '<title>安全验证</title>', {}),
    (200, '<title>人机验证</title>', {}),
    (200, '<html>Please wait</html>', {'CF-Mitigated': 'challenge'}),
])
def test_page_verification_allows_independent_public_view_api(transport, status, body, headers):
    calls = transport(response(URL, status=status, body=body, headers=headers),
                      view_metadata(), playurl(), subtitles())
    result = BilibiliAdapter().fetch_media(URL)
    assert result.metadata['capture_strategy'] == 'api-view-fallback'
    assert result.request_user_agent == USER_AGENT
    assert request_sequence(calls) == [(URL, USER_AGENT), (VIEW_ENDPOINT, USER_AGENT),
                                       (PLAYURL_ENDPOINT, USER_AGENT), (PLAYER_V2_ENDPOINT, USER_AGENT)]


def test_page_verification_then_rejected_view_api_uses_bounded_metadata_compatibility(transport):
    calls = transport(response(URL, body='<title>安全验证</title>'),
                      response(VIEW_ENDPOINT, status=403), view_metadata(), playurl(), subtitles())
    result = BilibiliAdapter().fetch_media(URL)
    assert result.metadata['metadata_request_strategy'] == 'curl'
    assert result.request_user_agent == USER_AGENT
    assert request_sequence(calls) == [(URL, USER_AGENT), (VIEW_ENDPOINT, USER_AGENT),
                                       (VIEW_ENDPOINT, CURL_UA), (PLAYURL_ENDPOINT, CURL_UA),
                                       (PLAYER_V2_ENDPOINT, CURL_UA)]


def test_login_redirect_stops_before_sending_cookies_to_login_page(transport):
    calls = transport(response(URL, status=302, headers={'Location': 'https://passport.bilibili.com/login'}))

    with pytest.raises(MediaProbeError) as caught:
        BilibiliAdapter().fetch_media(URL)

    assert caught.value.code == 'authentication_required'
    assert request_sequence(calls) == [(URL, USER_AGENT)]


@pytest.mark.parametrize(('status', 'payload', 'expected_code'), [
    (200, {'code': -101, 'message': '账号未登录'}, 'authentication_required'),
    (412, {'code': -101, 'message': '账号未登录'}, 'authentication_required'),
    (429, None, 'rate_limited'),
    (503, None, 'network_unavailable'),
])
def test_view_api_retries_only_eligible_http_denials(transport, status, payload, expected_code):
    calls = transport(response(URL, status=403), response(VIEW_ENDPOINT, status=status, payload=payload))

    with pytest.raises(MediaProbeError) as caught:
        BilibiliAdapter().fetch_media(URL)

    assert caught.value.code == expected_code
    assert request_sequence(calls) == [(URL, USER_AGENT), (VIEW_ENDPOINT, USER_AGENT)]


def test_status_like_text_without_http_response_does_not_trigger_compatibility_retry(transport):
    calls = transport(requests.HTTPError('412 page'), requests.HTTPError('403 API'))

    with pytest.raises(RuntimeError, match='web-page: 412 page; api-view-fallback: 403 API'):
        BilibiliAdapter().fetch_media(URL)

    assert request_sequence(calls) == [(URL, USER_AGENT), (VIEW_ENDPOINT, USER_AGENT)]


def test_metadata_exhaustion_retains_safe_statuses_from_both_attempts(transport):
    signed_url = f'{VIEW_ENDPOINT}?sig={SIGNED_VALUE}'
    denial_body = f'Cookie: SESSDATA={COOKIE_VALUE}'
    calls = transport(response(URL, status=412), response(signed_url, status=403, body=denial_body),
                      response(signed_url, status=412, body=denial_body))

    with pytest.raises(MediaProbeError) as caught:
        BilibiliAdapter().fetch_media(URL)

    error = caught.value
    assert error.stage == 'metadata'
    assert error.causes == [
        'browser web-page: HTTP 412', 'browser api-view-fallback: HTTP 403',
        'curl api-view-fallback: HTTP 412',
    ]
    assert SIGNED_VALUE not in str(error) + str(error.causes)
    assert COOKIE_VALUE not in str(error) + str(error.causes)
    assert request_sequence(calls) == [(URL, USER_AGENT), (VIEW_ENDPOINT, USER_AGENT), (VIEW_ENDPOINT, CURL_UA)]


def test_playback_permission_failure_after_retry_never_restarts_metadata(transport):
    calls = transport(response(URL, status=412), response(VIEW_ENDPOINT, status=403), view_metadata(),
                      response(PLAYURL_ENDPOINT, payload={'code': -403, 'message': '无权访问该视频'}))

    with pytest.raises(RuntimeError, match='playurl.*无权访问'):
        BilibiliAdapter().fetch_media(URL)

    assert request_sequence(calls) == [(URL, USER_AGENT), (VIEW_ENDPOINT, USER_AGENT), (VIEW_ENDPOINT, CURL_UA), (PLAYURL_ENDPOINT, CURL_UA)]


def test_api_redirect_does_not_forward_cookie_to_untrusted_host(transport):
    calls = transport(video_page(), response(PLAYURL_ENDPOINT, status=302, headers={'Location': 'https://example.invalid/collect'}))

    with pytest.raises(RuntimeError, match='playurl.*redirect'):
        BilibiliAdapter().fetch_media(URL)

    assert calls[-1][1]['allow_redirects'] is False
    assert request_sequence(calls) == [(URL, USER_AGENT), (PLAYURL_ENDPOINT, USER_AGENT)]


def test_dash_streams_keep_two_distinct_signed_alternates_in_provider_order(transport):
    video_url = 'https://cdn.example.test/video.m4s'
    video_backup = 'https://edge.example.test/video.m4s?a=Z%2B&b=2'
    video_backup_2 = 'https://edge.example.test/video.m4s?b=2&a=Z%2B'
    audio_backup = 'https://edge.example.test/audio.m4s?a=X%3F&b=1'
    playback = {'dash': {
        'video': [{'baseUrl': video_url, 'backup_url': [video_url, video_backup, video_backup, video_backup_2,
                                                       'https://another.example.test/video.m4s']}],
        'audio': [{'base_url': 'https://cdn.example.test/audio.m4s', 'backupUrl': [None, '', audio_backup]}],
    }}
    transport(video_page(), playurl(playback), subtitles())

    result = BilibiliAdapter().fetch_media(URL)

    assert result.preferred_video.alternate_urls == [video_backup, video_backup_2]
    assert result.preferred_audio.alternate_urls == [audio_backup]


def test_progressive_stream_keeps_api_backup_url(transport):
    backup = 'https://edge.example.test/media.mp4?sig=X%2f%2b&part=2'
    playback = {'format': 'mp4', 'quality': 80, 'timelength': 40000, 'durl': [{
        'url': 'https://cdn.example.test/media.mp4', 'length': 40000, 'backup_url': [backup],
    }]}
    transport(video_page(), playurl(playback), subtitles())

    result = BilibiliAdapter().fetch_media(URL)

    assert result.preferred_video.alternate_urls == [backup]


def test_ordinary_login_button_does_not_block_view_api_fallback(transport):
    page = response(URL, body='<title>Bilibili</title><header><button>请登录</button></header>')
    calls = transport(page, view_metadata(), playurl(), subtitles())

    result = BilibiliAdapter().fetch_media(URL)

    assert result.request_user_agent == USER_AGENT
    assert request_sequence(calls) == [(URL, USER_AGENT), (VIEW_ENDPOINT, USER_AGENT),
                                       (PLAYURL_ENDPOINT, USER_AGENT), (PLAYER_V2_ENDPOINT, USER_AGENT)]


def test_ordinary_body_login_button_does_not_block_view_api_fallback(transport):
    page = response(URL, body='<html><title>Bilibili</title><main><button>请登录</button></main></html>')
    calls = transport(page, view_metadata(), playurl(), subtitles())

    result = BilibiliAdapter().fetch_media(URL)

    assert result.request_user_agent == USER_AGENT
    assert request_sequence(calls) == [(URL, USER_AGENT), (VIEW_ENDPOINT, USER_AGENT),
                                       (PLAYURL_ENDPOINT, USER_AGENT), (PLAYER_V2_ENDPOINT, USER_AGENT)]


@pytest.mark.parametrize(('prompt', 'expected_code', 'retry_after'), [
    ('请先登录', 'authentication_required', None),
    ('权限不足', 'content_entitlement_required', None),
    ('请求过于频繁', 'rate_limited', 17),
])
def test_view_api_visible_button_denials_stop_before_compatibility(transport, prompt, expected_code, retry_after):
    denied = response(VIEW_ENDPOINT, status=403,
                      body=f'<html><title>Denied</title><button>{prompt}</button></html>',
                      headers={'Retry-After': '17'})
    # A later success is available so an incorrect retry cannot hide behind an
    # exhausted transport fixture. The denial must terminate this operation.
    calls = transport(response(URL, status=403), denied, view_metadata(), playurl(), subtitles())

    with pytest.raises(MediaProbeError) as caught:
        BilibiliAdapter().fetch_media(URL)

    assert caught.value.code == expected_code
    assert caught.value.retry_after == retry_after
    assert request_sequence(calls) == [(URL, USER_AGENT), (VIEW_ENDPOINT, USER_AGENT)]


@pytest.mark.parametrize('noise', [
    '<script>const messages = {captcha: "验证码"};</script>',
    '<footer>遇到问题可尝试安全验证</footer>',
])
def test_default_auto_uses_view_api_when_412_template_mentions_verification(transport, noise):
    page = response(URL, status=412, body='<html><title>出错啦 - 哔哩哔哩</title>' + noise + '</html>')
    calls = transport(page, view_metadata(), playurl(), subtitles())
    result = BilibiliAdapter().fetch_media(URL)
    assert result.metadata['capture_strategy'] == 'api-view-fallback'
    assert result.request_user_agent == USER_AGENT
    assert request_sequence(calls) == [(URL, USER_AGENT), (VIEW_ENDPOINT, USER_AGENT),
                                       (PLAYURL_ENDPOINT, USER_AGENT), (PLAYER_V2_ENDPOINT, USER_AGENT)]


def test_default_auto_keeps_api_verification_denial_after_generic_412(transport):
    calls = transport(response(URL, status=412, body='<html><script>"验证码"</script></html>'),
                      response(VIEW_ENDPOINT, payload={'code': -352, 'message': '风控校验失败'}))
    with pytest.raises(MediaProbeError) as caught:
        BilibiliAdapter().fetch_media(URL)
    assert caught.value.code == 'verification_required'
    assert request_sequence(calls) == [(URL, USER_AGENT), (VIEW_ENDPOINT, USER_AGENT)]


@pytest.mark.parametrize('prompt', [
    '<div>请完成安全验证后重试</div>',
    '<button>点击完成安全验证</button>',
])
def test_view_api_visible_body_verification_stops_metadata_search(transport, prompt):
    calls = transport(response(URL, status=412), response(VIEW_ENDPOINT, status=403,
                      body='<html><title>Denied</title>' + prompt + '</html>'))
    with pytest.raises(MediaProbeError) as caught:
        BilibiliAdapter().fetch_media(URL)
    assert caught.value.code == 'verification_required'
    assert request_sequence(calls) == [(URL, USER_AGENT), (VIEW_ENDPOINT, USER_AGENT)]


@pytest.mark.parametrize('noise', [
    '<script>const messages = {captcha: "验证码"};</script>',
    '<style>.captcha-content { display:none }</style><div class="captcha-content"></div>',
    '<script>const template="<title>安全验证</title><button>请完成安全验证</button>";</script>',
    '<!-- <title>安全验证</title><button>请完成安全验证</button> -->',
])
def test_api_html_script_and_style_noise_allow_api_compatibility(transport, noise):
    calls = transport(response(URL, status=403), response(VIEW_ENDPOINT, status=412,
                      body='<html><title>出错啦</title>' + noise + '</html>'),
                      view_metadata(), playurl(), subtitles())

    result = BilibiliAdapter().fetch_media(URL)

    assert result.metadata['metadata_request_strategy'] == 'curl'
    assert result.request_user_agent == USER_AGENT
    assert request_sequence(calls) == [(URL, USER_AGENT), (VIEW_ENDPOINT, USER_AGENT),
                                       (VIEW_ENDPOINT, CURL_UA), (PLAYURL_ENDPOINT, CURL_UA),
                                       (PLAYER_V2_ENDPOINT, CURL_UA)]


def test_view_fallback_preserves_final_page_url_and_referer_after_redirect(transport):
    target = f'https://www.bilibili.com/video/{VIDEO_ID}/?p=2&redirected=1'
    calls = transport(response(URL, status=302, headers={'Location': target}), response(target),
                      view_metadata(), playurl(), subtitles())

    result = BilibiliAdapter().fetch_media(URL)

    assert result.final_url == target
    assert calls[-2][1]['headers']['Referer'] == calls[-1][1]['headers']['Referer'] == target
    assert result.metadata['cid'] == 202


def test_b23_redirect_leaves_final_webpage_request_to_metadata_fallback(transport):
    calls = transport(response(SHORT_URL, status=302, headers={'Location': URL}),
                      response(URL, status=412), response(VIEW_ENDPOINT, status=403),
                      view_metadata(), playurl(), subtitles())
    adapter = BilibiliAdapter()

    result = adapter.fetch_media(adapter.normalize_link(SHORT_URL))

    assert result.request_user_agent == USER_AGENT
    assert calls[0][1]['allow_redirects'] is False
    assert 'cookies' not in calls[0][1]
    assert request_sequence(calls) == [(SHORT_URL, USER_AGENT), (URL, USER_AGENT), (VIEW_ENDPOINT, USER_AGENT),
                                       (VIEW_ENDPOINT, CURL_UA), (PLAYURL_ENDPOINT, CURL_UA), (PLAYER_V2_ENDPOINT, CURL_UA)]


def test_unsafe_short_link_redirect_is_rejected_without_accessing_target(transport):
    calls = transport(response(SHORT_URL, status=302, headers={'Location': f'https://example.invalid/?sig={SIGNED_VALUE}'}))

    with pytest.raises(ValueError, match='Unsupported Bilibili short link target') as caught:
        BilibiliAdapter().normalize_link(SHORT_URL)

    assert SIGNED_VALUE not in str(caught.value)
    assert request_sequence(calls) == [(SHORT_URL, USER_AGENT)]
    assert calls[0][1]['allow_redirects'] is False


def test_public_view_api_explicit_challenge_stops_metadata(transport):
    calls = transport(response(URL, status=412),
                      response(VIEW_ENDPOINT, headers={'CF-Mitigated': 'challenge'},
                               payload={'code': 0, 'data': VIDEO_DATA}), playurl(), subtitles())
    with pytest.raises(MediaProbeError) as caught:
        BilibiliAdapter().fetch_media(URL)
    assert caught.value.code == 'verification_required'
    assert len(calls) == 2
