import pytest
import requests
from converters.registry import CAPABILITIES
from fetchers.registry import get_registered_adapters
from error_guidance import contextual, summarize_batches
from error_catalog import classify_error


@pytest.mark.parametrize('platform', [a.platform_name for a in get_registered_adapters()])
def test_platform_context(platform):
    info = contextual(classify_error('No media URL captured'), platform=platform)
    assert info['platform'] == platform and info['platformLabel'] in info['steps'][0]
    assert '登录过期' not in info['steps'][0]


@pytest.mark.parametrize('engine', sorted({cap.engine for cap in CAPABILITIES}))
def test_engine_context(engine):
    cap = next(c for c in CAPABILITIES if c.engine == engine)
    info = contextual(classify_error('unexpected fixture'), source=cap.source, target=cap.target)
    assert info['engine'] == engine
    assert info['engineLabel'] in info['steps'][0]


def test_summary():
    rows = [dict(payload=dict(batchId='b',batchIndex=i,batchSize=4),outcome=value,status=value)
            for i,value in enumerate(('failed','partial','needs_action','pending'))]
    rows[0]['errorInfo'] = {'code':'format_mismatch'}
    rows.append(dict(payload=dict(rows[0]['payload'],retryOf='old'),status='completed'))
    stats = summarize_batches(rows)['b']
    assert stats['counts'] == {'failed':1,'partial':1,'needs_action':1,'pending':1}
    assert stats['errors'] == {'format_mismatch':1,'attachment':1,'unknown_error':1}
    assert stats['total'] == 4


@pytest.mark.parametrize('status', [401,403,412,429,500,502,503,504])
def test_retry_policy(status):
    from fetchers.read_retry import retry_read
    calls = []
    def get(url,**kwargs):
        response = requests.Response()
        response.status_code = status if not calls else 200
        response._content_consumed = True
        calls.append(url)
        return response
    retry_read(get, 'https://example.org',timeout=3)
    assert len(calls) == (2 if status in (502,503,504) else 1)


@pytest.mark.parametrize('exc,expected', [
    (requests.Timeout(), 2), (requests.ConnectionError('connection reset'), 2),
    (requests.exceptions.ProxyError('connection reset'), 1),
    (requests.exceptions.SSLError('certificate'), 1), (requests.ConnectionError('refused'), 1)])
def test_transport_limits(exc, expected):
    from unittest.mock import Mock
    from fetchers.read_retry import retry_read
    get = Mock(side_effect=exc)
    with pytest.raises(type(exc)):
        retry_read(get, 'https://example.org', timeout=3)
    assert get.call_count == expected


def test_metadata_shares_one_budget():
    from unittest.mock import Mock
    from fetchers.read_retry import retry_read, retry_used
    token = retry_used.set(False)
    try:
        get = Mock(side_effect=requests.Timeout())
        for _ in range(2):
            with pytest.raises(requests.Timeout):
                retry_read(get, 'https://example.org', timeout=3)
        assert get.call_count == 3
    finally:
        retry_used.reset(token)


def test_retry_after_and_stream_block_retry():
    from unittest.mock import Mock
    from fetchers.read_retry import retry_read
    response = requests.Response()
    response.status_code = 503
    response.headers['Retry-After'] = '5'
    get = Mock(return_value=response)
    retry_read(get, 'https://example.org', timeout=3)
    response.headers.clear()
    retry_read(get, 'https://example.org', timeout=3, stream=True)
    assert get.call_count == 2


def test_real_http_transient_and_blocked(tmp_path):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    from fetchers.pipeline import _read_metadata
    from fetchers.auth_context import scoped_request
    import json

    path = tmp_path / 'response.json'
    path.write_text('{"title":"测试😀"}', encoding='utf-8')
    seen = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen[self.path] = seen.get(self.path, 0) + 1
            code = int(self.path[1:]) if seen[self.path] == 1 else 200
            self.send_response(code)
            self.end_headers()
            if code == 200:
                self.wfile.write(path.read_bytes())

    class Reader:
        def fetch_media(self, url):
            return scoped_request('get', url, timeout=3)

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = 'http://127.0.0.1:' + str(server.server_port)
            assert json.loads(_read_metadata(Reader(), base + '/503').content)['title'] == '测试😀'
            assert _read_metadata(Reader(), base + '/429').status_code == 429
            assert seen == {'/503': 2, '/429': 1}
        finally:
            server.shutdown()
            thread.join(3)


def test_history_is_offline(monkeypatch):
    from error_guidance import platform_for_link
    monkeypatch.setattr(requests, 'get', lambda *a, **kw: pytest.fail('network during history rendering'))
    assert platform_for_link('微博 https://t.cn/test') == 'weibo'
    assert not platform_for_link('https://notyoutube.com/watch?v=1')


@pytest.mark.parametrize('raw,code', [
    ('XLSX 含多个非空工作表', 'multiple_sheets'),
    ('Bilibili 分 P 参数 p 超出视频分集范围', 'invalid_page'),
    ('缺少 LibreOffice，无法执行 Office 基础转换', 'dependency_unavailable'),
    ('No Weibo video stream found', 'media_unavailable'),
    ('ZIP 成员已加密，请输入解压密码', 'archive_password'),
    ('EPUB 图片资源缺失或类型不正确', 'ebook_asset'),
    ('ffmpeg 转换失败：unknown encoder', 'engine_failed'),
])
def test_decisive_message(raw, code):
    assert classify_error(raw)['code'] == code
