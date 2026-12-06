"""Bounded subprocess recovery contracts; these are not platform availability tests."""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace

import pytest

from fetchers import ytdlp_runtime as runtime
from fetchers.errors import MediaProbeError


@pytest.fixture
def child(tmp_path, monkeypatch):
    """Use a real local child so retries must actually execute the command again."""
    sleeps = []
    monkeypatch.setattr(runtime.time, 'sleep', sleeps.append)
    log = tmp_path / 'executions.json'
    script = tmp_path / 'metadata_child.py'

    def install(steps):
        script.write_text(
            'import json, sys\nfrom pathlib import Path\n'
            f'path = Path({str(log)!r})\n'
            'calls = json.loads(path.read_text()) if path.exists() else []\n'
            'index = len(calls)\ncalls.append(sys.argv[1:])\n'
            'path.write_text(json.dumps(calls))\n'
            f'steps = {steps!r}\n'
            'code, output, error = steps[min(index, len(steps) - 1)]\n'
            'print(output)\nprint(error, file=sys.stderr)\nraise SystemExit(code)\n'
        )
        return [sys.executable, str(script)], log, sleeps

    return install


@pytest.mark.parametrize('status', [502, 503, 504])
def test_transient_metadata_failure_can_recover_without_changing_request_profile(child, status):
    command, log, sleeps = child([(1, '', f'ERROR: HTTP Error {status}: temporary upstream failure'),
                                 (0, '{"id":"resolved"}', '')])
    result = runtime.run_ytdlp(command, phase='metadata', timeout=10, capture_stdout=True)
    assert json.loads(result.stdout) == {'id': 'resolved'}
    assert json.loads(log.read_text()) == [[], []]
    assert sleeps == [1.0]


def test_persistent_transient_metadata_error_stops_after_one_recovery(child):
    command, log, sleeps = child([(1, '', 'ERROR: HTTP Error 503: Service Unavailable')])
    with pytest.raises(MediaProbeError) as caught:
        runtime.run_ytdlp(command, phase='metadata', timeout=10)
    assert caught.value.code == 'network_unavailable'
    assert caught.value.retryable is True
    assert len(caught.value.causes) == 2
    assert len(json.loads(log.read_text())) == 2
    assert sleeps == [1.0]


def test_transient_download_error_is_retryable_but_does_not_repeat_partial_download(child):
    command, log, sleeps = child([(1, '', 'ERROR: HTTP Error 503: Service Unavailable')])
    with pytest.raises(MediaProbeError) as caught:
        runtime.run_ytdlp(command, phase='download', timeout=10)
    assert caught.value.retryable is True
    assert json.loads(log.read_text()) == [[]]
    assert sleeps == []


def test_tls_and_transient_recovery_share_budget_and_keep_system_roots(child):
    command, log, sleeps = child([(1, '', 'ERROR: CERTIFICATE_VERIFY_FAILED'),
                                 (1, '', 'ERROR: HTTP Error 503: Service Unavailable'),
                                 (0, '{"id":"resolved"}', '')])
    result = runtime.run_ytdlp(command, phase='metadata', timeout=10, capture_stdout=True)
    assert json.loads(result.stdout) == {'id': 'resolved'}
    assert json.loads(log.read_text()) == [[], ['--compat-options', 'no-certifi'],
                                           ['--compat-options', 'no-certifi']]
    assert sleeps == [1.0]


@pytest.mark.parametrize('message,code', [
    ('ERROR: HTTP Error 401: Unauthorized', 'authentication_required'),
    ('ERROR: HTTP Error 403: Forbidden', 'upstream_access_rejected'),
    ('ERROR: HTTP Error 412: Precondition Failed', 'upstream_access_rejected'),
    ('ERROR: HTTP Error 429: Too Many Requests\nRetry-After: 60', 'rate_limited'),
    ('ERROR: Tunnel connection failed: 403 Forbidden', 'proxy_connect_rejected'),
    ('ERROR: HTTP Error 503: CAPTCHA verification required', 'verification_required'),
    ('ERROR: HTTP Error 503: Login required', 'authentication_required'),
    ('ERROR: HTTP Error 503: Permission denied', 'content_entitlement_required'),
])
def test_access_or_rate_gate_never_uses_transient_recovery(child, message, code):
    command, log, sleeps = child([(1, '', message)])
    with pytest.raises(MediaProbeError) as caught:
        runtime.run_ytdlp(command, phase='metadata', timeout=10)
    assert caught.value.code == code
    assert json.loads(log.read_text()) == [[]]
    assert sleeps == []
    if message.startswith('ERROR: HTTP Error 4'):
        assert caught.value.stage == 'metadata_http'
    if code == 'rate_limited':
        assert caught.value.retry_after == 60
        assert caught.value.retryable is True


def test_known_long_retry_after_is_returned_without_early_transient_retry(child):
    command, log, sleeps = child([(1, '', 'ERROR: HTTP Error 503: Service Unavailable\nRetry-After: 60')])
    with pytest.raises(MediaProbeError) as caught:
        runtime.run_ytdlp(command, phase='metadata', timeout=10)
    assert caught.value.code == 'network_unavailable'
    assert caught.value.retry_after == 60
    assert json.loads(log.read_text()) == [[]]
    assert sleeps == []


@pytest.mark.parametrize('status', [502, 503, 504])
def test_explicit_ip_block_is_not_retried_even_with_transient_http_status(child, status):
    command, log, sleeps = child([(1, '', f'ERROR: HTTP Error {status}: Your IP address is blocked')])
    with pytest.raises(MediaProbeError) as caught:
        runtime.run_ytdlp(command, phase='metadata', timeout=10)
    assert (caught.value.code, caught.value.stage) == ('upstream_access_rejected', 'metadata_http')
    assert caught.value.retryable is False
    assert json.loads(log.read_text()) == [[]]
    assert sleeps == []


def test_http_date_retry_after_is_not_ignored(child):
    when = format_datetime(datetime.now(timezone.utc) + timedelta(minutes=5), usegmt=True)
    command, log, sleeps = child([(1, '', 'ERROR: HTTP Error 503: Service Unavailable\nRetry-After: ' + when)])
    with pytest.raises(MediaProbeError) as caught:
        runtime.run_ytdlp(command, phase='metadata', timeout=10)
    assert 240 <= caught.value.retry_after <= 300
    assert json.loads(log.read_text()) == [[]]
    assert sleeps == []


def test_short_retry_after_sets_the_metadata_recovery_delay(child):
    command, log, sleeps = child([(1, '', 'ERROR: HTTP Error 503: Service Unavailable\nRetry-After: 2'),
                                 (0, '{"id":"resolved"}', '')])
    assert runtime.run_ytdlp(command, phase='metadata', timeout=10, capture_stdout=True).returncode == 0
    assert json.loads(log.read_text()) == [[], []]
    assert sleeps == [2.0]


def test_latest_reported_retry_after_belongs_to_the_terminal_error(child):
    message = ('ERROR: HTTP Error 503: first response\nRetry-After: 60\n'
               'ERROR: HTTP Error 503: terminal response\nRetry-After: 2')
    command, log, sleeps = child([(1, '', message), (0, '{"id":"resolved"}', '')])
    assert runtime.run_ytdlp(command, phase='metadata', timeout=10, capture_stdout=True).returncode == 0
    assert json.loads(log.read_text()) == [[], []]
    assert sleeps == [2.0]


def test_existing_system_roots_profile_is_kept_without_duplicate_options(child):
    command, log, sleeps = child([(1, '', 'ERROR: HTTP Error 503: Service Unavailable'),
                                 (0, '{"id":"resolved"}', '')])
    result = runtime.run_ytdlp([*command, '--compat-options=no-certifi'],
                               phase='metadata', timeout=10, capture_stdout=True)
    assert json.loads(result.stdout) == {'id': 'resolved'}
    assert json.loads(log.read_text()) == [['--compat-options=no-certifi'], ['--compat-options=no-certifi']]
    assert sleeps == [1.0]


def test_last_error_survives_version_warning_and_remains_redacted():
    raw = '\n'.join([
        'WARNING: Your yt-dlp version is older than 90 days. ' + 'Please update. ' * 40,
        'WARNING: Run yt-dlp -U or install the newest release. ' + 'Update instructions. ' * 30,
        'ERROR: Unable to download webpage: HTTP Error 503: Service Unavailable '
        'https://user:private-password@example.test/video?token=private-signature',
        'Cookie: SESSDATA=private-cookie',
    ])
    diagnostic = runtime._safe_diagnostic(raw)
    assert 'ERROR:' in diagnostic and 'HTTP Error 503' in diagnostic
    assert len(diagnostic) <= 320
    assert not any(value in diagnostic for value in ['private-password', 'private-signature', 'private-cookie', 'https://'])


def test_long_terminal_error_keeps_status_and_redacts_non_http_proxy_credentials():
    raw = ('ERROR: ' + 'upstream diagnostic context ' * 30
           + 'HTTP Error 503: Service Unavailable socks5://private-user:private-password@proxy.example/ '
           + 'xsec_token=private-token api_key=private-key')
    diagnostic = runtime._safe_diagnostic(raw)
    assert diagnostic.startswith('ERROR:') and 'HTTP Error 503' in diagnostic
    assert len(diagnostic) <= 320
    assert not any(value in diagnostic for value in ['private-user', 'private-password', 'private-token', 'private-key', 'socks5://'])


def test_metadata_backoff_and_second_process_use_only_remaining_deadline(monkeypatch):
    clock = SimpleNamespace(now=0.0, sleeps=[])
    def sleep(seconds):
        clock.sleeps.append(seconds)
        clock.now += seconds
    monkeypatch.setattr(runtime, 'time', SimpleNamespace(monotonic=lambda: clock.now, sleep=sleep))
    timeouts = []
    def run(command, **options):
        timeouts.append(options['timeout'])
        if len(timeouts) == 1:
            clock.now = 8.5
            return subprocess.CompletedProcess(command, 1, '', 'ERROR: HTTP Error 503: Service Unavailable')
        return subprocess.CompletedProcess(command, 0, '{"id":"resolved"}', '')
    monkeypatch.setattr(runtime.subprocess, 'run', run)
    assert runtime.run_ytdlp(['test-child'], phase='metadata', timeout=10, capture_stdout=True).returncode == 0
    assert timeouts == [10.0, 0.5]
    assert clock.sleeps == [1.0]


def test_insufficient_deadline_does_not_launch_another_process(monkeypatch):
    clock = SimpleNamespace(now=0.0, sleeps=[])
    monkeypatch.setattr(runtime, 'time', SimpleNamespace(monotonic=lambda: clock.now, sleep=clock.sleeps.append))
    calls = []
    def run(command, **options):
        calls.append(command)
        clock.now = 9.5
        return subprocess.CompletedProcess(command, 1, '', 'ERROR: HTTP Error 503: Service Unavailable')
    monkeypatch.setattr(runtime.subprocess, 'run', run)
    with pytest.raises(MediaProbeError) as caught:
        runtime.run_ytdlp(['test-child'], phase='metadata', timeout=10)
    assert (caught.value.code, caught.value.stage) == ('network_timeout', 'metadata_budget')
    assert len(calls) == 1 and clock.sleeps == []
    assert any('503' in cause for cause in caught.value.causes)
