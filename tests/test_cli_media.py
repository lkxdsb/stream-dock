"""Controlled local media exercises the CLI adapter and shared export path."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import importlib
import json
from pathlib import Path
import shutil
import subprocess
import threading
from types import SimpleNamespace

from PIL import Image
import pytest

from fetchers.adapters.base import BasePlatformAdapter
from fetchers.models import ExportRequest, ImageAsset, MediaFetchResult, MediaStream, SubtitleTrack
from fetchers.stream_identity import stream_id


class LocalAdapter(BasePlatformAdapter):
    platform_name = 'douyin'
    download_user_agent = 'test-agent'

    def __init__(self, base_url):
        self.base_url = base_url
        self.calls = []

    def normalize_link(self, raw_link):
        return raw_link

    def fetch_media(self, normalized_link):
        self.calls.append(normalized_link)
        if normalized_link.endswith('/broken'):
            raise RuntimeError('parse failed https://cdn.example/file?signature=private Cookie: token=hidden')
        kind = normalized_link.rsplit('/', 1)[-1]
        video = MediaStream(self.base_url + '/video.mp4?signature=private', 'video', 'mp4', 'h264', 96, 64, quality_label='64p')
        audio = MediaStream(self.base_url + '/audio.m4a?signature=private', 'audio', 'm4a', 'aac', bitrate=64000)
        return MediaFetchResult(
            platform=self.platform_name, content_type=kind, title='受控媒体',
            source_url=normalized_link, final_url=normalized_link + '?token=private',
            cover_url=self.base_url + '/missing-cover.jpg', author='fixture',
            video_streams=[video] if kind == 'video' else [],
            audio_streams=[audio] if kind in {'audio', 'video'} else [],
            preferred_video=video if kind == 'video' else None,
            preferred_audio=audio if kind in {'audio', 'video'} else None,
            image_assets=[ImageAsset(self.base_url + '/image.png')] if kind == 'images' else [],
            subtitle_tracks=[SubtitleTrack(self.base_url + '/missing.vtt', language='zh', format='vtt')],
            metadata={'raw_cookie': 'hidden', 'capture_strategy': 'controlled-http', 'verification': {'status': 'candidate'}},
        )


@pytest.fixture
def local_media(tmp_path):
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('FFmpeg and FFprobe are needed for controlled media samples')
    root = tmp_path / 'source'
    root.mkdir()
    for args in (
        ['-f', 'lavfi', '-i', 'color=c=black:s=96x64:d=0.3', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(root / 'video.mp4')],
        ['-f', 'lavfi', '-i', 'sine=frequency=800:duration=0.3', '-c:a', 'aac', str(root / 'audio.m4a')],
    ):
        subprocess.run(['ffmpeg', '-y', *args], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    Image.new('RGB', (12, 20), 'red').save(root / 'image.png')

    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Handler, directory=str(root)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def cli_args(tmp_path, inputs, **overrides):
    values = dict(media_action='download', inputs=inputs, input_file=None, output=str(tmp_path / 'out'),
                  format='auto', stream=None, quality=None, save_assets=False, subtitle_strategy=None,
                  cookies_file=None, timeout=None, fail_fast=False, json=True, quiet=True)
    values.update(overrides)
    return SimpleNamespace(**values)


def media_module(monkeypatch, adapter):
    media = importlib.import_module('streamdock.media')
    monkeypatch.setattr('fetchers.pipeline.detect_platform_adapter', lambda value: adapter)
    monkeypatch.setattr(media, 'run_worker', lambda function, args=(), *, timeout_seconds, on_progress=None:
                        function(*args, progress=on_progress or (lambda *args: None)))
    return media


def test_shared_export_uses_resolved_media_without_refetching(local_media, tmp_path):
    from fetchers import pipeline
    adapter = LocalAdapter(local_media)
    fetched = adapter.fetch_media(local_media + '/video')
    export_resolved = getattr(pipeline, 'export_resolved_media', None)
    assert callable(export_resolved), 'the shared resolved-media export entry point is missing'
    result = export_resolved(fetched, export_request=ExportRequest(str(tmp_path / 'export'), 'mp4'),
                             adapter=adapter, normalized_link=local_media + '/video')
    assert adapter.calls == [local_media + '/video']
    assert result['validation']['valid']
    assert result['validation']['hasVideo']
    assert result['validation']['hasAudio']
    assert Path(result['output_file']).exists()


def test_probe_exposes_stable_streams_without_signed_urls(local_media, tmp_path, monkeypatch):
    media = media_module(monkeypatch, LocalAdapter(local_media))
    payload, code = media.run(cli_args(tmp_path, [local_media + '/video'], media_action='probe'))
    assert code == 0
    item = payload['results'][0]
    assert item['status'] == 'success'
    assert item['platform'] == 'douyin'
    assert item['mediaKind'] == 'video'
    assert item['streams']['video'][0]['id'].startswith('sid:')
    assert item['streams']['video'][0]['height'] == 64
    encoded = json.dumps(payload)
    assert 'signature' not in encoded
    assert 'raw_cookie' not in encoded
    assert 'private' not in encoded


@pytest.mark.parametrize(('kind', 'extension'), [('video', '.mp4'), ('audio', '.m4a'), ('images', '.zip')])
def test_auto_download_publishes_validated_original_media(local_media, tmp_path, monkeypatch, kind, extension):
    adapter = LocalAdapter(local_media)
    media = media_module(monkeypatch, adapter)
    payload, code = media.run(cli_args(tmp_path, [local_media + '/' + kind]))
    assert code == 0, payload
    item = payload['results'][0]
    assert item['validation']['valid'] is True
    paths = [Path(output['path']) for output in item['outputs']]
    assert any(path.suffix == extension for path in paths)
    assert all(path.exists() and path.is_relative_to(tmp_path / 'out') for path in paths)
    assert adapter.calls == [local_media + '/' + kind]
    if kind == 'images':
        assert any(path.is_dir() for path in paths)
    else:
        assert item['selectedStreams']['audio']['id'].startswith('sid:')


@pytest.mark.parametrize('options', [[], ['--quality', '64p', '--format', 'mp4']])
def test_video_shortcut_downloads_default_and_accepts_explicit_quality(local_media, tmp_path, monkeypatch, capsys, options):
    from streamdock.cli import main
    media_module(monkeypatch, LocalAdapter(local_media))
    assert main([local_media + '/video', *options, '-o', str(tmp_path / 'out'), '--json']) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload['command'] == 'media.download'
    item = payload['results'][0]
    assert item['selectedStreams']['video']['quality'] == '64p'
    assert item['validation']['hasVideo'] and item['validation']['hasAudio']
    assert item['validation']['valid'] is True
    assert any(Path(output['path']).suffix == '.mp4' and Path(output['path']).is_file()
               for output in item['outputs'])


@pytest.mark.parametrize('with_audio', [False, True])
def test_human_download_describes_embedded_audio_from_validated_output(local_media, tmp_path, monkeypatch, capsys, with_audio):
    from streamdock.cli import main

    if with_audio:
        source = tmp_path / 'source'
        muxed = source / 'muxed.mp4'
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-i', str(source / 'video.mp4'),
                        '-i', str(source / 'audio.m4a'), '-c', 'copy', str(muxed)], check=True)
        muxed.replace(source / 'video.mp4')

    class EmbeddedAdapter(LocalAdapter):
        def fetch_media(self, value):
            fetched = super().fetch_media(value)
            return replace(fetched, audio_streams=[], preferred_audio=None)

    media_module(monkeypatch, EmbeddedAdapter(local_media))
    assert main([local_media + '/video', '-o', str(tmp_path / 'out'), '--quiet']) == 0
    out, _err = capsys.readouterr()
    assert '实际选中 audio' not in out
    assert ('音频来自选中视频流' in out) is with_audio
    assert list((tmp_path / 'out').glob('*.mp4'))


def test_native_assets_report_failures_without_losing_media(local_media, tmp_path, monkeypatch):
    media = media_module(monkeypatch, LocalAdapter(local_media))
    monkeypatch.setattr('fetchers.pipeline.generate_asr_subtitle_file', lambda *a, **k: pytest.fail('native mode ran ASR'))
    payload, code = media.run(cli_args(tmp_path, [local_media + '/video'], save_assets=True))
    item = payload['results'][0]
    assert code == 0, payload
    assert item['status'] == 'success'
    assert item['subtitleStrategy'] == 'native'
    assert {warning['assetKind'] for warning in item['warnings']} == {'cover', 'subtitle'}
    assert all({'code', 'message', 'stage', 'assetKind'} <= warning.keys() for warning in item['warnings'])
    assert all(Path(output['path']).exists() for output in item['outputs'])
    assert 'signature=private' not in json.dumps(item)


def test_explicit_asr_runs_synchronously_and_saves_quality(local_media, tmp_path, monkeypatch):
    media = media_module(monkeypatch, LocalAdapter(local_media))
    monkeypatch.setattr('fetchers.pipeline.asr_available', lambda: True)
    def controlled_asr(video, output):
        assert Path(video).exists()
        output.write_text('1\n00:00:00,000 --> 00:00:00,200\n受控字幕\n', encoding='utf-8')
        return output
    monkeypatch.setattr('fetchers.pipeline.generate_asr_subtitle_file', controlled_asr)
    payload, code = media.run(cli_args(tmp_path, [local_media + '/video'], subtitle_strategy='native-asr'))
    item = payload['results'][0]
    assert code == 0, payload
    assert item['subtitlePending'] is False
    assert item['assets']['subtitleDetails'][0]['source'] == 'speech-asr'
    assert item['assets']['subtitleDetails'][0]['quality'] == 'medium'
    subtitle = Path(item['assets']['subtitles'][0])
    assert subtitle.exists() and '受控字幕' in subtitle.read_text(encoding='utf-8')


def test_stream_id_selection_survives_signed_url_refresh(local_media, tmp_path, monkeypatch):
    adapter = LocalAdapter(local_media)
    media = media_module(monkeypatch, adapter)
    requested = MediaStream(local_media + '/video.mp4?signature=old', 'video', 'mp4', 'h264', 96, 64, quality_label='64p')
    payload, code = media.run(cli_args(tmp_path, [local_media + '/video'], stream=stream_id(requested)))
    assert code == 0, payload
    assert payload['results'][0]['selectedStreams']['video']['id'] == stream_id(requested)
    payload, code = media.run(cli_args(tmp_path, [local_media + '/video'], stream='sid:expired'))
    assert code == 1
    assert payload['results'][0]['error']['code'] == 'stream_unavailable'


@pytest.mark.parametrize(('kind', 'options'), [('images', {'format': 'mp3'}), ('audio', {'format': 'mp4'}),
                                              ('images', {'stream': 'sid:any'}), ('audio', {'quality': '64p'}),
                                              ('video', {'format': 'zip'})])
def test_media_type_mismatch_is_per_item_failure(local_media, tmp_path, monkeypatch, kind, options):
    media = media_module(monkeypatch, LocalAdapter(local_media))
    payload, code = media.run(cli_args(tmp_path, [local_media + '/' + kind], **options))
    assert code == 1
    assert payload['results'][0]['error']['code'] == 'media_type_mismatch'
    assert payload['results'][0]['outputs'] == []


@pytest.mark.parametrize('options', [{'format': 'mp3', 'stream': 'sid:any'},
                                     {'stream': 'sid:a', 'quality': '64p'}, {'format': 'no-such-format'}])
def test_invalid_selection_is_rejected_before_fetch(local_media, tmp_path, monkeypatch, options):
    from streamdock.common import CommandError
    adapter = LocalAdapter(local_media)
    media = media_module(monkeypatch, adapter)
    with pytest.raises(CommandError) as caught:
        media.run(cli_args(tmp_path, [local_media + '/video'], **options))
    assert caught.value.exit_code == 2
    assert not adapter.calls


@pytest.mark.parametrize('fail_fast', [False, True])
def test_batch_failure_and_input_list_preserve_results(local_media, tmp_path, monkeypatch, fail_fast):
    media = media_module(monkeypatch, LocalAdapter(local_media))
    manifest = tmp_path / 'links.txt'
    manifest.write_text(local_media + '/audio\n\n', encoding='utf-8')
    payload, code = media.run(cli_args(tmp_path, [local_media + '/broken'], input_file=str(manifest), fail_fast=fail_fast))
    assert code == 1
    assert [result['status'] for result in payload['results']] == ['failed', 'not_started' if fail_fast else 'success']
    error = payload['results'][0]['error']
    assert 'hidden' not in error['message'] and 'signature=private' not in error['message']


def test_cookie_file_is_scoped_to_detected_platform(local_media, tmp_path, monkeypatch):
    from fetchers.auth_context import current_auth
    class AuthorizedAdapter(LocalAdapter):
        def fetch_media(self, normalized_link):
            profile = current_auth()
            assert profile and profile.platform == 'douyin'
            assert profile.cookie == 'sessionid=private-cookie'
            assert profile.cookie_scopes[0]['domain'] == '.douyin.com'
            return super().fetch_media(normalized_link)
    media = media_module(monkeypatch, AuthorizedAdapter(local_media))
    cookie_file = tmp_path / 'cookies.json'
    cookie_file.write_text(json.dumps({'cookies': [{'name': 'sessionid', 'value': 'private-cookie',
                          'domain': '.douyin.com', 'path': '/', 'secure': True}]}), encoding='utf-8')
    payload, code = media.run(cli_args(tmp_path, [local_media + '/video'], media_action='probe', cookies_file=str(cookie_file)))
    assert code == 0, payload
    assert payload['results'][0]['authorization']['configured']
    assert 'private-cookie' not in json.dumps(payload)
    assert current_auth() is None
    cookie_file.write_text(json.dumps({'cookies': [{'name': 'sessionid', 'value': 'private-cookie',
                          'domain': '.bilibili.com', 'path': '/', 'secure': True}]}), encoding='utf-8')
    payload, code = media.run(cli_args(tmp_path, [local_media + '/video'], media_action='probe', cookies_file=str(cookie_file)))
    assert code == 1
    assert payload['results'][0]['error']['stage'] == 'auth'


def test_probe_accepts_only_probe_namespace_fields(local_media, tmp_path, monkeypatch):
    media = media_module(monkeypatch, LocalAdapter(local_media))
    args = SimpleNamespace(media_action='probe', inputs=[local_media + '/video'], input_file=None,
                           cookies_file=None, timeout=None, fail_fast=False, json=True, quiet=True)
    payload, code = media.run(args)
    assert code == 0, payload
    assert payload['results'][0]['streams']['video']


@pytest.mark.parametrize(('exception', 'expected_code', 'expected_status'),
                         [(TimeoutError, 1, 'failed'), (KeyboardInterrupt, 130, 'cancelled')])
def test_stopping_assets_keeps_verified_media_and_cleans_staging(local_media, tmp_path, monkeypatch,
                                                                exception, expected_code, expected_status):
    media = media_module(monkeypatch, LocalAdapter(local_media))
    staging_paths = []
    def worker(function, args=(), *, timeout_seconds, on_progress=None):
        staging_paths.append(Path(args[3]))
        def stop_after_commit(event):
            if event['stage'] == '正在保存封面和字幕':
                raise exception('stopped after media validation')
        return function(*args, progress=stop_after_commit)
    monkeypatch.setattr(media, 'run_worker', worker)
    payload, code = media.run(cli_args(tmp_path, [local_media + '/video', local_media + '/audio'],
                                      save_assets=True, fail_fast=True))
    assert code == expected_code
    assert [item['status'] for item in payload['results']] == [expected_status, 'not_started']
    stopped = payload['results'][0]
    assert stopped['outputs'] and all(Path(item['path']).exists() for item in stopped['outputs'])
    assert stopped['validation']['valid'] is True
    assert any(warning['assetKind'] == 'subtitle' for warning in stopped['warnings'])
    assert all(not path.exists() for path in staging_paths)


def test_explicit_asr_unavailable_produces_attachment_warning(local_media, tmp_path, monkeypatch):
    media = media_module(monkeypatch, LocalAdapter(local_media))
    monkeypatch.setattr('fetchers.pipeline.asr_available', lambda: False)
    payload, code = media.run(cli_args(tmp_path, [local_media + '/video'], subtitle_strategy='native-asr'))
    assert code == 0, payload
    warnings = payload['results'][0]['warnings']
    assert any(warning['code'] == 'dependency_unavailable' and warning['stage'] == 'assets.asr' for warning in warnings)


def _controlled_spawn_worker(base_url, staging_dir, output_format, *, progress):
    """Test harness injects one local adapter inside the real spawn boundary."""
    from fetchers import pipeline
    from streamdock.media import _media_worker
    pipeline.detect_platform_adapter = lambda value: LocalAdapter(base_url)
    return _media_worker(base_url + '/video', 'download',
                         {'format': output_format, 'stream': None, 'quality': None, 'cookies': None,
                          'save_assets': False, 'subtitle_strategy': 'native'}, staging_dir, progress=progress)


def test_spawn_worker_downloads_real_media_and_transfers_progress(local_media, tmp_path):
    from streamdock.processes import run_worker
    staging = tmp_path / 'staging'
    staging.mkdir()
    events = []
    result = run_worker(_controlled_spawn_worker, (local_media, str(staging), 'mp4'),
                        timeout_seconds=20, on_progress=events.append)
    assert result['validation']['hasVideo'] and result['validation']['hasAudio']
    assert all(Path(output['path']).exists() for output in result['outputs'])
    assert any(event['percent'] == 100 for event in events)
    assert all(isinstance(event['stage'], str) for event in events)
    assert not list(staging.glob('tmp*'))


def test_images_are_checkpointed_before_completion_notification(local_media, tmp_path):
    from fetchers.pipeline import export_resolved_media
    adapter = LocalAdapter(local_media)
    completed = []
    def interrupt_at_completion(percent, stage):
        if percent == 100:
            raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        export_resolved_media(adapter.fetch_media(local_media + '/images'),
                              export_request=ExportRequest(str(tmp_path / 'images'), 'zip'),
                              adapter=adapter, normalized_link=local_media + '/images',
                              on_media_committed=completed.append, progress_callback=interrupt_at_completion)
    assert completed and completed[0]['validation']['valid']
    assert Path(completed[0]['output_file']).exists()
    assert len(completed[0]['assets']['images']) == 1


def _local_spawn_media_worker(input_value, action, options, staging_dir, scratch_dir=None, *, progress):
    from fetchers import pipeline
    from streamdock.media import _media_worker
    pipeline.detect_platform_adapter = lambda value: LocalAdapter(input_value.rsplit('/', 1)[0])
    return _media_worker(input_value, action, options, staging_dir, scratch_dir, progress=progress)


def test_real_spawn_cancellation_keeps_committed_media(local_media, tmp_path, monkeypatch):
    from streamdock import media
    from streamdock.processes import run_worker
    monkeypatch.setattr(media, '_media_worker', _local_spawn_media_worker)
    def interrupt_after_commit(function, args=(), *, timeout_seconds, on_progress=None):
        def progress(data):
            if data['percent'] == 96:
                raise KeyboardInterrupt
            if on_progress:
                on_progress(data)
        return run_worker(function, args, timeout_seconds=timeout_seconds, on_progress=progress)
    monkeypatch.setattr(media, 'run_worker', interrupt_after_commit)
    payload, code = media.run(cli_args(tmp_path, [local_media + '/video', local_media + '/audio'], save_assets=True))
    assert code == 130
    assert [result['status'] for result in payload['results']] == ['cancelled', 'not_started']
    item = payload['results'][0]
    assert item['validation']['valid']
    assert Path(item['outputs'][0]['path']).exists()
    assert not list((tmp_path / 'out').glob('.streamdock-media-*'))


def test_real_spawn_selection_failure_preserves_error_code(local_media, tmp_path):
    from streamdock.common import CommandError
    from streamdock.processes import run_worker
    with pytest.raises(CommandError) as error:
        run_worker(_controlled_spawn_worker, (local_media, str(tmp_path), 'zip'), timeout_seconds=20)
    assert error.value.code == 'media_type_mismatch'


def test_scope_warning_is_public_and_raw_metadata_is_not(local_media, tmp_path, monkeypatch):
    class ScopedAdapter(LocalAdapter):
        def fetch_media(self, normalized_link):
            result = super().fetch_media(normalized_link)
            result.metadata['scope_warning'] = '当前仅取得平台试看片段'
            return result
    media = media_module(monkeypatch, ScopedAdapter(local_media))
    payload, code = media.run(cli_args(tmp_path, [local_media + '/video'], media_action='probe'))
    assert code == 0
    assert payload['results'][0]['scopeWarning'] == '当前仅取得平台试看片段'
    assert 'raw_cookie' not in json.dumps(payload)


def test_published_nested_assets_follow_windows_directory_paths():
    from streamdock.media import _remap_paths
    data = {'assets': {'images': [r'C:\work\staging\images\01.png']}}
    result = _remap_paths(data, {r'C:\work\staging\images': r'C:\saved\images'})
    assert result['assets']['images'] == [r'C:\saved\images\01.png']


def test_quality_accepts_platform_label_and_rejects_raw_stream_url(local_media, tmp_path, monkeypatch):
    media = media_module(monkeypatch, LocalAdapter(local_media))
    payload, code = media.run(cli_args(tmp_path, [local_media + '/video'], quality='64p'))
    assert code == 0, payload
    assert payload['results'][0]['selectedStreams']['video']['quality'] == '64p'
    payload, code = media.run(cli_args(tmp_path, [local_media + '/video'], quality=local_media + '/video.mp4?signature=private'))
    assert code == 1
    assert payload['results'][0]['error']['code'] == 'stream_unavailable'


def test_subtitle_engine_scratch_files_are_owned_by_parent_staging(local_media, tmp_path, monkeypatch):
    import tempfile
    media = media_module(monkeypatch, LocalAdapter(local_media))
    scratch_paths = []
    monkeypatch.setattr('fetchers.pipeline.asr_available', lambda: True)
    def interrupted_engine(video, output):
        scratch_paths.append(Path(tempfile.mkdtemp(prefix='streamdock-asr-test-')))
        raise RuntimeError('speech engine failed')
    monkeypatch.setattr('fetchers.pipeline.generate_asr_subtitle_file', interrupted_engine)
    try:
        payload, code = media.run(cli_args(tmp_path, [local_media + '/video'], subtitle_strategy='native-asr'))
        assert code == 0, payload
        assert scratch_paths and not scratch_paths[0].exists()
        assert any(warning['stage'] == 'assets.asr' for warning in payload['results'][0]['warnings'])
    finally:
        for path in scratch_paths:
            shutil.rmtree(path, ignore_errors=True)


def test_cancel_keeps_each_completed_subtitle(local_media, tmp_path, monkeypatch):
    from dataclasses import replace
    class SubtitleAdapter(LocalAdapter):
        def fetch_media(self, normalized_link):
            fetched = super().fetch_media(normalized_link)
            return replace(fetched, subtitle_tracks=[SubtitleTrack('first', language='zh'), SubtitleTrack('second', language='en')])
    media = media_module(monkeypatch, SubtitleAdapter(local_media))
    def download_track(track, *, output_dir, **kwargs):
        if track.language == 'en':
            raise KeyboardInterrupt
        path = output_dir / 'first.srt'
        path.write_text('1\n00:00:00,000 --> 00:00:00,200\n保留字幕\n', encoding='utf-8')
        return path, 'srt'
    monkeypatch.setattr('fetchers.pipeline.download_subtitle_asset', download_track)
    payload, code = media.run(cli_args(tmp_path, [local_media + '/video'], save_assets=True))
    assert code == 130
    item = payload['results'][0]
    assert item['assets']['subtitleDetails'][0]['language'] == 'zh'
    assert Path(item['assets']['subtitles'][0]).read_text(encoding='utf-8').endswith('保留字幕\n')
    assert any(output.get('assetKind') == 'subtitle' for output in item['outputs'])


@pytest.mark.parametrize('directory', [False, True])
def test_publish_retries_atomically_when_competing_output_appears(tmp_path, monkeypatch, directory):
    from streamdock import media
    staging = tmp_path / 'staging'
    staging.mkdir()
    source = staging / ('images' if directory else 'movie.mp4')
    if directory:
        source.mkdir()
        (source / '01.png').write_bytes(b'new-image')
    else:
        source.write_bytes(b'new-media')
    output_dir = tmp_path / 'output'
    output_dir.mkdir()
    destination = output_dir / source.name
    original_replace = Path.replace
    original_publish = getattr(media, 'publish_no_replace', original_replace)
    raced = False
    def compete(path, target, operation):
        nonlocal raced
        if Path(target) == destination and not raced:
            raced = True
            if directory:
                destination.mkdir()
                (destination / 'user.txt').write_bytes(b'existing-user-file')
            else:
                destination.write_bytes(b'existing-user-file')
        return operation(path, target)
    monkeypatch.setattr(Path, 'replace', lambda path, target: compete(path, target, original_replace))
    monkeypatch.setattr(media, 'publish_no_replace',
                        lambda path, target: compete(path, target, original_publish), raising=False)
    result = media._publish({'outputs': [{'path': str(source), 'kind': 'directory' if directory else 'file'}]},
                            str(staging), str(output_dir))
    published = Path(result['outputs'][0]['path'])
    assert published != destination
    assert raced
    assert (destination / 'user.txt' if directory else destination).read_bytes() == b'existing-user-file'
    assert (published / '01.png' if directory else published).read_bytes() == (b'new-image' if directory else b'new-media')


@pytest.mark.parametrize('interrupt_at', ['after-move', 'after-link'])
def test_cancellation_during_group_publication_keeps_all_verified_outputs(tmp_path, monkeypatch, interrupt_at):
    import signal
    from streamdock import media
    output_dir = tmp_path / 'out'
    staging_paths = []
    def worker(function, args=(), **kwargs):
        staging = Path(args[3])
        staging_paths.append(staging)
        movie = staging / 'movie.mp4'
        movie.write_bytes(b'validated-media')
        images = staging / 'images'
        images.mkdir()
        (images / '01.png').write_bytes(b'validated-image')
        data = {'outputs': [{'path': str(movie), 'kind': 'file'},
                            {'path': str(images), 'kind': 'directory'}],
                'assets': {'images': [str(images / '01.png')]},
                'validation': {'valid': True}, 'warnings': []}
        (staging / media._CHECKPOINT).write_text(json.dumps(data), encoding='utf-8')
        return data
    monkeypatch.setattr(media, 'run_worker', worker)
    original_replace = Path.replace
    original_publish = getattr(media, 'publish_no_replace', original_replace)
    interrupted = False
    def interrupt_after_move(source, destination, operation):
        nonlocal interrupted
        result = operation(source, destination)
        if interrupt_at == 'after-move' and Path(destination).parent == output_dir and not interrupted:
            interrupted = True
            raise KeyboardInterrupt
        return result
    monkeypatch.setattr(Path, 'replace', lambda source, destination:
                        interrupt_after_move(source, destination, original_replace))
    monkeypatch.setattr(media, 'publish_no_replace', lambda source, destination:
                        interrupt_after_move(source, destination, original_publish), raising=False)
    original_unlink = Path.unlink
    def interrupt_before_unlink(path, *args, **kwargs):
        nonlocal interrupted
        if interrupt_at == 'after-link' and path.name == 'movie.mp4' and not interrupted:
            interrupted = True
            signal.raise_signal(signal.SIGINT)
        return original_unlink(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'unlink', interrupt_before_unlink)
    payload, code = media.run(cli_args(tmp_path, ['video', 'next']))
    assert code == 130, payload
    assert [item['status'] for item in payload['results']] == ['cancelled', 'not_started']
    item = payload['results'][0]
    assert len(item['outputs']) == 2
    assert Path(item['outputs'][0]['path']).read_bytes() == b'validated-media'
    assert Path(item['assets']['images'][0]).read_bytes() == b'validated-image'
    assert set(output_dir.iterdir()) == {Path(output['path']) for output in item['outputs']}
    assert all(not path.exists() for path in staging_paths)


@pytest.mark.parametrize('completed', ['cover', 'cover-warning', 'subtitle-warning'])
def test_cancel_checkpoints_each_finished_attachment_or_warning(local_media, tmp_path, monkeypatch, completed):
    from dataclasses import replace
    class SubtitleAdapter(LocalAdapter):
        def fetch_media(self, normalized_link):
            return replace(super().fetch_media(normalized_link),
                           subtitle_tracks=[SubtitleTrack('first', language='zh'), SubtitleTrack('next', language='en')])
    media = media_module(monkeypatch, SubtitleAdapter(local_media))
    def cover(url, *, output_dir, **kwargs):
        if completed != 'cover':
            raise RuntimeError('cover unavailable')
        path = output_dir / 'cover.png'
        path.write_bytes(b'finished-cover')
        return path
    def subtitle(track, **kwargs):
        if completed == 'subtitle-warning' and track.language == 'zh':
            raise RuntimeError('first subtitle unavailable')
        raise KeyboardInterrupt
    monkeypatch.setattr('fetchers.pipeline.download_sidecar_asset', cover)
    monkeypatch.setattr('fetchers.pipeline.download_subtitle_asset', subtitle)
    payload, code = media.run(cli_args(tmp_path, [local_media + '/video'], save_assets=True))
    assert code == 130, payload
    item = payload['results'][0]
    if completed == 'cover':
        assert Path(item['assets']['cover']).read_bytes() == b'finished-cover'
        assert any(output.get('assetKind') == 'cover' for output in item['outputs'])
    else:
        stage = 'assets.cover' if completed == 'cover-warning' else 'assets.native_subtitle'
        assert any(warning['stage'] == stage for warning in item['warnings'])
