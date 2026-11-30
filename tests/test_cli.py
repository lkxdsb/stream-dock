from __future__ import annotations

import os
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def test_module_help_is_available_without_initializing_app(tmp_path):
    env = {**os.environ, 'STREAMDOCK_TASK_STORAGE_PATH': str(tmp_path / 'tasks.sqlite3')}
    result = subprocess.run([sys.executable, '-m', 'streamdock', '--help'], cwd=ROOT,
                            env=env, text=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert 'convert' in result.stdout
    assert not (tmp_path / 'tasks.sqlite3').exists()


def test_invalid_command_parameters_are_json_when_requested():
    result = subprocess.run([sys.executable, '-m', 'streamdock', 'convert', '--unknown', '--json'],
                            cwd=ROOT, text=True, capture_output=True, timeout=10)
    assert result.returncode == 2
    payload = json.loads(result.stdout)
    assert payload['schemaVersion'] == 1
    assert payload['error']['code'] == 'invalid_arguments'


def test_common_results_count_logical_inputs():
    from streamdock.common import make_envelope, make_result
    result = make_envelope('convert', [make_result('a.csv', 'success'),
                                      make_result('b.csv', 'skipped'),
                                      make_result('c.csv', 'not_started')])
    assert result['summary'] == {'total': 3, 'succeeded': 1, 'skipped': 1, 'failed': 0,
                                 'cancelled': 0, 'notStarted': 1}
    assert result['success'] is False


def test_input_list_paths_are_relative_to_the_manifest(tmp_path):
    from streamdock.common import collect_inputs
    manifest = tmp_path / 'files.txt'
    manifest.write_text('中文 文件.csv\n\nsecond.csv\n', encoding='utf-8')
    paths = collect_inputs([], str(manifest), paths=True)
    assert paths == [str(tmp_path / '中文 文件.csv'), str(tmp_path / 'second.csv')]


def test_non_finite_timeout_is_a_usage_error():
    result = subprocess.run([sys.executable, '-m', 'streamdock', 'media', 'probe',
                             'https://example.org/video', '--timeout', 'nan', '--json'],
                            cwd=ROOT, text=True, capture_output=True, timeout=10)
    assert result.returncode == 2
    assert json.loads(result.stdout)['error']['code'] == 'invalid_arguments'


def test_human_probe_prints_stream_selection_information(capsys):
    from streamdock.cli import _render
    from streamdock.common import make_envelope, make_result
    payload = make_envelope('media.probe', [make_result('link', 'success',
        title='测试作品', platform='bilibili', mediaKind='video',
        streams={'video': [{'id': 'sid:hevc1080', 'quality': '1080P', 'codec': 'hevc',
                            'width': 1920, 'height': 1080, 'sizeBytes': None}], 'audio': []})])
    _render(payload, False)
    text = capsys.readouterr().out
    assert 'sid:hevc1080' in text
    assert '1080P' in text
    assert 'hevc' in text
    assert '测试作品' in text


def test_command_error_keeps_structured_fields_across_process_serialization():
    import pickle
    from streamdock.common import CommandError
    original = CommandError('stream_unavailable', '所选流已失效', exit_code=1,
                            stage='selection', results=[{'status': 'failed'}])
    restored = pickle.loads(pickle.dumps(original))
    assert str(restored) == '所选流已失效'
    assert restored.code == 'stream_unavailable'
    assert restored.exit_code == 1
    assert restored.stage == 'selection'
    assert restored.results == [{'status': 'failed'}]


def test_libreoffice_alias_is_available_to_cli(monkeypatch):
    from streamdock import capabilities
    monkeypatch.setattr(capabilities.shutil, 'which',
                        lambda name, **kwargs: '/tools/libreoffice' if name == 'libreoffice' else None)
    assert capabilities.dependency_status('libreoffice')['status'] == 'ok'


def test_browser_check_explains_its_failure(monkeypatch, capsys):
    from streamdock.cli import main
    from fetchers import browser_runtime
    monkeypatch.setattr(browser_runtime, 'browser_capability',
                        lambda **kwargs: {'status': 'missing', 'detail': 'Chromium executable is missing'})
    assert main(['doctor', '--check-browser']) == 1
    assert 'Chromium executable is missing' in capsys.readouterr().out


def test_version_option_can_follow_subcommands():
    for arguments in (['formats', '--version'], ['media', 'probe', 'link', '--version']):
        result = subprocess.run([sys.executable, '-m', 'streamdock', *arguments], cwd=ROOT,
                                text=True, capture_output=True, timeout=10)
        assert result.returncode == 0, result.stderr
        assert 'StreamDock' in result.stdout


def test_doctor_recognizes_the_existing_whisper_cli_engine(monkeypatch):
    from streamdock.capabilities import dependency_status
    from fetchers import subtitle_asr
    monkeypatch.setattr(subtitle_asr, 'asr_engine_status',
                        lambda: subtitle_asr.AsrEngineStatus(True, 'whisper-cli', '/tools/whisper'))
    monkeypatch.setattr(subtitle_asr, 'asr_available', lambda: True)
    assert dependency_status('asr')['status'] == 'ok'


def test_conversion_numeric_options_enforce_documented_ranges(tmp_path):
    from PIL import Image
    source = tmp_path / 'source.png'
    Image.new('RGB', (2, 2), 'red').save(source)
    for option, value in (('--image-quality', '0'), ('--video-crf', '52'), ('--audio-bitrate', '-1')):
        result = subprocess.run(
            [sys.executable, '-m', 'streamdock', str(source), '--to', 'webp', option,
             value, '--dry-run', '--json'], cwd=ROOT, text=True, capture_output=True, timeout=10,
        )
        assert result.returncode == 2, result.stdout + result.stderr
        assert json.loads(result.stdout)['error']['code'] == 'invalid_arguments'
