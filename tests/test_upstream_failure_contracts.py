"""Offline regressions for observed upstream failures and fallback causality."""
from __future__ import annotations

import json

import pytest
import requests
from urllib3.exceptions import NewConnectionError, ProxyError as Urllib3ProxyError

from error_catalog import classify_probe_exception
from fetchers.adapters import kuaishou, twitter_x, youtube
from fetchers.errors import MediaProbeError
from streamdock.common import CommandError, classify_exception


@pytest.fixture(autouse=True)
def no_external_requests(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('Focused contracts must not make external requests')

    monkeypatch.setattr(requests.sessions.Session, 'request', forbidden)
    def unavailable_sdk(*args, **kwargs):
        raise MediaProbeError('dependency_unavailable', 'metadata_dependency', 'Offline browser recovery fixture')

    monkeypatch.setattr(twitter_x, 'fetch_syndication_metadata', unavailable_sdk)
    monkeypatch.setattr(twitter_x, 'capture_media_with_browser', forbidden)
    monkeypatch.setattr(youtube, 'capture_media_with_browser', forbidden)


def http_error(status, *, retry_after=None):
    response = requests.Response()
    response.status_code = status
    response.reason = {401: 'Unauthorized', 403: 'Forbidden', 429: 'Too Many Requests',
                       500: 'Internal Server Error', 502: 'Bad Gateway',
                       503: 'Service Unavailable', 504: 'Gateway Timeout'}[status]
    response.url = 'https://upstream.example/item?signature=private-signature'
    if retry_after is not None:
        response.headers['Retry-After'] = retry_after
    try:
        response.raise_for_status()
    except requests.HTTPError as exc:
        return exc
    raise AssertionError('Expected a real HTTPError')


@pytest.mark.parametrize('status', [500, 502, 503, 504])
def test_actual_http_5xx_retains_status_and_network_contract(status):
    info = classify_probe_exception(http_error(status))
    assert (info['code'], info['stage'], info['category']) == ('network_unavailable', 'http', 'network')
    assert info['retryable'] is True
    assert str(status) in info['message']
    assert 'private-signature' not in json.dumps(info)


@pytest.mark.parametrize('text,status', [
    ('Tunnel connection failed: 403 Forbidden', '403'),
    ('CONNECT tunnel failed, response 502', '502'),
])
def test_actual_proxy_connect_rejection_is_distinct_from_origin_http(text, status):
    info = classify_probe_exception(requests.exceptions.ProxyError(text))
    assert (info['code'], info['stage'], info['category']) == ('proxy_connect_rejected', 'proxy_connect', 'network')
    assert 'CONNECT' in info['message']
    assert status in info['message']


def test_unknown_proxy_tunnel_failure_does_not_invent_403():
    info = classify_probe_exception(requests.exceptions.ProxyError('Tunnel connection failed'))
    assert '403' not in json.dumps(info)
    assert info['code'] not in {'upstream_access_rejected', 'authentication_required'}


def test_proxy_tcp_connection_refused_is_not_a_connect_tunnel_rejection():
    failure = requests.exceptions.ProxyError(Urllib3ProxyError(
        'Unable to connect to proxy',
        NewConnectionError(None, 'Failed to establish a new connection: [Errno 111] Connection refused'),
    ))
    info = classify_probe_exception(failure)
    assert (info['code'], info['stage'], info['category']) == ('network_unavailable', 'network', 'network')
    assert info['retryable'] is True
    assert 'CONNECT' not in info['message']
    assert '403' not in info['message']


@pytest.mark.parametrize('code,stage,message,category', [
    ('network_unavailable', 'metadata_http', 'HTTP 503，当前恢复请求失败；历史 CERTIFICATE_VERIFY_FAILED', 'network'),
    ('proxy_connect_rejected', 'download_proxy_connect', '代理 CONNECT 返回 403', 'network'),
    ('tls_certificate_error', 'metadata_tls', '当前 HTTPS 证书校验失败', 'environment'),
    ('rate_limited', 'download_http', '当前 HTTP 429，请稍后重试', 'provider'),
    ('download_size_exceeded', 'download_budget', '下载超过配置上限 12345 bytes', 'resource'),
    ('content_unavailable', 'metadata', '获取失败，作品可能已被删除或尚未上传', 'provider'),
])
def test_typed_contract_uses_current_code_and_safe_current_message(code, stage, message, category):
    failure = MediaProbeError(code, stage, message, retryable=True,
                              causes=['default TLS: CERTIFICATE_VERIFY_FAILED', 'recovery HTTP 503'])
    info = classify_probe_exception(failure)
    assert (info['code'], info['stage'], info['category']) == (code, stage, category)
    assert info['message'] == message
    assert info['retryable'] is True


def test_cli_keeps_bounded_redacted_causes_and_typed_retry_after():
    causes = [
        'metadata: Cookie: sessionid=private-cookie',
        'download: Authorization: Bearer private-authorization',
        'proxy: socks5://private-user:private-password@proxy.example:1080',
        'http: https://media.example/file.mp4?signature=private-signature',
        'long: ' + 'x' * 500,
        'current: HTTP 429',
        'not public seventh entry',
    ]
    failure = MediaProbeError('rate_limited', 'download_http', 'HTTP 429', retryable=True,
                              retry_after=37, causes=causes)
    info = classify_exception(failure)
    assert info['retryAfter'] == 37
    assert len(info['causes']) == 6
    assert all(len(cause) <= 320 for cause in info['causes'])
    public = json.dumps(info)
    for secret in ('private-cookie', 'private-authorization', 'private-user', 'private-password',
                   'private-signature', 'seventh'):
        assert secret not in public


def test_cli_keeps_real_http_retry_after():
    info = classify_exception(http_error(429, retry_after='41'))
    assert (info['code'], info['stage'], info['retryAfter']) == ('rate_limited', 'http', 41)


def test_typed_message_redacts_json_header_credentials():
    info = classify_exception(MediaProbeError('network_unavailable', 'http',
                              'request failed: {"Authorization": "Bearer private-json-token"}'))
    assert 'private-json-token' not in json.dumps(info)


@pytest.mark.parametrize('failure', [
    TimeoutError('timeout at https://user:private-password@upstream.example/?signature=private-signature'),
    CommandError('invalid_input', 'Cookie: sessionid=private-cookie'),
])
def test_cli_direct_error_branches_also_redact_diagnostics(failure):
    info = classify_exception(failure)
    assert not any(secret in json.dumps(info) for secret in (
        'private-password', 'private-signature', 'private-cookie'))


@pytest.mark.parametrize('module,adapter_type,link', [
    (twitter_x, twitter_x.TwitterXAdapter, 'https://x.com/demo/status/123'),
    (youtube, youtube.YoutubeAdapter, 'https://www.youtube.com/watch?v=demo'),
])
@pytest.mark.parametrize('initial', [http_error(403), http_error(503),
                                    requests.exceptions.ProxyError('Tunnel connection failed: 403 Forbidden')])
def test_failed_browser_fallback_retains_initial_request_failure(monkeypatch, module, adapter_type, link, initial):
    def request_failure(*args, **kwargs):
        raise initial

    def browser_failure(*args, **kwargs):
        raise RuntimeError('Navigation failed at https://user:private-password@fallback.example/?token=private-token')

    monkeypatch.setattr(module.requests, 'get', request_failure)
    monkeypatch.setattr(module, 'capture_media_with_browser', browser_failure)
    with pytest.raises(Exception) as caught:
        adapter_type().fetch_media(link)
    info = classify_exception(caught.value)
    expected = classify_probe_exception(initial)
    assert (info['code'], info['stage']) == (expected['code'], expected['stage'])
    assert any('request' in cause.lower() for cause in info['causes'])
    assert any('browser' in cause.lower() for cause in info['causes'])
    assert 'private-password' not in json.dumps(info)
    assert 'private-token' not in json.dumps(info)


@pytest.mark.parametrize('module,adapter_type,link', [
    (twitter_x, twitter_x.TwitterXAdapter, 'https://x.com/demo/status/123'),
    (youtube, youtube.YoutubeAdapter, 'https://www.youtube.com/watch?v=demo'),
])
def test_existing_successful_browser_recovery_remains_possible(monkeypatch, module, adapter_type, link):
    def request_failure(*args, **kwargs):
        raise http_error(503)

    monkeypatch.setattr(module.requests, 'get', request_failure)
    monkeypatch.setattr(module, 'capture_media_with_browser', lambda *args, **kwargs: {
        'video_url': 'https://cdn.example/target.mp4', 'title': 'Recovered target'})
    result = adapter_type().fetch_media(link)
    assert result.title == 'Recovered target'
    assert result.metadata['resolve_method'] == 'playwright-fallback'


@pytest.mark.parametrize('module,adapter_type,link', [
    (twitter_x, twitter_x.TwitterXAdapter, 'https://x.com/demo/status/123'),
    (youtube, youtube.YoutubeAdapter, 'https://www.youtube.com/watch?v=demo'),
])
@pytest.mark.parametrize('code', ['verification_required', 'rate_limited', 'authentication_required'])
def test_explicit_typed_access_gate_is_terminal(monkeypatch, module, adapter_type, link, code):
    initial = MediaProbeError(code, 'metadata', '平台明确访问门槛', retryable=False)

    def request_failure(*args, **kwargs):
        raise initial

    monkeypatch.setattr(module.requests, 'get', request_failure)
    with pytest.raises(MediaProbeError) as caught:
        adapter_type().fetch_media(link)
    assert caught.value is initial


@pytest.mark.parametrize('module,adapter_type,link', [
    (twitter_x, twitter_x.TwitterXAdapter, 'https://x.com/demo/status/123'),
    (youtube, youtube.YoutubeAdapter, 'https://www.youtube.com/watch?v=demo'),
])
@pytest.mark.parametrize('status', [401, 429])
def test_explicit_http_auth_and_rate_gates_are_terminal(monkeypatch, module, adapter_type, link, status):
    initial = http_error(status)

    def request_failure(*args, **kwargs):
        raise initial

    monkeypatch.setattr(module.requests, 'get', request_failure)
    with pytest.raises(requests.HTTPError) as caught:
        adapter_type().fetch_media(link)
    assert caught.value is initial


def cache_key(path):
    # Archived INIT_STATE keys encode each character with an ordinal offset of one.
    return ''.join(chr(ord(char) + 1) for char in 'string-' + path + '?redacted=true')


TARGET_INFO = cache_key('/rest/wd/ugH5App/photo/simple/info')
OTHER_INFO = cache_key('/rest/wd/ugH5App/user/profile')
BUSINESS_MESSAGE = '获取失败，作品可能已被删除或尚未上传'


def test_kuaishou_target_223_without_photo_keeps_business_uncertainty():
    state = {OTHER_INFO: {'result': 1}, TARGET_INFO: {'result': 223, 'error_msg': BUSINESS_MESSAGE}}
    with pytest.raises(MediaProbeError) as caught:
        kuaishou.KuaishouAdapter()._extract_photo_payload(state)
    info = classify_exception(caught.value)
    assert (info['code'], info['stage']) == ('content_unavailable', 'metadata')
    assert BUSINESS_MESSAGE in info['message']
    assert '223' in json.dumps(info)
    assert 'redacted=true' not in json.dumps(info)


@pytest.mark.parametrize('unrelated_result', [223, 533])
def test_kuaishou_unrelated_business_failure_does_not_override_valid_photo(unrelated_result):
    photo = {'photoId': 5229805182084287773, 'type': 1, 'singlePicture': False,
             'mainMvUrls': [{'url': 'https://cdn.example/target.mp4'}]}
    state = {OTHER_INFO: {'result': unrelated_result, 'error_msg': BUSINESS_MESSAGE},
             TARGET_INFO: {'result': 1, 'photo': photo}}
    assert kuaishou.KuaishouAdapter()._extract_photo_payload(state) is photo


def test_kuaishou_unrelated_223_without_photo_stays_parser_failure():
    with pytest.raises(RuntimeError) as caught:
        kuaishou.KuaishouAdapter()._extract_photo_payload({OTHER_INFO: {'result': 223, 'error_msg': BUSINESS_MESSAGE}})
    assert not isinstance(caught.value, MediaProbeError)


def test_kuaishou_valid_photo_takes_precedence_over_stale_target_error():
    photo = {'photoId': 5229805182084287773, 'type': 1,
             'mainMvUrls': [{'url': 'https://cdn.example/target.mp4'}]}
    state = {TARGET_INFO: {'result': 223, 'error_msg': BUSINESS_MESSAGE},
             'existing-success': {'result': 1, 'photo': photo}}
    assert kuaishou.KuaishouAdapter()._extract_photo_payload(state) is photo
