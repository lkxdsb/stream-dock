"""Exercise recovered request headers and selected-stream recovery over real HTTP."""
import os
import re
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

os.environ['STREAMDOCK_TASK_STORAGE_PATH'] = ''

from fetchers.adapters.bilibili import BilibiliAdapter
from fetchers.models import ExportRequest, MediaFetchResult, MediaStream
from fetchers.pipeline import export_resolved_media


@pytest.fixture
def controlled_bilibili(tmp_path):
    source = tmp_path / 'source.mp4'
    subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
                    'testsrc2=size=96x64:rate=12:duration=0.5', '-f', 'lavfi', '-i',
                    'sine=frequency=700:duration=0.5', '-c:v', 'libx264', '-c:a', 'aac',
                    '-shortest', str(source)], check=True)
    data = source.read_bytes()
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            ua = self.headers.get('User-Agent')
            interval = self.headers.get('Range')
            seen.append((self.path, ua, interval))
            status, body, extra = 200, data, {}
            if ua != 'curl/8.7.1':
                status, body = 403, b'wrong client'
            elif self.path.startswith('/redirect-referer') and self.headers.get('Referer') != 'https://www.bilibili.com/video/BV1xx411c7mD/':
                status, body = 403, b'wrong referer'
            elif self.path.startswith('/primary'):
                status, body = 567, b'blocked primary'
            elif self.path.startswith('/backup') and not interval:
                status, body = 403, b'finite range required'
            elif interval:
                match = re.fullmatch(r'bytes=(\d+)-(\d*)', interval)
                if not match:
                    status, body = 400, b'bad range'
                else:
                    start = int(match.group(1))
                    end = min(int(match.group(2) or len(data) - 1), len(data) - 1)
                    status, body = 206, data[start:end + 1]
                    extra['Content-Range'] = f'bytes {start}-{end}/{len(data)}'
            self.send_response(status)
            self.send_header('Content-Type', 'video/mp4' if status in (200, 206) else 'text/plain')
            self.send_header('Content-Length', str(len(body)))
            for key, value in extra.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        yield base, data, seen
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def resolved(base, path='/primary'):
    video = MediaStream(base + path, 'video', 'mp4', 'h264', 96, 64,
                        quality_label='fixture', alternate_urls=[base + '/backup'])
    return MediaFetchResult('bilibili', 'video', 'fallback integration',
                            'https://www.bilibili.com/video/BV1Ci1Az5EsP/',
                            'https://www.bilibili.com/video/BV1Ci1Az5EsP/', None, None,
                            video_streams=[video], preferred_video=video,
                            request_user_agent='curl/8.7.1')


def test_export_reuses_recovered_ua_and_recovers_same_stream(controlled_bilibili, tmp_path):
    base, _, seen = controlled_bilibili
    result = export_resolved_media(resolved(base), export_request=ExportRequest(str(tmp_path / 'out'), 'mp4'),
                                   adapter=BilibiliAdapter(), normalized_link='https://www.bilibili.com/')
    assert result['validation']['valid'] is True
    assert Path(result['output_file']).stat().st_size > 0
    assert seen and all(ua == 'curl/8.7.1' for _, ua, _ in seen)
    assert any(path == '/backup' and interval is not None for path, _, interval in seen)


def test_web_sampling_reuses_recovered_ua(controlled_bilibili):
    from app import serialize_probe_result
    base, _, seen = controlled_bilibili
    result = serialize_probe_result(resolved(base, '/readable'))
    assert result['videoStreams'][0]['resourceStatus'] == 'sampled'
    assert seen and seen[0][1] == 'curl/8.7.1'


def test_export_checks_declared_stream_size_before_publication(controlled_bilibili, tmp_path):
    from dataclasses import replace
    from fetchers.errors import MediaProbeError
    base, data, _ = controlled_bilibili
    media = resolved(base)
    stream = replace(media.preferred_video, filesize=len(data) + 100)
    media = replace(media, preferred_video=stream, video_streams=[stream])
    output = tmp_path / 'out'
    with pytest.raises(MediaProbeError):
        export_resolved_media(media, export_request=ExportRequest(str(output), 'mp4'),
                              adapter=BilibiliAdapter(), normalized_link=media.source_url)
    assert not list(output.glob('*.mp4'))


@pytest.mark.parametrize('action', ['sample', 'export'])
def test_redirected_page_referer_follows_resolved_media(controlled_bilibili, tmp_path, action):
    from dataclasses import replace
    base, _, _ = controlled_bilibili
    media = resolved(base, '/redirect-referer')
    stream = replace(media.preferred_video, alternate_urls=[])
    media = replace(media, final_url='https://www.bilibili.com/video/BV1xx411c7mD/',
                    video_streams=[stream], preferred_video=stream)
    if action == 'sample':
        from app import serialize_probe_result
        assert serialize_probe_result(media)['videoStreams'][0]['resourceStatus'] == 'sampled'
    else:
        result = export_resolved_media(media, export_request=ExportRequest(str(tmp_path / 'out'), 'mp4'),
                                       adapter=BilibiliAdapter(), normalized_link=media.source_url)
        assert result['validation']['valid'] is True


def test_diagnostic_checks_provider_size(controlled_bilibili, tmp_path):
    from fetchers.diagnostic_download import _download
    import time
    base, data, _ = controlled_bilibili
    stream = MediaStream(base + '/readable', 'video', filesize=len(data) + 100)
    with pytest.raises(RuntimeError, match='声明|完整|大小|长度'):
        _download(stream, tmp_path / 'short.mp4', {'User-Agent': 'curl/8.7.1', 'Referer': base}, time.monotonic() + 20)


def test_diagnostic_rejects_incomplete_206_object(controlled_bilibili, tmp_path):
    from fetchers.diagnostic_download import _download
    import time
    base, _, _ = controlled_bilibili
    stream = MediaStream(base + '/readable', 'video')
    with pytest.raises(RuntimeError, match='完整|范围|partial|range'):
        _download(stream, tmp_path / 'partial.mp4',
                  {'User-Agent': 'curl/8.7.1', 'Referer': base, 'Range': 'bytes=0-1023'}, time.monotonic() + 20)


def test_probe_failure_trace_is_logged_with_safe_causes(monkeypatch, caplog):
    import asyncio
    import httpx
    from app import app
    from fetchers.errors import MediaProbeError

    def rejected(*args, **kwargs):
        raise MediaProbeError('upstream_access_rejected', 'metadata', '元数据请求被拒绝',
                              causes=['browser web-page: HTTP 412', 'browser api-view-fallback: HTTP 403',
                                      'curl web-page: HTTP 403', 'curl api-view-fallback: HTTP 412'])

    monkeypatch.setattr('fetchers.probe_worker.probe_with_budget', rejected)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url='http://testserver') as client:
            return await client.post('/api/probe', json={'link': 'https://www.bilibili.com/video/BV1Ci1Az5EsP/'})

    response = asyncio.run(run()).json()
    assert response['success'] is False
    assert response['traceId'] in caplog.text
    assert 'HTTP 412' in caplog.text
    assert response['errorInfo']['causes'][-1] == 'curl api-view-fallback: HTTP 412'
    assert len(response['errorInfo']['causes']) == 4
