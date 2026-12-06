"""Offline regression contracts for yt-dlp recovery and truthful TikTok results."""
from __future__ import annotations

import json
import os
import subprocess
from types import SimpleNamespace

import pytest

from fetchers import downloader
from fetchers.adapters.tiktok import TiktokAdapter
from fetchers.errors import MediaProbeError

VIDEO_ID = '7350000000000000001'
LINK = f'https://www.tiktok.com/@demo/video/{VIDEO_ID}'
TLS = 'ERROR: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed'


def video_info(**changes):
    return {
        'id': VIDEO_ID, 'title': 'A resolved TikTok video',
        'formats': [{'url': 'https://cdn.example/video.mp4', 'vcodec': 'h264', 'acodec': 'aac'}],
        **changes,
    }


@pytest.fixture
def process(monkeypatch):
    monkeypatch.setattr(downloader, 'resolve_ytdlp_command', lambda: ['yt-dlp-offline'])
    monkeypatch.setattr('fetchers.adapters.tiktok.resolve_ytdlp_command', lambda: ['yt-dlp-offline'])
    monkeypatch.setattr('time.sleep', lambda _: None)
    calls = []

    def install(steps, *, success=None, elapsed=None):
        pending = list(steps)

        def run(command, **kwargs):
            calls.append((list(command), kwargs))
            if elapsed:
                elapsed(len(calls))
            step = pending.pop(0) if pending else steps[-1]
            if isinstance(step, BaseException):
                raise step
            code, stdout, stderr = step
            if code == 0 and success:
                success()
            if code and kwargs.get('check'):
                raise subprocess.CalledProcessError(code, command, output=stdout, stderr=stderr)
            return subprocess.CompletedProcess(command, code, stdout, stderr)

        monkeypatch.setattr(subprocess, 'run', run)
        return calls

    return install


@pytest.mark.parametrize('phase', ['metadata', 'download'])
def test_certificate_failure_recovers_once_without_changing_parent_environment(process, monkeypatch, tmp_path, phase):
    monkeypatch.setenv('HTTPS_PROXY', 'http://proxy.example:8123')
    monkeypatch.setenv('https_proxy', 'http://proxy.example:8123')
    monkeypatch.setenv('SSL_CERT_FILE', '/existing/system-roots.pem')
    before = dict(os.environ)
    target = tmp_path / 'video.mp4'
    calls = process([(1, '', TLS), (0, json.dumps(video_info()), '')],
                    success=lambda: target.write_bytes(b'real media output'))

    if phase == 'metadata':
        assert TiktokAdapter()._extract_ytdlp_info(LINK)['id'] == VIDEO_ID
    else:
        assert downloader.download_with_ytdlp('ytdlp:' + LINK, target) == target

    assert len(calls) == 2
    first, second = calls[0][0], calls[1][0]
    option = second.index('--compat-options')
    assert second[option + 1] == 'no-certifi'
    assert second[:option] + second[option + 2:] == first
    assert '--no-check-certificates' not in second
    for _command, kwargs in calls:
        assert kwargs['env']['HTTPS_PROXY'] == before['HTTPS_PROXY']
        assert kwargs['env']['SSL_CERT_FILE'] == before['SSL_CERT_FILE']
        assert kwargs['env']['PATH']
        assert kwargs['env'] is not os.environ
        assert kwargs['stderr'] == subprocess.PIPE
        assert kwargs['stderr'] != subprocess.STDOUT
        if phase == 'metadata':
            assert kwargs['stdout'] == subprocess.PIPE
    assert dict(os.environ) == before


@pytest.mark.parametrize('text,code,suffix', [
    ('ERROR: HTTP Error 503: Service Unavailable', 'network_unavailable', 'http'),
    ('ERROR: HTTP 502 Bad Gateway', 'network_unavailable', 'http'),
    ('ERROR: Tunnel connection failed: 403 Forbidden', 'proxy_connect_rejected', 'proxy_connect'),
    ('ERROR: CONNECT tunnel failed, response 403', 'proxy_connect_rejected', 'proxy_connect'),
    ('ERROR: HTTP Error 403: Forbidden', 'upstream_access_rejected', 'http'),
    ('ERROR: HTTP Error 412: Precondition Failed', 'upstream_access_rejected', 'http'),
    ('ERROR: HTTP Error 429: Too Many Requests', 'rate_limited', 'http'),
    ('ERROR: Login required', 'authentication_required', 'auth'),
    ('ERROR: Permission denied for this content', 'content_entitlement_required', 'auth'),
    ('ERROR: CAPTCHA verification required', 'verification_required', 'verification'),
])
@pytest.mark.parametrize('phase', ['metadata', 'download'])
def test_explicit_failure_is_typed_with_only_bounded_transient_metadata_retry(process, tmp_path, text, code, suffix, phase):
    calls = process([(1, json.dumps(video_info()), text)])
    with pytest.raises(MediaProbeError) as caught:
        if phase == 'metadata':
            TiktokAdapter()._extract_ytdlp_info(LINK)
        else:
            downloader.download_with_ytdlp('ytdlp:' + LINK, tmp_path / 'video.mp4')
    assert caught.value.code == code
    assert caught.value.stage == f'{phase}_{suffix}'
    expected = 2 if phase == 'metadata' and ('503' in text or '502' in text) else 1
    assert len(calls) == expected
    assert 'no-certifi' not in calls[0][0]
    if '503' in text:
        assert '503' in str(caught.value)
    if code == 'proxy_connect_rejected':
        assert 'CONNECT' in str(caught.value)


def test_recovered_http_failure_replaces_tls_as_current_error_and_redacts_history(process):
    secret_tls = TLS + '\nCookie: sessionid=private-secret\nhttps://user:password@example/private?token=private-secret'
    calls = process([(1, '', secret_tls), (1, '', 'ERROR: HTTP Error 503: Service Unavailable')])
    with pytest.raises(MediaProbeError) as caught:
        TiktokAdapter()._extract_ytdlp_info(LINK)
    failure = caught.value
    assert (failure.code, failure.stage) == ('network_unavailable', 'metadata_http')
    assert len(calls) == 3
    assert len(failure.causes) == 3
    assert 'CERTIFICATE_VERIFY_FAILED' in failure.causes[0]
    assert '503' in failure.causes[1]
    assert '503' in failure.causes[2]
    assert 'private-secret' not in str(failure.causes)
    assert 'password' not in str(failure.causes)
    assert all(len(cause) <= 400 for cause in failure.causes)


def test_proxy_tcp_connection_refusal_is_network_failure_not_connect_denial(process):
    raw = ("ERROR: Unable to download webpage: ProxyError('Unable to connect to proxy', "
           "NewConnectionError('Failed to establish a new connection: [Errno 111] Connection refused'))")
    calls = process([(1, '', raw)])
    with pytest.raises(MediaProbeError) as caught:
        TiktokAdapter()._extract_ytdlp_info(LINK)
    assert (caught.value.code, caught.value.stage) == ('network_unavailable', 'metadata_network')
    assert len(calls) == 1
    assert 'no-certifi' not in calls[0][0]


def test_both_certificate_failures_stop_after_two_executions(process):
    calls = process([(1, '', TLS), (1, '', TLS)])
    with pytest.raises(MediaProbeError) as caught:
        TiktokAdapter()._extract_ytdlp_info(LINK)
    assert (caught.value.code, caught.value.stage) == ('tls_certificate_error', 'metadata_tls')
    assert len(calls) == 2


def test_recovery_uses_only_remaining_original_timeout(process, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr('time.monotonic', lambda: clock[0])
    monkeypatch.setenv('STREAMDOCK_YTDLP_METADATA_TIMEOUT', '10')
    calls = process([(1, '', TLS), (0, json.dumps(video_info()), '')],
                    elapsed=lambda count: clock.__setitem__(0, 7.0 if count == 1 else 9.0))
    assert TiktokAdapter()._extract_ytdlp_info(LINK)['id'] == VIDEO_ID
    assert calls[0][1]['timeout'] == 10
    assert calls[1][1]['timeout'] == 3


def test_expired_original_deadline_prevents_recovery_execution(process, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr('time.monotonic', lambda: clock[0])
    monkeypatch.setenv('STREAMDOCK_YTDLP_METADATA_TIMEOUT', '10')
    calls = process([(1, '', TLS)], elapsed=lambda _: clock.__setitem__(0, 11.0))
    with pytest.raises(MediaProbeError) as caught:
        TiktokAdapter()._extract_ytdlp_info(LINK)
    assert (caught.value.code, caught.value.stage) == ('network_timeout', 'metadata_budget')
    assert len(calls) == 1
    assert any('CERTIFICATE_VERIFY_FAILED' in cause for cause in caught.value.causes)


@pytest.mark.parametrize('stdout', ['', 'not JSON', '[]', '{}', 'null', '42'])
def test_empty_or_invalid_metadata_never_produces_a_ytdlp_stream(process, stdout):
    process([(0, stdout, '')])
    with pytest.raises(MediaProbeError) as caught:
        TiktokAdapter()._build_ytdlp_result(LINK)
    assert caught.value.code == 'parser_failed'
    assert caught.value.stage == 'metadata'


@pytest.mark.parametrize('info', [
    video_info(formats=[]),
    video_info(formats=[{'url': 'https://cdn.example/audio.m4a', 'vcodec': 'none', 'acodec': 'aac'}]),
    video_info(formats=[{'url': 'file:///tmp/fake.mp4', 'vcodec': 'h264'}]),
    video_info(formats=[{'url': 'https://cdn.example/ambiguous'}]),
    video_info(formats=[None, 'fake']),
    video_info(_type='playlist', entries=[]),
    video_info(_type='url', url=LINK),
    {'id': VIDEO_ID, 'title': 'title only'},
])
def test_metadata_without_http_video_or_with_container_type_is_rejected(process, info):
    process([(0, json.dumps(info), '')])
    with pytest.raises(MediaProbeError) as caught:
        TiktokAdapter()._build_ytdlp_result(LINK)
    assert (caught.value.code, caught.value.stage) == ('parser_failed', 'metadata')


@pytest.mark.parametrize('returned_id', [None, '', 'other-work'])
def test_metadata_requires_matching_extractor_id(process, returned_id):
    process([(0, json.dumps(video_info(id=returned_id)), '')])
    with pytest.raises(MediaProbeError) as caught:
        TiktokAdapter()._build_ytdlp_result(LINK)
    assert (caught.value.code, caught.value.stage) == ('resource_unverified', 'metadata')


def test_matching_real_shaped_metadata_can_create_deferred_stream(process):
    process([(0, json.dumps(video_info()), '')])
    result = TiktokAdapter()._build_ytdlp_result(LINK)
    assert result.preferred_video.url == 'ytdlp:' + LINK
    assert result.metadata['raw_platform_id'] == VIDEO_ID


@pytest.mark.parametrize('code', ['tls_certificate_error', 'network_unavailable', 'upstream_access_rejected',
                                 'proxy_connect_rejected', 'rate_limited', 'authentication_required',
                                 'verification_required', 'resource_unverified', 'content_entitlement_required'])
def test_typed_terminal_metadata_failure_cannot_become_browser_success(monkeypatch, code):
    adapter = TiktokAdapter()
    failure = MediaProbeError(code, 'metadata', 'explicit failure')
    monkeypatch.setattr('fetchers.adapters.tiktok.requests.get', lambda *_a, **_k:
                        SimpleNamespace(text='<html></html>', url=LINK, raise_for_status=lambda: None))
    monkeypatch.setattr(adapter, '_build_ytdlp_result', lambda _: (_ for _ in ()).throw(failure))
    captures = []
    monkeypatch.setattr(adapter, '_capture_with_retries', lambda _: captures.append(True) or {
        'video_url': 'https://cdn.example/other-video.mp4', 'title': 'browser fallback'})
    with pytest.raises(MediaProbeError) as caught:
        adapter.fetch_media(LINK)
    assert caught.value is failure
    assert captures == []


@pytest.mark.parametrize('payload', [None, b''])
def test_download_exit_zero_without_nonempty_output_cannot_report_success(process, tmp_path, payload):
    destination = tmp_path / 'video.mp4'
    progress = []
    process([(0, '', '')], success=lambda: destination.write_bytes(payload) if payload is not None else None)
    with pytest.raises(MediaProbeError) as caught:
        downloader.download_with_ytdlp('ytdlp:' + LINK, destination, progress_callback=progress.append)
    assert (caught.value.code, caught.value.stage) == ('download_failed', 'download')
    assert 100 not in progress


def test_actual_download_file_over_budget_is_typed(process, tmp_path, monkeypatch):
    monkeypatch.setattr(downloader, 'MAX_REMOTE_DOWNLOAD_BYTES', 4)
    destination = tmp_path / 'video.mp4'
    process([(0, '', '')], success=lambda: destination.write_bytes(b'oversize'))
    with pytest.raises(MediaProbeError) as caught:
        downloader.download_with_ytdlp('ytdlp:' + LINK, destination)
    assert (caught.value.code, caught.value.stage) == ('download_size_exceeded', 'download_budget')
    assert '4' in str(caught.value)


def test_http_size_guard_preserves_budget_code(monkeypatch):
    monkeypatch.setattr(downloader, 'MAX_REMOTE_DOWNLOAD_BYTES', 4)
    with pytest.raises(MediaProbeError) as caught:
        downloader._check_size(5)
    assert (caught.value.code, caught.value.stage) == ('download_size_exceeded', 'download_budget')


@pytest.mark.parametrize('phase', ['metadata', 'download'])
def test_subprocess_timeout_is_typed_and_has_no_retry(process, tmp_path, phase):
    calls = process([subprocess.TimeoutExpired('yt-dlp-offline', timeout=1, stderr=b'timed out')])
    with pytest.raises(MediaProbeError) as caught:
        if phase == 'metadata':
            TiktokAdapter()._extract_ytdlp_info(LINK)
        else:
            downloader.download_with_ytdlp('ytdlp:' + LINK, tmp_path / 'video.mp4')
    assert (caught.value.code, caught.value.stage) == ('network_timeout', f'{phase}_budget')
    assert len(calls) == 1


def test_download_budget_error_from_process_remains_terminal(process, tmp_path):
    calls = process([(0, '[download] File is larger than max-filesize (134217729 bytes > 134217728 bytes). Aborting.', '')])
    with pytest.raises(MediaProbeError) as caught:
        downloader.download_with_ytdlp('ytdlp:' + LINK, tmp_path / 'video.mp4')
    assert (caught.value.code, caught.value.stage) == ('download_size_exceeded', 'download_budget')
    assert '134217728' in str(caught.value)
    assert len(calls) == 1


def test_recovery_unsupported_by_installed_dependency_stays_dependency_failure(process):
    calls = process([(1, '', TLS), (2, '', 'yt-dlp: error: wrong OPTS for --compat-options: no-certifi')])
    with pytest.raises(MediaProbeError) as caught:
        TiktokAdapter()._extract_ytdlp_info(LINK)
    assert (caught.value.code, caught.value.stage) == ('dependency_unavailable', 'metadata_dependency')
    assert len(calls) == 2


def test_existing_system_roots_option_does_not_repeat_same_tls_command(process, monkeypatch):
    monkeypatch.setattr('fetchers.adapters.tiktok.resolve_ytdlp_command',
                        lambda: ['yt-dlp-offline', '--compat-options=no-certifi'])
    calls = process([(1, '', TLS)])
    with pytest.raises(MediaProbeError) as caught:
        TiktokAdapter()._extract_ytdlp_info(LINK)
    assert caught.value.code == 'tls_certificate_error'
    assert len(calls) == 1


def test_non_certificate_ssl_error_does_not_trigger_trust_recovery(process):
    calls = process([(1, '', 'ERROR: SSL handshake failed: wrong version number')])
    with pytest.raises(MediaProbeError) as caught:
        TiktokAdapter()._extract_ytdlp_info(LINK)
    assert caught.value.code == 'network_unavailable'
    assert len(calls) == 1


@pytest.mark.parametrize('info', [
    video_info(formats=[], requested_formats=[{'url': 'https://cdn.example/video.mp4', 'vcodec': 'h264'}]),
    video_info(formats=[], url='https://cdn.example/video.mp4', vcodec='h264'),
])
def test_explicit_top_level_or_requested_http_video_metadata_is_usable(process, info):
    process([(0, json.dumps(info), '')])
    assert TiktokAdapter()._build_ytdlp_result(LINK).metadata['raw_platform_id'] == VIDEO_ID


def test_metadata_webpage_url_is_not_a_video_even_with_codec_label(process):
    process([(0, json.dumps(video_info(formats=[], url=LINK, vcodec='h264')), '')])
    with pytest.raises(MediaProbeError) as caught:
        TiktokAdapter()._build_ytdlp_result(LINK)
    assert caught.value.code == 'parser_failed'
