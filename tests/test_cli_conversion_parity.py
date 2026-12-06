from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

from streamdock import capabilities, conversion
from streamdock.common import CommandError


ROOT = Path(__file__).resolve().parents[1]


def arguments(*inputs, **overrides):
    values = dict(inputs=[str(path) for path in inputs], input_file=None, to=None,
                  source_format=None, output=None, recursive=False, naming='append',
                  timeout=30, image_quality=None, audio_bitrate=None,
                  audio_sample_rate=None, video_max_width=None, video_fps=None,
                  video_crf=None, video_bitrate=None, hardware_acceleration=None,
                  password_file=None, dry_run=False, fail_fast=False,
                  json=True, quiet=True)
    values.update(overrides)
    return SimpleNamespace(**values)


def without_dependency(monkeypatch, name):
    original = capabilities.dependency_status

    def status(dependency):
        if dependency == name:
            return {'name': dependency, 'status': 'missing', 'detail': 'not installed'}
        return original(dependency)

    monkeypatch.setattr(capabilities, 'dependency_status', status)


def test_docx_rtf_requires_libreoffice_before_execution(tmp_path, monkeypatch):
    from docx import Document

    source = tmp_path / 'document.docx'
    document = Document()
    document.add_paragraph('A real document')
    document.save(source)
    without_dependency(monkeypatch, 'libreoffice')

    payload, code = conversion.run(arguments(source, to='rtf', output=str(tmp_path / 'out')))

    assert code == 1
    assert payload['results'][0]['error']['code'] == 'missing_dependency'
    assert 'libreoffice' in payload['results'][0]['error']['message']
    assert not (tmp_path / 'out').exists()


@pytest.mark.parametrize(('target', 'engine'), [('txt', 'python-docx'), ('rtf', 'libreoffice')])
def test_docx_results_name_the_engine_that_handles_the_route(tmp_path, target, engine):
    from docx import Document

    if target == 'rtf' and capabilities.dependency_status('libreoffice')['status'] != 'ok':
        pytest.skip('LibreOffice is needed for the real DOCX to RTF conversion')
    source = tmp_path / 'document.docx'
    document = Document()
    document.add_paragraph('A real document')
    document.save(source)

    payload, code = conversion.run(arguments(source, to=target, output=str(tmp_path / 'out')))

    assert code == 0, payload
    assert payload['results'][0]['engine'] == engine


def test_docx_python_routes_do_not_claim_libreoffice_requirement(tmp_path, monkeypatch):
    from docx import Document

    source = tmp_path / 'document.docx'
    document = Document()
    document.add_paragraph('A real document')
    document.save(source)
    without_dependency(monkeypatch, 'libreoffice')

    with pytest.raises(CommandError) as captured:
        conversion.run(arguments(source, output=str(tmp_path / 'out')))

    candidates = {row['target']: row for row in captured.value.candidates}
    for target in ('txt', 'html', 'md'):
        assert candidates[target]['available'] is True
        assert 'LibreOffice' not in candidates[target]['notes']
    assert candidates['rtf']['available'] is False
    assert candidates['rtf']['missingDependencies'] == ['libreoffice']


def test_epub_pdf_requires_reportlab_before_execution(tmp_path, monkeypatch):
    from ebooklib import epub

    source = tmp_path / 'book.epub'
    book = epub.EpubBook()
    book.set_identifier('conversion-parity')
    book.set_title('Local book')
    book.set_language('en')
    chapter = epub.EpubHtml(title='Chapter', file_name='chapter.xhtml', lang='en')
    chapter.content = '<h1>Chapter</h1><p>Local conversion content.</p>'
    book.add_item(chapter)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.toc = (chapter,)
    book.spine = ['nav', chapter]
    epub.write_epub(source, book)
    without_dependency(monkeypatch, 'reportlab')

    payload, code = conversion.run(arguments(source, to='pdf', output=str(tmp_path / 'out')))

    assert code == 1
    assert payload['results'][0]['error']['code'] == 'missing_dependency'
    assert 'reportlab' in payload['results'][0]['error']['message']
    assert not (tmp_path / 'out').exists()


def no_rarfile_environment(tmp_path):
    """Remove the optional Python helper in both CLI and spawn workers."""
    guard = tmp_path / 'no-rarfile'
    guard.mkdir()
    (guard / 'sitecustomize.py').write_text(
        'import importlib.abc\nimport sys\n'
        'class NoRarfile(importlib.abc.MetaPathFinder):\n'
        '    def find_spec(self, fullname, path=None, target=None):\n'
        '        if fullname == "rarfile":\n'
        '            raise ModuleNotFoundError("rarfile intentionally unavailable")\n'
        'sys.meta_path.insert(0, NoRarfile())\n', encoding='utf-8')
    return {**os.environ, 'PYTHONPATH': os.pathsep.join((str(guard), str(ROOT)))}


def run_without_rarfile(tmp_path, *inputs, extra=()):
    result = subprocess.run(
        [sys.executable, '-m', 'streamdock', 'convert', *map(str, inputs),
         '--to', 'folder', '-o', str(tmp_path / 'out'), '--json', *extra],
        cwd=ROOT, env=no_rarfile_environment(tmp_path),
        text=True, capture_output=True, timeout=40)
    return result, json.loads(result.stdout)


def test_real_rar_uses_libarchive_without_optional_rarfile(tmp_path):
    from runtime_checks import augmented_path

    if not shutil.which('bsdtar', path=augmented_path()):
        pytest.skip('libarchive is needed for the real RAR fallback')
    result, payload = run_without_rarfile(tmp_path, ROOT / 'tests/fixtures/real/archive.rar')

    assert result.returncode == 0, payload
    row = payload['results'][0]
    output = Path(row['outputs'][0]['path'])
    assert (output / 'sub/dir1/file1.txt').read_text() == 'file1\n'
    assert any('libarchive' in line for line in row['logs'])


def test_rar_candidates_distinguish_optional_helper_from_required_engine(tmp_path, monkeypatch):
    without_dependency(monkeypatch, 'rarfile')
    with pytest.raises(CommandError) as captured:
        conversion.run(arguments(ROOT / 'tests/fixtures/real/archive.rar',
                                 output=str(tmp_path / 'out')))

    candidate = next(row for row in captured.value.candidates if row['target'] == 'folder')
    assert candidate['available'] is True
    assert candidate['missingDependencies'] == []
    assert candidate['missingOptionalDependencies'] == ['rarfile']
    assert '分卷' in candidate['notes']


def test_split_rar_without_helper_reports_specific_limitation(tmp_path):
    fixtures = ROOT / 'tests/fixtures/real'
    result, payload = run_without_rarfile(
        tmp_path, *(fixtures / f'rar5-vols.part{number}.rar' for number in (2, 1, 3)))

    assert result.returncode == 1
    assert payload['summary']['total'] == 1
    assert payload['results'][0]['error']['code'] == 'missing_dependency'
    assert '分卷' in payload['results'][0]['error']['message']
    assert not (tmp_path / 'out').exists()


def test_password_rar_without_helper_is_not_an_executable_plan(tmp_path):
    password = tmp_path / 'password.txt'
    password.write_text('test-password', encoding='utf-8')
    result, payload = run_without_rarfile(
        tmp_path, ROOT / 'tests/fixtures/real/archive.rar',
        extra=('--password-file', str(password), '--dry-run'))

    assert result.returncode == 1
    row = payload['results'][0]
    assert row['error']['code'] == 'incompatible_options'
    assert 'rarfile' in row['error']['message']
    assert 'test-password' not in result.stdout + result.stderr
    assert not (tmp_path / 'out').exists()


def no_native_rar_environment(tmp_path, *, hide_rarfile=False):
    """Keep actual Python RAR reads while making native helpers unavailable."""
    if hide_rarfile:
        environment = no_rarfile_environment(tmp_path)
        guard = tmp_path / 'no-rarfile'
    else:
        guard = tmp_path / 'no-rar-native-tools'
        guard.mkdir()
        environment = {**os.environ, 'PYTHONPATH': os.pathsep.join((str(guard), str(ROOT)))}
    sitecustomize = guard / 'sitecustomize.py'
    with sitecustomize.open('a', encoding='utf-8') as handle:
        handle.write(
            'import os\nimport shutil\nimport subprocess\n'
            '_blocked_rar_tools = {"bsdtar", "unrar", "unar", "7z", "7zz"}\n'
            '_original_which = shutil.which\n'
            'def no_rar_which(command, *args, **kwargs):\n'
            '    if os.path.basename(os.fsdecode(command)) in _blocked_rar_tools:\n'
            '        return None\n'
            '    return _original_which(command, *args, **kwargs)\n'
            'shutil.which = no_rar_which\n'
            '_original_popen = subprocess.Popen\n'
            'def no_rar_popen(command, *args, **kwargs):\n'
            '    executable = command[0] if isinstance(command, (list, tuple)) else command.split()[0]\n'
            '    if os.path.basename(os.fsdecode(executable)) in _blocked_rar_tools:\n'
            '        raise FileNotFoundError("native RAR helper intentionally unavailable")\n'
            '    return _original_popen(command, *args, **kwargs)\n'
            'subprocess.Popen = no_rar_popen\n')
    return environment


def test_formats_accept_rarfile_without_libarchive(tmp_path):
    result = subprocess.run(
        [sys.executable, '-m', 'streamdock', 'formats', '--from', 'rar', '--to', 'folder', '--json'],
        cwd=ROOT, env=no_native_rar_environment(tmp_path), text=True, capture_output=True, timeout=40)
    payload = json.loads(result.stdout)

    assert result.returncode == 0, payload
    assert payload['results'][0]['available'] is True
    assert payload['results'][0]['missingDependencies'] == []
    assert '压缩' in payload['results'][0]['notes']


def test_doctor_accepts_rarfile_without_libarchive(tmp_path):
    result = subprocess.run(
        [sys.executable, '-m', 'streamdock', 'doctor', '--for', 'convert',
         '--from', 'rar', '--to', 'folder', '--json'], cwd=ROOT,
        env=no_native_rar_environment(tmp_path), text=True, capture_output=True, timeout=40)
    payload = json.loads(result.stdout)

    assert result.returncode == 0, payload
    rows = {row['input']: row for row in payload['results']}
    assert rows['rar-extractor']['required'] is True
    assert rows['rar-extractor']['dependencyStatus'] == 'ok'
    assert 'rarfile' in rows['rar-extractor']['detail']
    assert '压缩' in rows['rar-extractor']['detail']
    assert rows['libarchive']['required'] is False
    assert rows['libarchive']['dependencyStatus'] == 'missing'


def test_rar_candidates_accept_rarfile_without_libarchive(tmp_path):
    result = subprocess.run(
        [sys.executable, '-m', 'streamdock', 'convert', str(ROOT / 'tests/fixtures/real/archive.rar'),
         '-o', str(tmp_path / 'out'), '--json'], cwd=ROOT,
        env=no_native_rar_environment(tmp_path), text=True, capture_output=True, timeout=40)
    payload = json.loads(result.stdout)

    assert result.returncode == 2, payload
    assert payload['error']['code'] == 'target_required'
    candidate = next(row for row in payload['candidates'] if row['target'] == 'folder')
    assert candidate['available'] is True
    assert not (tmp_path / 'out').exists()


def test_real_stored_rar_converts_with_rarfile_and_no_native_extractor(tmp_path):
    result = subprocess.run(
        [sys.executable, '-m', 'streamdock', 'convert', str(ROOT / 'tests/fixtures/real/archive.rar'),
         '--to', 'folder', '-o', str(tmp_path / 'out'), '--json'], cwd=ROOT,
        env=no_native_rar_environment(tmp_path), text=True, capture_output=True, timeout=40)
    payload = json.loads(result.stdout)

    assert result.returncode == 0, payload
    row = payload['results'][0]
    output = Path(row['outputs'][0]['path'])
    assert (output / 'sub/dir1/file1.txt').read_text() == 'file1\n'
    assert (output / 'sub/with space/long fn.txt').read_text() == 'long fn\n'
    assert any('RAR 已安全解压' in line for line in row['logs'])
    assert not any('通过 libarchive' in line for line in row['logs'])


def test_doctor_requires_a_rar_extractor_when_both_alternatives_are_missing(tmp_path):
    result = subprocess.run(
        [sys.executable, '-m', 'streamdock', 'doctor', '--for', 'convert',
         '--from', 'rar', '--to', 'folder', '--json'], cwd=ROOT,
        env=no_native_rar_environment(tmp_path, hide_rarfile=True),
        text=True, capture_output=True, timeout=40)
    payload = json.loads(result.stdout)

    assert result.returncode == 1, payload
    rows = {row['input']: row for row in payload['results']}
    assert rows['rar-extractor']['required'] is True
    assert rows['rar-extractor']['dependencyStatus'] == 'missing'
    assert 'rarfile' in rows['rar-extractor']['detail']
    assert 'libarchive' in rows['rar-extractor']['detail']


@pytest.fixture
def video(tmp_path):
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('FFmpeg and FFprobe are needed for real video conversion')
    source = tmp_path / 'recording.mov'
    subprocess.run(
        ['ffmpeg', '-y', '-f', 'lavfi', '-i', 'testsrc2=size=96x64:rate=12:duration=0.4',
         '-f', 'lavfi', '-i', 'sine=frequency=800:sample_rate=48000:duration=0.4',
         '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-shortest', str(source)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    return source


@pytest.mark.parametrize('target', ['mp4', 'webm'])
def test_video_sample_rate_reaches_real_audio_stream(video, tmp_path, target):
    sample_rate = 24000 if target == 'webm' else 32000
    payload, code = conversion.run(arguments(
        video, to=target, output=str(tmp_path / 'out'), audio_sample_rate=sample_rate))

    assert code == 0, payload
    output = payload['results'][0]['outputs'][0]['path']
    probe = subprocess.run(
        ['ffprobe', '-v', 'error', '-select_streams', 'a:0', '-show_entries',
         'stream=sample_rate', '-of', 'json', output], check=True, capture_output=True, text=True)
    # Opus's mandatory 48 kHz output clock does not preserve other sample rates.
    assert json.loads(probe.stdout)['streams'][0]['sample_rate'] == ('48000' if target == 'webm' else '32000')
    assert any(f'{sample_rate} Hz' in line for line in payload['results'][0]['logs'])


@pytest.mark.parametrize('target', ['mp4', 'webm'])
def test_video_bitrate_is_applied_by_real_converter(video, tmp_path, target):
    payload, code = conversion.run(arguments(
        video, to=target, output=str(tmp_path / 'out'), video_bitrate=640,
        hardware_acceleration='software'))

    assert code == 0, payload
    assert any('640 kbps' in line for line in payload['results'][0]['logs'])


@pytest.mark.skipif(sys.platform == 'darwin', reason='VideoToolbox availability requires Mac hardware validation')
def test_requested_videotoolbox_is_not_silently_replaced_with_software(video, tmp_path):
    payload, code = conversion.run(arguments(
        video, to='mp4', output=str(tmp_path / 'out'), hardware_acceleration='videotoolbox'))

    assert code == 1, payload
    assert payload['results'][0]['status'] == 'failed'
    assert not (tmp_path / 'out').exists()


@pytest.mark.parametrize(('platform', 'reason'), [('linux', 'macOS'), ('darwin', 'h264_videotoolbox')])
def test_videotoolbox_dry_run_rejects_known_platform_or_encoder_absence(video, tmp_path, monkeypatch,
                                                                    platform, reason):
    if platform == 'darwin':
        encoders = subprocess.run(['ffmpeg', '-hide_banner', '-encoders'], check=True,
                                  text=True, capture_output=True)
        if 'h264_videotoolbox' in encoders.stdout:
            pytest.skip('This test needs a real FFmpeg build without the VideoToolbox encoder')
    # Override only the capability module's platform view, not the interpreter
    # or actual FFmpeg encoder listing. This does not simulate usable Mac GPUs.
    monkeypatch.setattr(capabilities, 'sys', SimpleNamespace(platform=platform), raising=False)
    payload, code = conversion.run(arguments(
        video, to='mp4', output=str(tmp_path / 'out'), dry_run=True,
        hardware_acceleration='videotoolbox'))

    assert code == 1, payload
    error = payload['results'][0]['error']
    assert error['code'] in {'incompatible_options', 'missing_dependency'}
    assert 'VideoToolbox' in error['message']
    assert reason in error['message']
    assert not (tmp_path / 'out').exists()


@pytest.fixture
def silent_video(video, tmp_path):
    source = tmp_path / 'silent.mov'
    subprocess.run(['ffmpeg', '-y', '-i', str(video), '-an', '-c:v', 'copy', str(source)],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    return source


@pytest.mark.parametrize('options', [{'audio_sample_rate': 48000}, {'audio_bitrate': 128}])
@pytest.mark.parametrize('dry_run', [False, True])
def test_silent_video_rejects_explicit_audio_options(silent_video, tmp_path, options, dry_run):
    payload, code = conversion.run(arguments(
        silent_video, to='mp4', output=str(tmp_path / 'out'), dry_run=dry_run, **options))

    assert code == 1, payload
    error = payload['results'][0]['error']
    assert error['code'] == 'incompatible_options'
    assert '音轨' in error['message']
    assert not (tmp_path / 'out').exists()


def test_silent_video_still_converts_without_explicit_audio_options(silent_video, tmp_path):
    payload, code = conversion.run(arguments(
        silent_video, to='mp4', output=str(tmp_path / 'out')))

    assert code == 0, payload
    assert payload['results'][0]['validation']['hasAudio'] is False
    assert Path(payload['results'][0]['outputs'][0]['path']).is_file()


def test_audio_presence_check_allows_extraction_from_unequal_stream_durations(tmp_path):
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('FFmpeg and FFprobe are needed for real media conversion')
    source = tmp_path / 'unequal-durations.mp4'
    subprocess.run(
        ['ffmpeg', '-y', '-f', 'lavfi', '-i', 'testsrc2=size=96x64:rate=12:duration=4',
         '-f', 'lavfi', '-i', 'sine=frequency=800:sample_rate=48000:duration=0.5',
         '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(source)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    payload, code = conversion.run(arguments(
        source, to='mp3', output=str(tmp_path / 'out'), audio_sample_rate=32000))

    assert code == 0, payload
    output = payload['results'][0]['outputs'][0]['path']
    probe = subprocess.run(
        ['ffprobe', '-v', 'error', '-select_streams', 'a:0', '-show_entries',
         'stream=sample_rate', '-of', 'json', output], check=True, capture_output=True, text=True)
    assert json.loads(probe.stdout)['streams'][0]['sample_rate'] == '32000'


def test_silent_video_accepts_automatic_sample_rate_zero(silent_video, tmp_path):
    payload, code = conversion.run(arguments(
        silent_video, to='mp4', output=str(tmp_path / 'out'), audio_sample_rate=0))

    assert code == 0, payload
    assert payload['results'][0]['validation']['hasAudio'] is False
    assert Path(payload['results'][0]['outputs'][0]['path']).is_file()


@pytest.mark.parametrize('options', [
    {'video_bitrate': 640, 'video_crf': 18},
    {'hardware_acceleration': 'software', 'video_bitrate': 640, 'video_crf': 18},
    {'hardware_acceleration': 'videotoolbox', 'video_crf': 18},
])
def test_mp4_rejects_options_that_would_ignore_explicit_crf(video, tmp_path, options):
    payload, code = conversion.run(arguments(
        video, to='mp4', output=str(tmp_path / 'out'), **options))

    assert code == 1, payload
    assert payload['results'][0]['error']['code'] == 'incompatible_options'
    assert '--video-crf' in payload['results'][0]['error']['message']
    assert not (tmp_path / 'out').exists()


@pytest.mark.parametrize(('target', 'bitrate'), [('mp4', 0), ('webm', 640)])
def test_consumed_bitrate_and_crf_combinations_still_convert(video, tmp_path, target, bitrate):
    payload, code = conversion.run(arguments(
        video, to=target, output=str(tmp_path / 'out'), video_bitrate=bitrate, video_crf=18))

    assert code == 0, payload
    row = payload['results'][0]
    assert Path(row['outputs'][0]['path']).is_file()
    assert any('CRF 18' in line for line in row['logs'])
    if bitrate:
        assert any('640 kbps' in line for line in row['logs'])


@pytest.mark.parametrize(('option', 'target'), [
    ({'video_bitrate': 640}, 'mp3'),
    ({'hardware_acceleration': 'software'}, 'mp3'),
    ({'hardware_acceleration': 'videotoolbox'}, 'webm'),
])
def test_unsupported_video_options_fail_without_starting_conversion(video, tmp_path, option, target):
    source = tmp_path / 'recording.mp4'
    shutil.copyfile(video, source)
    payload, code = conversion.run(arguments(source, to=target, output=str(tmp_path / 'out'), **option))

    assert code == 1, payload
    assert payload['results'][0]['error']['code'] == 'incompatible_options'
    assert not (tmp_path / 'out').exists()


def test_option_incompatible_targets_are_not_menu_candidates(video, tmp_path):
    with pytest.raises(CommandError) as captured:
        conversion.run(arguments(video, output=str(tmp_path / 'out'), video_bitrate=640))

    candidates = {row['target']: row for row in captured.value.candidates}
    assert candidates['mp4']['available'] is True
    assert candidates['gif']['available'] is False
    assert '视频' in candidates['gif']['unavailableReason']


def test_successful_conversion_reports_engine_and_keeps_loss_logs(tmp_path):
    from PIL import Image

    source = tmp_path / 'transparent.png'
    Image.new('RGBA', (8, 6), color=(255, 0, 0, 100)).save(source)
    payload, code = conversion.run(arguments(source, to='jpg', output=str(tmp_path / 'out')))

    assert code == 0, payload
    row = payload['results'][0]
    assert row['engine'] == 'pillow'
    assert any('白色背景' in line for line in row['logs'])
    with Image.open(row['outputs'][0]['path']) as output:
        assert output.format == 'JPEG'
