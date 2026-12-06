"""Input-first routing exercises real local media and conversion outputs."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
from pathlib import Path
import subprocess
import threading

from PIL import Image
import pytest

from fetchers.models import ImageAsset, MediaFetchResult


@pytest.fixture
def media_shortcut(monkeypatch):
    buffer = BytesIO()
    Image.new('RGB', (10, 12), 'blue').save(buffer, format='PNG')
    body = buffer.getvalue()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header('Content-Type', 'image/png')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    link = f'http://127.0.0.1:{server.server_port}/post'

    class Adapter:
        platform_name = 'douyin'

        def normalize_link(self, value):
            return value

        def fetch_media(self, value):
            return MediaFetchResult('douyin', 'images', '快捷入口作品', value, value, None, '测试作者',
                                    image_assets=[ImageAsset(link + '/image.png')])

    monkeypatch.setattr('fetchers.pipeline.detect_platform_adapter', lambda _: Adapter())

    def direct(function, args=(), *, timeout_seconds, on_progress=None):
        return function(*args, progress=on_progress or (lambda _: None))

    monkeypatch.setattr('streamdock.media.run_worker', direct)
    try:
        yield link
    finally:
        server.shutdown()
        server.server_close()
        worker.join()


@pytest.mark.parametrize('prefix', [[], ['--json', '--quiet']])
@pytest.mark.parametrize('share_text', [False, True])
def test_link_shortcut_downloads_default_without_prompt(media_shortcut, tmp_path, capsys, prefix, share_text):
    from streamdock.cli import main
    value = f'分享文案 {media_shortcut} 复制打开' if share_text else media_shortcut
    args = [*prefix, value, '-o', str(tmp_path / 'out'), '--json']
    assert main(args) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload['command'] == 'media.download'
    result = payload['results'][0]
    assert result['mediaKind'] == 'images'
    assert result['validation']['valid'] is True
    assert any(Path(item['path']).suffix == '.zip' and Path(item['path']).is_file() for item in result['outputs'])


def test_explicit_media_command_still_downloads(media_shortcut, tmp_path, capsys):
    from streamdock.cli import main
    assert main(['media', 'download', media_shortcut, '--format', 'zip', '-o', str(tmp_path / 'out'), '--json']) == 0
    assert json.loads(capsys.readouterr().out)['summary']['succeeded'] == 1


def test_existing_local_path_wins_over_embedded_url(tmp_path, capsys):
    from streamdock.cli import main
    source = tmp_path / 'https:' / 'example.test' / 'data.csv'
    source.parent.mkdir(parents=True)
    source.write_text('name,score\nAda,42\n')
    spelling = str(source).replace('https:/', 'https://')
    assert main([spelling, '--to', 'json', '-o', str(tmp_path / 'out'), '--json']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['command'] == 'convert'
    output = Path(result['results'][0]['outputs'][0]['path'])
    assert json.loads(output.read_text()) == [{'name': 'Ada', 'score': '42'}]


def test_missing_explicit_local_path_does_not_become_media_download(media_shortcut, tmp_path, capsys):
    from streamdock.cli import main
    source = tmp_path / 'https:' / 'missing.test' / 'data.csv'
    spelling = str(source).replace('https:/', 'https://')
    assert main([spelling, '--to', 'json', '-o', str(tmp_path / 'out'), '--json']) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload['command'] == 'convert'
    assert payload['results'][0]['error']['code'] == 'invalid_input'


def test_unknown_home_user_keeps_json_error_contract(capsys):
    from streamdock.cli import main
    assert main(['~streamdock-user-not-present-a9d3/data.csv', '--to', 'json', '--json']) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload['schemaVersion'] == 1
    assert payload['success'] is False


def test_media_format_discovery_includes_automatic_and_images(capsys):
    from streamdock.cli import main
    assert main(['formats', '--media', '--json']) == 0
    payload = json.loads(capsys.readouterr().out)
    formats = {r['format']: r for r in payload['results']}
    assert formats['auto']['kind'] == 'auto'
    assert formats['zip']['kind'] == 'images'
    assert formats['mp4']['kind'] == 'video'


def test_cli_video_options_produce_requested_audio_sample_rate(tmp_path, capsys):
    from streamdock.cli import main
    source = tmp_path / 'clip.webm'
    subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
                    'testsrc2=size=96x64:rate=12:duration=0.5', '-f', 'lavfi', '-i',
                    'sine=frequency=500:duration=0.5', '-c:v', 'libvpx-vp9', '-c:a', 'libopus',
                    '-shortest', str(source)], check=True)
    assert main([str(source), '--to', 'mp4', '--video-bitrate', '300',
                 '--hardware-acceleration', 'software', '--audio-sample-rate', '16000',
                 '-o', str(tmp_path / 'out'), '--json']) == 0
    payload = json.loads(capsys.readouterr().out)
    path = payload['results'][0]['outputs'][0]['path']
    probe = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'a:0', '-show_entries',
                            'stream=sample_rate', '-of', 'json', path], check=True, capture_output=True, text=True)
    assert json.loads(probe.stdout)['streams'][0]['sample_rate'] == '16000'
