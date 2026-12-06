"""Offline contracts for X public metadata and native media ownership."""
from __future__ import annotations

import copy
import json
import subprocess
from types import SimpleNamespace

import pytest
import requests

from fetchers.adapters import twitter_x
from fetchers.errors import MediaProbeError

TARGET = '2127075627668832611'
LINK = 'https://x.com/Space_Station/status/' + TARGET
MP4 = 'https://video.example/native-high.mp4'


def metadata(**changes):
    # The real-shaped syndication contract carries the tweet ID separately from
    # synthetic extractor IDs and quoted/extended entities.
    return {
        'id_str': TARGET, 'text': 'Native video caption',
        'user': {'name': 'Native author', 'screen_name': 'Space_Station'},
        'mediaDetails': [{
            'type': 'video', 'media_url_https': 'https://image.example/cover.jpg',
            'video_info': {'duration_millis': 82166, 'variants': [
                {'content_type': 'application/x-mpegURL', 'url': 'https://video.example/native.m3u8'},
                {'content_type': 'video/mp4', 'bitrate': 632000, 'url': 'https://video.example/native-low.mp4'},
                {'content_type': 'video/mp4', 'bitrate': 10368000, 'url': MP4},
            ]},
        }],
        'quoted_tweet': {'id_str': '987', 'mediaDetails': [{
            'type': 'video', 'video_info': {'variants': [
                {'content_type': 'video/mp4', 'bitrate': 99999999, 'url': 'https://video.example/quote.mp4'},
            ]},
        }]},
        **changes,
    }


def http_error(status):
    response = requests.Response()
    response.status_code = status
    response.url = LINK + '?token=private-signature'
    response.reason = 'Controlled error'
    try:
        response.raise_for_status()
    except requests.HTTPError as exc:
        return exc
    raise AssertionError('expected HTTP error')


@pytest.fixture
def flow(monkeypatch):
    calls = []
    browser_calls = []
    monkeypatch.setattr(twitter_x.requests, 'get', lambda *_a, **_k: SimpleNamespace(
        text='<html></html>', url=LINK, raise_for_status=lambda: None))

    def forbidden(*_a, **_k):
        browser_calls.append(True)
        raise AssertionError('Unexpected browser recovery')

    monkeypatch.setattr(twitter_x, 'capture_media_with_browser', forbidden)

    def install(payload=None, *, stdout=None, steps=None, browser=None):
        pending = list(steps or [(0, stdout if stdout is not None else json.dumps(payload), '')])

        def run(command, **kwargs):
            calls.append((list(command), kwargs))
            if not pending:
                raise AssertionError('Unexpected metadata retry')
            code, output, error = pending.pop(0)
            return subprocess.CompletedProcess(command, code, output, error)

        monkeypatch.setattr(subprocess, 'run', run)
        if browser is not None:
            def capture(*args, **kwargs):
                browser_calls.append(True)
                return browser(*args, **kwargs)
            monkeypatch.setattr(twitter_x, 'capture_media_with_browser', capture)
        return calls

    install.browser_calls = browser_calls
    return install


def test_default_public_fallback_uses_matching_primary_video_and_direct_http(flow):
    calls = flow(metadata())
    result = twitter_x.TwitterXAdapter().fetch_media(LINK)
    assert result.preferred_video.url == MP4
    assert [s.url for s in result.video_streams] == ['https://video.example/native-low.mp4', MP4]
    assert result.metadata['raw_platform_id'] == TARGET
    assert result.metadata['resolve_method'] == 'syndication-sdk'
    assert result.metadata['duration_seconds'] == 82.166
    assert result.title == 'Native video caption'
    assert result.author == 'Native author'
    assert result.cover_url == 'https://image.example/cover.jpg'
    assert result.source_url == LINK
    assert result.request_user_agent == twitter_x.USER_AGENT
    assert twitter_x.TwitterXAdapter.download_referer == 'https://x.com/'
    assert len(calls) == 1
    command, kwargs = calls[0]
    assert command[1:3] == ['-m', 'fetchers.x_syndication']
    assert command[3:] == [TARGET]
    assert kwargs['timeout'] <= 45
    assert kwargs['stdout'] == subprocess.PIPE


@pytest.mark.parametrize('returned_id', [None, '', '987654321', 2127075627668832611])
def test_top_level_actual_string_id_is_required_and_never_filled_from_input(flow, returned_id):
    payload = metadata(id_str=returned_id, id=TARGET, display_id=TARGET)
    flow(payload)
    with pytest.raises(MediaProbeError) as caught:
        twitter_x.TwitterXAdapter().fetch_media(LINK)
    assert (caught.value.code, caught.value.stage) == ('resource_unverified', 'metadata')
    assert flow.browser_calls == []


def test_unproven_retweet_original_id_cannot_be_counted_as_requested_work(flow):
    payload = metadata(id_str='111', retweeted_status={'id_str': TARGET})
    flow(payload)
    with pytest.raises(MediaProbeError) as caught:
        twitter_x.TwitterXAdapter().fetch_media(LINK)
    assert caught.value.code == 'resource_unverified'
    assert flow.browser_calls == []


@pytest.mark.parametrize('primary', [[], None, 'bad', [None], [{'type': 'photo'}]])
def test_quote_card_or_extended_entities_cannot_replace_missing_primary_video(flow, primary):
    payload = metadata(mediaDetails=primary)
    payload['extended_entities'] = {'media': copy.deepcopy(metadata()['mediaDetails'])}
    payload['card'] = {'video_url': MP4}
    flow(payload)
    with pytest.raises(MediaProbeError) as caught:
        twitter_x.TwitterXAdapter().fetch_media(LINK)
    assert caught.value.code == 'resource_unverified'
    assert flow.browser_calls == []


def test_multiple_primary_videos_are_explicitly_unsupported(flow):
    payload = metadata()
    payload['mediaDetails'].append(copy.deepcopy(payload['mediaDetails'][0]))
    flow(payload)
    with pytest.raises(MediaProbeError) as caught:
        twitter_x.TwitterXAdapter().fetch_media(LINK)
    assert caught.value.code == 'multiple_media_unsupported'
    assert flow.browser_calls == []


@pytest.mark.parametrize('variants', [None, {}, [None, 'bad'], [], [
    {'content_type': 'video/mp4', 'url': 'file:///tmp/fake.mp4'},
    {'content_type': 'video/mp4', 'url': 'ytdlp:' + LINK},
    {'content_type': 'video/mp4', 'url': '//video.example/ambiguous.mp4'},
    {'content_type': 'video/mp4', 'url': 'https:///missing-host.mp4'},
    {'content_type': 'audio/mp4', 'url': MP4},
]])
def test_malformed_or_non_http_native_variants_cannot_become_video_success(flow, variants):
    payload = metadata()
    payload['mediaDetails'][0]['video_info']['variants'] = variants
    flow(payload)
    with pytest.raises(MediaProbeError) as caught:
        twitter_x.TwitterXAdapter().fetch_media(LINK)
    assert caught.value.code == 'resource_unverified'
    assert flow.browser_calls == []


def test_invalid_bitrates_do_not_replace_good_native_variants(flow):
    payload = metadata()
    payload['mediaDetails'][0]['video_info']['variants'] += [
        None,
        {'content_type': 'video/mp4', 'bitrate': 'broken', 'url': 'https://video.example/unknown.mp4'},
    ]
    flow(payload)
    assert twitter_x.TwitterXAdapter().fetch_media(LINK).preferred_video.url == MP4


@pytest.mark.parametrize('stdout', ['', 'not-json', 'null', '[]', '{}', '42'])
def test_structural_sdk_failure_can_recover_with_existing_browser(flow, stdout):
    flow(stdout=stdout, browser=lambda *_a, **_k: {
        'video_url': 'https://video.example/browser.mp4', 'title': 'Browser recovery'})
    result = twitter_x.TwitterXAdapter().fetch_media(LINK)
    assert result.title == 'Browser recovery'
    assert result.metadata['resolve_method'] == 'playwright-fallback'


@pytest.mark.parametrize('status', [401, 429])
def test_page_auth_or_rate_gate_stops_before_metadata_and_browser(flow, monkeypatch, status):
    calls = flow(metadata())
    initial = http_error(status)
    monkeypatch.setattr(twitter_x.requests, 'get', lambda *_a, **_k: (_ for _ in ()).throw(initial))
    with pytest.raises(requests.HTTPError) as caught:
        twitter_x.TwitterXAdapter().fetch_media(LINK)
    assert caught.value is initial
    assert calls == []


@pytest.mark.parametrize('error,code', [
    ('ERROR: Login required', 'authentication_required'),
    ('ERROR: Permission denied for this content', 'content_entitlement_required'),
    ('ERROR: CAPTCHA verification required', 'verification_required'),
    ('ERROR: HTTP Error 429: Too Many Requests', 'rate_limited'),
    ('ERROR: HTTP Error 403: Forbidden', 'upstream_access_rejected'),
    ('ERROR: HTTP Error 503: Service Unavailable', 'network_unavailable'),
    ('ERROR: Tunnel connection failed: 403 Forbidden', 'proxy_connect_rejected'),
])
def test_actionable_sdk_failure_stays_current_and_carries_safe_page_cause(flow, monkeypatch, error, code):
    attempts = 2 if '503' in error else 1
    calls = flow(steps=[(1, '', error)] * attempts, browser=lambda *_a, **_k: {
        'video_url': 'https://video.example/wrong.mp4', 'title': 'Must not recover'})
    monkeypatch.setattr(twitter_x.requests, 'get', lambda *_a, **_k: (_ for _ in ()).throw(http_error(403)))
    with pytest.raises(MediaProbeError) as caught:
        twitter_x.TwitterXAdapter().fetch_media(LINK)
    assert caught.value.code == code
    assert flow.browser_calls == []
    assert len(calls) == attempts
    assert any('request' in cause for cause in caught.value.causes)
    assert 'private-signature' not in str(caught.value.causes)


def test_certificate_retry_is_only_system_roots_and_uses_one_deadline(flow, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr('time.monotonic', lambda: clock[0])
    calls = flow(steps=[(1, '', 'ERROR: CERTIFICATE_VERIFY_FAILED'), (0, json.dumps(metadata()), '')])
    original = subprocess.run

    def elapsed(command, **kwargs):
        result = original(command, **kwargs)
        clock[0] = 7.0
        return result

    monkeypatch.setattr(subprocess, 'run', elapsed)
    result = twitter_x.TwitterXAdapter().fetch_media(LINK)
    assert result.preferred_video.url == MP4
    assert len(calls) == 2
    assert calls[1][0] == calls[0][0] + ['--compat-options', 'no-certifi']
    assert '--no-check-certificates' not in str(calls)
    assert calls[1][1]['timeout'] == calls[0][1]['timeout'] - 7


def test_missing_optional_sdk_can_use_existing_browser(flow):
    flow(steps=[(1, '', "ERROR: No module named yt_dlp")], browser=lambda *_a, **_k: {
        'video_url': 'https://video.example/browser.mp4', 'title': 'Browser recovery'})
    assert twitter_x.TwitterXAdapter().fetch_media(LINK).title == 'Browser recovery'


def test_structural_sdk_and_browser_failure_preserve_initial_request_evidence(flow, monkeypatch):
    def browser_failure(*_a, **_k):
        raise RuntimeError('Browser failed https://user:private-password@example/?token=private-token')

    flow(stdout='{}', browser=browser_failure)
    monkeypatch.setattr(twitter_x.requests, 'get', lambda *_a, **_k: (_ for _ in ()).throw(http_error(503)))
    with pytest.raises(MediaProbeError) as caught:
        twitter_x.TwitterXAdapter().fetch_media(LINK)
    failure = caught.value
    assert (failure.code, failure.stage) == ('network_unavailable', 'http')
    assert any('request' in cause for cause in failure.causes)
    assert any('syndication' in cause for cause in failure.causes)
    assert any('browser' in cause for cause in failure.causes)
    assert len(failure.causes) <= 6
    assert all(len(cause) <= 400 for cause in failure.causes)
    assert not any(secret in str(failure.causes) for secret in ['private-signature', 'private-password', 'private-token'])


def test_child_sdk_boundary_explicitly_disables_accounts_geo_and_extra_retries(monkeypatch):
    import ctypes.util
    # Avoid optional Crypto's local ldconfig lookup; real subprocesses stay blocked.
    monkeypatch.setattr(ctypes.util, 'find_library', lambda _name: None)
    import yt_dlp
    from fetchers import x_syndication
    options_seen = []

    class PublicSDK:
        def __init__(self, options):
            options_seen.append(options)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def get_info_extractor(self, key):
            assert key == 'Twitter'
            return SimpleNamespace(_call_syndication_api=lambda target: metadata(id_str=target))

    monkeypatch.setattr(yt_dlp, 'YoutubeDL', PublicSDK)
    payload = x_syndication._request_public_metadata(TARGET, {'no-certifi'})
    assert payload['id_str'] == TARGET
    assert 'quoted_tweet' not in payload
    assert options_seen[0]['extractor_args'] == {'twitter': {'api': ['syndication']}}
    for key in ('geo_bypass', 'usenetrc', 'nocheckcertificate'):
        assert options_seen[0][key] is False
    for key in ('username', 'password', 'cookiefile', 'cookiesfrombrowser'):
        assert options_seen[0][key] is None
    assert options_seen[0]['extractor_retries'] == 0
    assert options_seen[0]['retries'] == 0
    assert options_seen[0]['compat_opts'] == {'no-certifi'}


def test_installed_sdk_normal_method_retains_actual_top_id_and_primary_media(monkeypatch):
    import ctypes.util
    monkeypatch.setattr(ctypes.util, 'find_library', lambda _name: None)
    from yt_dlp.extractor.twitter import TwitterIE
    from fetchers import x_syndication
    payload = metadata(id_str='111')
    calls = []

    def transport(_extractor, url, target, *_args, **kwargs):
        calls.append((url, target))
        return payload

    monkeypatch.setattr(TwitterIE, '_download_json', transport)
    actual = x_syndication._request_public_metadata(TARGET, set())
    assert calls == [('https://cdn.syndication.twimg.com/tweet-result', TARGET)]
    assert actual['id_str'] == '111'
    assert actual['mediaDetails'][0]['video_info']['variants'][-1]['url'] == MP4
    assert 'extended_entities' not in actual
    assert 'quoted_tweet' not in actual


def test_child_main_outputs_only_metadata_json_and_redacts_failure(monkeypatch, capsys):
    from fetchers import x_syndication
    monkeypatch.setattr(x_syndication, '_request_public_metadata', lambda *_args: metadata())
    assert x_syndication.main([TARGET, '--compat-options', 'no-certifi']) == 0
    assert json.loads(capsys.readouterr().out)['id_str'] == TARGET

    def fail(*_args):
        raise RuntimeError('HTTP Error 503 https://user:private-password@example/?token=private-token')

    monkeypatch.setattr(x_syndication, '_request_public_metadata', fail)
    assert x_syndication.main([TARGET]) == 1
    captured = capsys.readouterr()
    assert captured.out == ''
    assert 'HTTP Error 503' in captured.err
    assert 'private-password' not in captured.err
    assert 'private-token' not in captured.err


def test_multiline_page_failure_keeps_request_stage_in_safe_history(flow, monkeypatch):
    flow(steps=[(1, '', 'ERROR: HTTP Error 503: Service Unavailable')])
    initial = requests.ConnectionError('Connection reset\nhttps://user:private-password@example/?token=private-token')
    monkeypatch.setattr(twitter_x.requests, 'get', lambda *_a, **_k: (_ for _ in ()).throw(initial))
    with pytest.raises(MediaProbeError) as caught:
        twitter_x.TwitterXAdapter().fetch_media(LINK)
    assert caught.value.code == 'network_unavailable'
    assert caught.value.causes[0].startswith('request:')
    assert 'private-password' not in str(caught.value.causes)
    assert 'private-token' not in str(caught.value.causes)
