from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from fetchers.downloader import download_media
from fetchers.errors import MediaProbeError


CHUNK = 4 * 1024 * 1024


@pytest.fixture
def http_media():
    servers = []

    def start(respond):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                requested_range = self.headers.get('Range')
                seen.append((self.path, requested_range, self.headers['Accept-Encoding']))
                status, headers, body = respond(self.path, requested_range)
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, str(value))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
        worker.start()
        servers.append((server, worker))
        return f'http://127.0.0.1:{server.server_port}', seen

    yield start

    for server, worker in servers:
        server.shutdown()
        worker.join()
        server.server_close()


def segment(start, end, total, body, **headers):
    return 206, {
        'Content-Range': f'bytes {start}-{end}/{total}',
        'Content-Length': len(body),
        **headers,
    }, body


def test_full_567_recovers_with_bounded_ranges(http_media, tmp_path):
    first = b'a' * CHUNK
    tail = b'end'
    total = CHUNK + len(tail)

    def respond(_path, requested_range):
        if requested_range is None:
            return 567, {}, b''
        if requested_range == 'bytes=0-4194303':
            return segment(0, CHUNK - 1, total, first, ETag='"stable"')
        return segment(CHUNK, total - 1, total, tail, ETag='"stable"')

    origin, seen = http_media(respond)
    destination = tmp_path / 'media.bin'
    progress = []

    result = download_media(
        origin + '/media', destination, user_agent='test',
        range_fallback=True, progress_callback=progress.append,
    )

    assert result == destination
    assert destination.read_bytes() == first + tail
    assert progress[-1] == 100
    assert [
        ('/media', None, 'identity'),
        ('/media', 'bytes=0-4194303', 'identity'),
        ('/media', 'bytes=4194304-4194306', 'identity'),
    ] == seen


def test_successful_full_get_makes_no_fallback_requests(http_media, tmp_path):
    origin, seen = http_media(lambda *_: (200, {'Content-Length': 5}, b'media'))
    destination = tmp_path / 'media.bin'

    download_media(
        origin + '/primary', destination, user_agent='test',
        alternate_urls=[origin + '/backup'], range_fallback=True,
    )

    assert destination.read_bytes() == b'media'
    assert seen == [('/primary', None, 'identity')]


@pytest.mark.parametrize('status', [200, 206])
@pytest.mark.parametrize('declared_length', [False, True])
@pytest.mark.parametrize('provider_size', [None, 5])
def test_unsolicited_whole_object_range_needs_no_fallback(
    http_media, tmp_path, status, declared_length, provider_size,
):
    headers = {'Content-Range': 'bytes 0-4/5', 'Content-Type': 'video/mp4'}
    if declared_length:
        headers['Content-Length'] = 5
    origin, seen = http_media(lambda *_: (status, headers, b'media'))
    destination = tmp_path / 'media.bin'
    progress = []

    download_media(
        origin + '/primary', destination, user_agent='test',
        alternate_urls=[origin + '/backup'], range_fallback=True,
        expected_size=provider_size, progress_callback=progress.append,
    )

    assert destination.read_bytes() == b'media'
    assert not (tmp_path / 'media.bin.download').exists()
    assert seen == [('/primary', None, 'identity')]
    assert progress[-1] == 100


def test_generic_unsolicited_whole_object_200_is_published(http_media, tmp_path):
    origin, seen = http_media(lambda *_: (200, {'Content-Range': 'bytes 0-4/5'}, b'media'))
    destination = tmp_path / 'media.bin'

    download_media(origin + '/media', destination, user_agent='test')

    assert destination.read_bytes() == b'media'
    assert seen == [('/media', None, 'identity')]


def test_backup_full_get_starts_over_after_primary_disconnect(http_media, tmp_path):
    def respond(path, _requested_range):
        if path == '/primary':
            return 200, {'Content-Length': 3 * CHUNK}, b'x' * CHUNK
        return 200, {'Content-Length': 6}, b'backup'

    origin, seen = http_media(respond)
    destination = tmp_path / 'media.bin'

    download_media(
        origin + '/primary', destination, user_agent='test',
        alternate_urls=[origin + '/primary', origin + '/backup'], range_fallback=True,
    )

    assert destination.read_bytes() == b'backup'
    assert not (tmp_path / 'media.bin.download').exists()
    assert seen == [('/primary', None, 'identity'), ('/backup', None, 'identity')]


@pytest.mark.parametrize(
    ('headers', 'body'),
    [
        ({'Content-Length': 0}, b''),
        ({}, b''),
        ({'Content-Type': 'text/html; charset=UTF-8'}, b'<html>unavailable</html>'),
    ],
    ids=['empty-declared', 'empty-close-delimited', 'html-instead-of-media'],
)
def test_invalid_full_response_can_fall_back_to_backup(http_media, tmp_path, headers, body):
    def respond(path, _requested_range):
        if path == '/primary':
            return 200, headers, body
        return 200, {'Content-Length': 6}, b'backup'

    origin, seen = http_media(respond)
    destination = tmp_path / 'media.bin'

    download_media(
        origin + '/primary', destination, user_agent='test',
        alternate_urls=[origin + '/backup'], range_fallback=True,
    )

    assert destination.read_bytes() == b'backup'
    assert seen == [('/primary', None, 'identity'), ('/backup', None, 'identity')]


def test_backup_ranges_start_at_zero_after_primary_invalid_second_range(http_media, tmp_path):
    first = b'a' * CHUNK

    def respond(path, requested_range):
        if requested_range is None:
            return 412 if path == '/primary' else 502, {}, b''
        if path == '/backup':
            return segment(0, 5, 6, b'backup')
        if requested_range == 'bytes=0-4194303':
            return segment(0, CHUNK - 1, CHUNK + 1, first)
        return 200, {'Content-Length': 2}, b'no'

    origin, seen = http_media(respond)
    destination = tmp_path / 'media.bin'

    download_media(
        origin + '/primary', destination, user_agent='test',
        alternate_urls=[origin + '/backup'], range_fallback=True,
    )

    assert destination.read_bytes() == b'backup'
    assert [(path, interval) for path, interval, _ in seen] == [
        ('/primary', None),
        ('/backup', None),
        ('/primary', 'bytes=0-4194303'),
        ('/primary', 'bytes=4194304-4194304'),
        ('/backup', 'bytes=0-4194303'),
    ]


def test_fallback_caps_distinct_sources_and_reports_safe_stage_causes(http_media, tmp_path):
    origin, seen = http_media(lambda *_: (403, {'Set-Cookie': 'SESSION=fixture-cookie'}, b''))
    destination = tmp_path / 'media.bin'
    primary, backup, second, third = (
        origin + '/' + name + '?token=fixture-signed-url'
        for name in ('primary', 'backup', 'second', 'third')
    )

    with pytest.raises(MediaProbeError) as caught:
        download_media(
            primary, destination, user_agent='test',
            alternate_urls=[primary, backup, backup, second, third], range_fallback=True,
        )

    assert [path.split('?')[0] for path, _, _ in seen] == ['/primary', '/backup', '/second'] * 2
    assert [interval for _, interval, _ in seen] == [None] * 3 + ['bytes=0-4194303'] * 3
    diagnostics = str(caught.value) + repr(caught.value.causes)
    assert '403' in diagnostics
    assert any('full' in cause for cause in caught.value.causes)
    assert any('range' in cause for cause in caught.value.causes)
    assert 'fixture-' not in diagnostics
    assert not destination.exists()


@pytest.mark.parametrize('status', [200, 206])
@pytest.mark.parametrize(
    ('headers', 'body'),
    [
        ({'Content-Range': 'bytes 1-2/3'}, b'bc'),
        ({'Content-Range': 'bytes 0-1/3'}, b'ab'),
        ({'Content-Range': 'bytes 0-3/3'}, b'abcd'),
        ({'Content-Range': 'bytes 0-2/*'}, b'abc'),
        ({'Content-Range': 'bytes 0-2/3', 'Content-Length': 2}, b'ab'),
        ({'Content-Range': 'bytes 0-2/3', 'Content-Length': 3}, b'ab'),
        ({'Content-Range': 'bytes 0-2/3'}, b'ab'),
        ({'Content-Range': 'bytes 0-2/3'}, b'abcd'),
        ({'Content-Range': 'bytes 0-2/3', 'Content-Encoding': 'gzip'}, b'abc'),
        ({'Content-Range': 'bytes 0-2/3', 'Content-Type': 'multipart/byteranges; boundary=a'}, b'abc'),
    ],
    ids=['wrong-start', 'wrong-end', 'impossible-end', 'unknown-total', 'length-mismatch',
         'disconnect', 'short-close-delimited', 'long-close-delimited', 'encoded', 'multipart'],
)
def test_invalid_range_response_never_publishes(http_media, tmp_path, status, headers, body):
    origin, _ = http_media(lambda _, interval: (status, headers, body) if interval else (567, {}, b''))
    destination = tmp_path / 'media.bin'

    with pytest.raises(MediaProbeError):
        download_media(origin + '/media', destination, user_agent='test', range_fallback=True)

    assert not destination.exists()
    assert not (tmp_path / 'media.bin.download').exists()


@pytest.mark.parametrize('change', ['total', 'etag', 'last-modified', 'missing-validator'])
def test_range_representation_cannot_change_mid_download(http_media, tmp_path, change):
    validators = {'ETag': '"one"', 'Last-Modified': 'Mon, 30 Nov 2026 00:00:00 GMT'}

    def respond(_path, requested_range):
        if requested_range is None:
            return 567, {}, b''
        if requested_range == 'bytes=0-4194303':
            return segment(0, CHUNK - 1, CHUNK + 2, b'a' * CHUNK, **validators)
        updated = dict(validators)
        if change == 'etag':
            updated['ETag'] = '"two"'
        elif change == 'last-modified':
            updated['Last-Modified'] = 'Tue, 01 Dec 2026 00:00:00 GMT'
        elif change == 'missing-validator':
            updated.pop('ETag')
        return segment(CHUNK, CHUNK + 1, CHUNK + (3 if change == 'total' else 2), b'bc', **updated)

    origin, _ = http_media(respond)
    destination = tmp_path / 'media.bin'

    with pytest.raises(MediaProbeError):
        download_media(origin + '/media', destination, user_agent='test', range_fallback=True)

    assert not destination.exists()


@pytest.mark.parametrize('status', [401, 429])
@pytest.mark.parametrize('when', ['primary-full', 'backup-full', 'primary-range'])
def test_authentication_and_rate_limits_stop_fallback(http_media, tmp_path, status, when):
    def respond(path, requested_range):
        if (when == 'primary-range' and requested_range) or (
            when == 'backup-full' and path == '/backup'
        ) or when == 'primary-full':
            return status, {'Retry-After': '13'}, b''
        return 567, {}, b''

    origin, seen = http_media(respond)
    destination = tmp_path / 'media.bin'

    with pytest.raises(MediaProbeError) as caught:
        download_media(
            origin + '/primary', destination, user_agent='test',
            alternate_urls=[origin + '/backup'], range_fallback=True,
        )

    expected = [('/primary', None)]
    if when != 'primary-full':
        expected.append(('/backup', None))
    if when == 'primary-range':
        expected.append(('/primary', 'bytes=0-4194303'))
    assert [(path, interval) for path, interval, _ in seen] == expected
    assert caught.value.code == ('rate_limited' if status == 429 else 'authentication_required')
    if status == 429:
        assert caught.value.retry_after == 13
    assert not destination.exists()


def test_range_total_byte_cap_stops_before_other_candidates(http_media, tmp_path, monkeypatch):
    def respond(_path, requested_range):
        return segment(0, 4, 5, b'abcde') if requested_range else (567, {}, b'')

    monkeypatch.setattr('fetchers.downloader.MAX_REMOTE_DOWNLOAD_BYTES', 4)
    origin, seen = http_media(respond)
    destination = tmp_path / 'media.bin'

    with pytest.raises(RuntimeError, match='下载上限'):
        download_media(
            origin + '/primary', destination, user_agent='test',
            alternate_urls=[origin + '/backup'], range_fallback=True,
        )

    assert [path for path, _, _ in seen] == ['/primary', '/backup', '/primary']
    assert not destination.exists()


def test_range_ignoring_full_response_is_accepted_only_at_zero(http_media, tmp_path):
    origin, seen = http_media(lambda _, interval: (200, {'Content-Length': 5}, b'media') if interval else (567, {}, b''))
    destination = tmp_path / 'media.bin'

    download_media(origin + '/media', destination, user_agent='test', range_fallback=True)

    assert destination.read_bytes() == b'media'
    assert [interval for _, interval, _ in seen] == [None, 'bytes=0-4194303']


def test_range_ignoring_whole_object_200_is_accepted_at_zero(http_media, tmp_path):
    def respond(_path, interval):
        return (200, {'Content-Range': 'bytes 0-4/5'}, b'media') if interval else (567, {}, b'')

    origin, seen = http_media(respond)
    destination = tmp_path / 'media.bin'

    download_media(origin + '/media', destination, user_agent='test', range_fallback=True)

    assert destination.read_bytes() == b'media'
    assert [interval for _, interval, _ in seen] == [None, 'bytes=0-4194303']


def test_range_ignoring_whole_object_200_cannot_append_to_prefix(http_media, tmp_path):
    def respond(_path, interval):
        if interval is None:
            return 567, {}, b''
        if interval == 'bytes=0-4194303':
            return segment(0, CHUNK - 1, CHUNK + 1, b'a' * CHUNK)
        return 200, {'Content-Range': 'bytes 0-4/5', 'Content-Length': 5}, b'media'

    origin, seen = http_media(respond)
    destination = tmp_path / 'media.bin'

    with pytest.raises(MediaProbeError):
        download_media(origin + '/media', destination, user_agent='test', range_fallback=True)

    assert not destination.exists()
    assert not (tmp_path / 'media.bin.download').exists()
    assert [interval for _, interval, _ in seen] == [None, 'bytes=0-4194303', 'bytes=4194304-4194304']


def test_unsolicited_whole_object_200_checks_provider_size(http_media, tmp_path):
    origin, _ = http_media(lambda *_: (200, {'Content-Range': 'bytes 0-4/5'}, b'media'))
    destination = tmp_path / 'media.bin'

    with pytest.raises(MediaProbeError):
        download_media(origin + '/media', destination, user_agent='test', range_fallback=True, expected_size=6)

    assert not destination.exists()
    assert not (tmp_path / 'media.bin.download').exists()


def test_range_ignoring_200_cannot_advertise_partial_content(http_media, tmp_path):
    def respond(_path, requested_range):
        return (200, {'Content-Range': 'bytes 0-2/5'}, b'abc') if requested_range else (567, {}, b'')

    origin, _ = http_media(respond)
    destination = tmp_path / 'media.bin'

    with pytest.raises(MediaProbeError):
        download_media(origin + '/media', destination, user_agent='test', range_fallback=True)

    assert not destination.exists()


@pytest.mark.parametrize('status', [404, 501])
def test_ineligible_http_status_does_not_trigger_fallback(http_media, tmp_path, status):
    origin, seen = http_media(lambda *_: (status, {}, b''))
    destination = tmp_path / 'media.bin'

    with pytest.raises(MediaProbeError):
        download_media(
            origin + '/primary', destination, user_agent='test',
            alternate_urls=[origin + '/backup'], range_fallback=True,
        )

    assert [path for path, _, _ in seen] == ['/primary']
    assert not destination.exists()


def test_range_fallback_stops_at_request_limit(http_media, tmp_path, monkeypatch):
    monkeypatch.setattr('fetchers.downloader._MAX_RANGE_REQUESTS', 2, raising=False)
    first = b'a' * CHUNK

    def respond(_path, requested_range):
        if requested_range is None:
            return 567, {}, b''
        start, end = map(int, requested_range.removeprefix('bytes=').split('-'))
        return segment(start, end, 3 * CHUNK, first)

    origin, seen = http_media(respond)
    destination = tmp_path / 'media.bin'

    with pytest.raises(MediaProbeError):
        download_media(origin + '/media', destination, user_agent='test', range_fallback=True)

    assert [interval for _, interval, _ in seen] == [None, 'bytes=0-4194303', 'bytes=4194304-8388607']
    assert not destination.exists()


@pytest.mark.parametrize('failure', ['disk', 'cancelled'])
def test_local_failures_do_not_trigger_fallback(http_media, tmp_path, failure):
    origin, seen = http_media(lambda *_: (200, {'Content-Length': 5}, b'media'))
    destination = tmp_path / 'media.bin'

    def cancel(_percent):
        raise RuntimeError('cancelled')

    if failure == 'disk':
        destination = tmp_path / 'missing' / 'media.bin'

    with pytest.raises(FileNotFoundError if failure == 'disk' else RuntimeError):
        download_media(
            origin + '/primary', destination, user_agent='test',
            alternate_urls=[origin + '/backup'], range_fallback=True,
            progress_callback=cancel if failure == 'cancelled' else None,
        )

    assert [path for path, _, _ in seen] == ['/primary']
    assert not destination.exists()


def test_generic_unsolicited_partial_response_is_not_published(http_media, tmp_path):
    origin, _ = http_media(lambda *_: segment(0, 2, 5, b'abc'))
    destination = tmp_path / 'media.bin'

    with pytest.raises(RuntimeError):
        download_media(origin + '/media', destination, user_agent='test')

    assert not destination.exists()


def test_generic_416_never_validates_existing_file(http_media, tmp_path):
    origin, seen = http_media(lambda *_: (416, {'Content-Range': 'bytes */5'}, b''))
    destination = tmp_path / 'media.bin'
    partial = tmp_path / 'media.bin.download'
    partial.write_bytes(b'wrong')

    with pytest.raises(Exception):
        download_media(origin + '/media', destination, user_agent='test')

    assert not destination.exists()
    assert partial.read_bytes() == b'wrong'
    assert [interval for _, interval, _ in seen] == ['bytes=5-']


@pytest.mark.parametrize('whole_object_range', [False, True])
@pytest.mark.parametrize('status,headers,body,code', [
    (403, {'CF-Mitigated': 'challenge'}, b'', 'verification_required'),
    (200, {'CF-Mitigated': 'challenge'}, b'media', 'verification_required'),
    (200, {'Content-Type': 'text/html'}, b'<html>Captcha verification required</html>', 'verification_required'),
    (200, {'Content-Type': 'text/html'}, b'<html>Please log in to continue</html>', 'authentication_required'),
    (403, {'Content-Type': 'text/plain'}, b'Membership required', 'content_entitlement_required'),
    (401, {'Content-Type': 'text/html'}, b'<html>Captcha verification required</html>', 'authentication_required'),
    (429, {'Content-Type': 'text/html'}, b'<html>Captcha verification required</html>', 'rate_limited'),
    (403, {'Content-Type': 'application/json'}, '{"code":-101,"message":"账号未登录"}'.encode(), 'authentication_required'),
    (200, {'Content-Type': 'application/json'}, b'{"code":-101}', 'authentication_required'),
    (200, {'Content-Type': 'application/json'}, b'{"code":-352}', 'verification_required'),
])
def test_explicit_download_denial_stops_all_candidates(
    http_media, tmp_path, status, headers, body, code, whole_object_range,
):
    if whole_object_range:
        headers = {'Content-Range': f'bytes 0-{max(0, len(body) - 1)}/{len(body)}', **headers}
    origin, seen = http_media(lambda *_: (status, {'Content-Length': len(body), **headers}, body))
    destination = tmp_path / 'media.bin'
    with pytest.raises(MediaProbeError) as caught:
        download_media(origin + '/primary', destination, user_agent='test',
                       alternate_urls=[origin + '/backup'], range_fallback=True)
    assert caught.value.code == code
    assert len(seen) == 1
    assert not destination.exists()


def test_ambiguous_full_eof_requires_verified_ranges(http_media, tmp_path):
    payload = b'the complete selected media'

    def respond(_path, interval):
        if interval is None:
            return 200, {'Content-Type': 'video/mp4'}, payload[:5]
        return segment(0, len(payload) - 1, len(payload), payload)

    origin, seen = http_media(respond)
    destination = tmp_path / 'media.bin'
    download_media(origin + '/media', destination, user_agent='test', range_fallback=True)
    assert destination.read_bytes() == payload
    assert len(seen) == 2


@pytest.mark.parametrize('declared', [False, True])
def test_expected_provider_size_rejects_short_objects(http_media, tmp_path, declared):
    payload = b'truncated'
    headers = {'Content-Length': len(payload)} if declared else {}
    origin, _ = http_media(lambda *_: (200, headers, payload))
    destination = tmp_path / 'media.bin'
    with pytest.raises(MediaProbeError):
        download_media(origin + '/media', destination, user_agent='test',
                       range_fallback=True, expected_size=len(payload) + 100)
    assert not destination.exists()


@pytest.mark.parametrize('body', [b'{"code":[]}', b'{"code":{}}'])
def test_malformed_json_error_code_can_use_backup(http_media, tmp_path, body):
    def respond(path, _interval):
        if path == '/primary':
            return 200, {'Content-Type': 'application/json', 'Content-Length': len(body)}, body
        return 200, {'Content-Type': 'video/mp4', 'Content-Length': 5}, b'media'

    origin, seen = http_media(respond)
    destination = tmp_path / 'media.bin'
    download_media(origin + '/primary', destination, user_agent='test',
                   alternate_urls=[origin + '/backup'], range_fallback=True)
    assert destination.read_bytes() == b'media'
    assert len(seen) == 2
