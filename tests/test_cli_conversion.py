from __future__ import annotations

import importlib
import io
import json
from pathlib import Path
import re
import signal
from types import SimpleNamespace
import zipfile

import pytest
from PIL import Image


def conversion():
    try:
        return importlib.import_module('streamdock.conversion')
    except ModuleNotFoundError as exc:
        pytest.fail(f'CLI conversion handler is not implemented: {exc}')


def arguments(*inputs, **overrides):
    options = dict(
        inputs=[str(value) for value in inputs], input_file=None, to=None,
        source_format=None, output=None, recursive=False, naming='append',
        timeout=None, image_quality=None, audio_bitrate=None,
        audio_sample_rate=None, video_max_width=None, video_fps=None,
        video_crf=None, password_file=None, dry_run=False, fail_fast=False,
        json=True, quiet=True,
    )
    options.update(overrides)
    return SimpleNamespace(**options)


def csv_file(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('name,score\nAda,42\n', encoding='utf-8')
    return path


def image_file(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new('RGB', (8, 6), color='red').save(path)
    return path


def test_csv_conversion_publishes_validated_real_output(tmp_path):
    source = csv_file(tmp_path / 'report.csv')
    payload, code = conversion().run(arguments(source, to='JSON', output=str(tmp_path / 'out')))
    assert code == 0
    assert payload['summary']['succeeded'] == 1
    row = payload['results'][0]
    assert row['sourceFormat'] == 'csv'
    assert row['targetFormat'] == 'json'
    output = Path(row['outputs'][0]['path'])
    assert output == tmp_path / 'out' / 'report_converted.json'
    assert json.loads(output.read_text(encoding='utf-8')) == [{'name': 'Ada', 'score': '42'}]
    assert row['validation']['valid']
    assert not list((tmp_path / 'out').glob('.streamdock-*'))


def test_png_and_jpg_both_convert_to_real_webp(tmp_path):
    png = image_file(tmp_path / 'a.png')
    jpg = image_file(tmp_path / 'b.jpg')
    payload, code = conversion().run(arguments(png, jpg, to='webp', output=str(tmp_path / 'out')))
    assert code == 0
    assert [row['status'] for row in payload['results']] == ['success', 'success']
    for row in payload['results']:
        with Image.open(row['outputs'][0]['path']) as actual:
            assert actual.format == 'WEBP'
            assert actual.size == (8, 6)


def test_missing_target_json_returns_candidates_without_creating_outputs(tmp_path):
    module = conversion()
    source = csv_file(tmp_path / 'report.csv')
    from streamdock.common import CommandError

    with pytest.raises(CommandError) as captured:
        module.run(arguments(source, output=str(tmp_path / 'out')))
    error = captured.value
    assert error.code == 'target_required'
    assert error.exit_code == 2
    assert error.results[0]['status'] == 'not_started'
    candidate = next(item for item in error.candidates if item['target'] == 'json')
    assert candidate['available'] is True
    assert candidate['sourceFormats'] == ['csv']
    assert candidate['level'] == 'stable'
    assert not (tmp_path / 'out').exists()


class Terminal(io.StringIO):
    def isatty(self):
        return True


def test_menu_uses_mixed_source_intersection_and_reprompts_on_invalid_choice(tmp_path, monkeypatch):
    module = conversion()
    png = image_file(tmp_path / 'a.png')
    jpg = image_file(tmp_path / 'b.jpg')
    stderr = Terminal()
    monkeypatch.setattr(module.sys, 'stderr', stderr)
    monkeypatch.setattr(module.sys, 'stdin', Terminal('invalid\nWeBp\n'))
    payload, code = module.run(arguments(png, jpg, output=str(tmp_path / 'out'), json=False))
    assert code == 0
    assert [row['targetFormat'] for row in payload['results']] == ['webp', 'webp']
    assert 'WEBP' in stderr.getvalue()
    assert '无效' in stderr.getvalue()
    assert '2' in stderr.getvalue()


def test_explicit_target_keeps_processing_after_missing_and_incompatible_input(tmp_path):
    module = conversion()
    source = csv_file(tmp_path / 'ok.csv')
    image = image_file(tmp_path / 'image.png')
    payload, code = module.run(arguments(tmp_path / 'missing.csv', image, source,
                                         to='json', output=str(tmp_path / 'out')))
    assert code == 1
    assert [row['status'] for row in payload['results']] == ['failed', 'failed', 'success']
    assert payload['summary']['total'] == 3
    assert payload['results'][0]['error']['code'] == 'invalid_input'
    assert payload['results'][1]['error']['code'] == 'unsupported_conversion'


def test_skip_keeps_existing_file_and_returns_success(tmp_path):
    module = conversion()
    source = csv_file(tmp_path / 'report.csv')
    out = tmp_path / 'out'
    out.mkdir()
    existing = out / 'report.json'
    existing.write_text('keep this', encoding='utf-8')
    payload, code = module.run(arguments(source, to='json', output=str(out), naming='skip'))
    assert code == 0
    assert payload['results'][0]['status'] == 'skipped'
    assert existing.read_text() == 'keep this'


def test_recursive_conversion_preserves_structure_and_excludes_output_directory(tmp_path):
    module = conversion()
    source = tmp_path / 'tree'
    csv_file(source / 'b' / 'second.csv')
    csv_file(source / 'a' / 'first.csv')
    out = source / 'converted'
    csv_file(out / 'old.csv')
    payload, code = module.run(arguments(source, source / 'a' / 'first.csv', to='json',
                                         output=str(out), recursive=True))
    assert code == 0
    assert payload['summary']['total'] == 2
    assert [row['relativePath'] for row in payload['results']] == ['a/first.csv', 'b/second.csv']
    assert all(row['originalDirectory'] == str(source) for row in payload['results'])
    assert (out / 'a' / 'first_converted.json').exists()
    assert (out / 'b' / 'second_converted.json').exists()


def test_single_directory_packs_as_archive(tmp_path):
    module = conversion()
    source = tmp_path / 'project'
    csv_file(source / 'nested' / 'report.csv')
    payload, code = module.run(arguments(source, to='zip', output=str(tmp_path / 'out')))
    assert code == 0
    assert payload['results'][0]['sourceFormat'] == 'folder'
    with zipfile.ZipFile(payload['results'][0]['outputs'][0]['path']) as archive:
        assert archive.read('nested/report.csv') == b'name,score\nAda,42\n'


def test_dry_run_describes_path_without_creating_output(tmp_path):
    module = conversion()
    source = csv_file(tmp_path / 'report.csv')
    payload, code = module.run(arguments(source, to='json', output=str(tmp_path / 'out'), dry_run=True))
    assert code == 0
    row = payload['results'][0]
    assert row['planned'] is True
    assert row['plan']['capability']['engine'] == 'python/openpyxl'
    assert row['plan']['outputs'][0]['path'] == str(tmp_path / 'out' / 'report_converted.json')
    assert row['outputs'] == []
    assert not (tmp_path / 'out').exists()


def test_list_relative_paths_are_resolved_against_list_directory(tmp_path, monkeypatch):
    module = conversion()
    source = csv_file(tmp_path / 'lists' / 'with spaces.csv')
    manifest = source.parent / 'files.txt'
    manifest.write_text('with spaces.csv\nwith spaces.csv\n', encoding='utf-8')
    monkeypatch.chdir(tmp_path)
    payload, code = module.run(arguments(input_file=str(manifest), to='json', output=str(tmp_path / 'out')))
    assert code == 0
    assert payload['summary']['total'] == 1
    assert Path(payload['results'][0]['outputs'][0]['path']).name == 'with spaces_converted.json'


def test_fail_fast_marks_remaining_inputs_not_started(tmp_path):
    module = conversion()
    source = csv_file(tmp_path / 'ok.csv')
    payload, code = module.run(arguments(tmp_path / 'missing.csv', source, to='json',
                                         output=str(tmp_path / 'out'), fail_fast=True))
    assert code == 1
    assert [row['status'] for row in payload['results']] == ['failed', 'not_started']
    assert not (tmp_path / 'out' / 'ok_converted.json').exists()


def test_overwrite_preserves_every_source_in_the_batch(tmp_path):
    module = conversion()
    png = image_file(tmp_path / 'art.png')
    jpg = image_file(tmp_path / 'art.jpg')
    original = jpg.read_bytes()
    payload, code = module.run(arguments(png, jpg, to='jpg', output=str(tmp_path), naming='overwrite'))
    assert code == 1
    assert payload['results'][0]['status'] == 'failed'
    assert payload['results'][0]['error']['code'] == 'input_output_conflict'
    assert jpg.read_bytes() == original


def test_overwrite_rejects_a_hard_link_to_a_source_file(tmp_path):
    module = conversion()
    source = csv_file(tmp_path / 'report.csv')
    out = tmp_path / 'out'
    out.mkdir()
    (out / 'report.json').hardlink_to(source)
    payload, code = module.run(arguments(source, to='json', output=str(out), naming='overwrite'))
    assert code == 1
    assert payload['results'][0]['error']['code'] == 'input_output_conflict'
    assert source.read_text() == 'name,score\nAda,42\n'


def test_dry_run_reserves_distinct_names_for_same_basename(tmp_path):
    module = conversion()
    first = csv_file(tmp_path / 'a' / 'report.csv')
    second = csv_file(tmp_path / 'b' / 'report.csv')
    out = tmp_path / 'out'
    payload, code = module.run(arguments(first, second, to='json', output=str(out), dry_run=True))
    assert code == 0
    assert [Path(row['plan']['outputs'][0]['path']).name for row in payload['results']] == [
        'report_converted.json', 'report_converted_2.json']
    assert not out.exists()


def test_vendor_dry_run_includes_external_tool_plan(tmp_path):
    module = conversion()
    source = tmp_path / 'document.pdf'
    source.write_bytes(b'%PDF-1.4\n%%EOF\n')
    payload, code = module.run(arguments(source, to='docx', output=str(tmp_path / 'out'), dry_run=True))
    assert code == 0
    row = payload['results'][0]
    assert row['planned'] is True
    assert row['plan']['capability']['level'] == 'vendor'
    assert row['plan']['executable'] is False
    assert row['vendorRecommendations']


def test_cancellation_retains_completed_output_and_cleans_parent_workspace(tmp_path, monkeypatch):
    module = conversion()
    sources = [csv_file(tmp_path / f'{name}.csv') for name in ('a', 'b', 'c')]
    original_convert = module.convert_file_with_timeout
    workspaces = []

    def cancel_second(input_path, input_name, source, target, output_dir, **options):
        workspaces.append(output_dir)
        if input_name == 'b.csv':
            (output_dir / 'partial.json').write_text('unfinished')
            raise KeyboardInterrupt
        return original_convert(input_path, input_name, source, target, output_dir, **options)

    monkeypatch.setattr(module, 'convert_file_with_timeout', cancel_second)
    payload, code = module.run(arguments(*sources, to='json', output=str(tmp_path / 'out')))
    assert code == 130
    assert [row['status'] for row in payload['results']] == ['success', 'cancelled', 'not_started']
    assert Path(payload['results'][0]['outputs'][0]['path']).exists()
    assert all(not workspace.exists() for workspace in workspaces)
    assert list((tmp_path / 'out').iterdir()) == [tmp_path / 'out' / 'a_converted.json']


@pytest.mark.parametrize('naming', ['append', 'overwrite'])
def test_sigint_after_publication_retains_cancelled_items_output(tmp_path, monkeypatch, naming):
    module = conversion()
    sources = [csv_file(tmp_path / f'{name}.csv') for name in ('a', 'b', 'c')]
    out = tmp_path / 'out'
    suffix = '_converted' if naming == 'append' else ''
    cancelled_output = out / f'b{suffix}.json'
    real_publish = module.publish_no_replace
    real_replace = Path.replace

    def publish_then_interrupt(source, destination):
        real_publish(source, destination)
        if destination == cancelled_output:
            signal.raise_signal(signal.SIGINT)

    def replace_then_interrupt(source, destination):
        replaced = real_replace(source, destination)
        if destination == cancelled_output:
            signal.raise_signal(signal.SIGINT)
        return replaced

    monkeypatch.setattr(module, 'publish_no_replace', publish_then_interrupt)
    monkeypatch.setattr(Path, 'replace', replace_then_interrupt)
    payload, code = module.run(arguments(*sources, to='json', output=str(out), naming=naming))
    assert code == 130
    assert [row['status'] for row in payload['results']] == ['success', 'cancelled', 'not_started']
    cancelled = payload['results'][1]
    assert cancelled['outputs'] == [{'path': str(cancelled_output), 'kind': 'file'}]
    assert cancelled['error']['code'] == 'cancelled'
    assert cancelled['validation']['valid']
    assert json.loads(cancelled_output.read_text()) == [{'name': 'Ada', 'score': '42'}]
    assert set(out.iterdir()) == {out / f'a{suffix}.json', cancelled_output}


def test_split_rar_groups_include_parent_and_keep_unrelated_files(tmp_path):
    module = conversion()
    parts = []
    for folder in ('a', 'b'):
        for part in (2, 1):
            path = tmp_path / folder / f'backup.part{part}.rar'
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b'Rar!\x1a\x07\x00' + b'\x00' * 30)
            parts.append(path)
    ordinary = csv_file(tmp_path / 'ordinary.csv')
    payload, code = module.run(arguments(parts[0], ordinary, *parts[1:], to='folder', dry_run=True))
    assert code == 1
    assert payload['summary']['total'] == 3
    assert [row['status'] for row in payload['results']] == ['success', 'failed', 'success']
    assert len(payload['results'][0]['members']) == 2
    assert len(payload['results'][2]['members']) == 2
    assert all(Path(member).parent == tmp_path / 'a' for member in payload['results'][0]['members'])
    assert all(Path(member).parent == tmp_path / 'b' for member in payload['results'][2]['members'])


def test_empty_recursive_directory_is_command_input_error(tmp_path):
    module = conversion()
    from streamdock.common import CommandError
    directory = tmp_path / 'empty'
    directory.mkdir()
    with pytest.raises(CommandError) as captured:
        module.run(arguments(directory, recursive=True, to='json'))
    assert captured.value.exit_code == 2


def test_no_common_interactive_target_returns_per_source_candidates(tmp_path, monkeypatch):
    module = conversion()
    from streamdock.common import CommandError
    source = csv_file(tmp_path / 'report.csv')
    image = image_file(tmp_path / 'image.png')
    monkeypatch.setattr(module.sys, 'stderr', Terminal())
    monkeypatch.setattr(module.sys, 'stdin', Terminal('json\n'))
    with pytest.raises(CommandError) as captured:
        module.run(arguments(source, image, json=False))
    assert captured.value.code == 'no_common_target'
    assert captured.value.exit_code == 2
    assert {candidate['sourceFormats'][0] for candidate in captured.value.candidates} == {'csv', 'png'}


@pytest.mark.parametrize('choice', ['q\n', ''])
def test_menu_cancel_and_eof_return_cancelled_results(tmp_path, monkeypatch, choice):
    module = conversion()
    source = csv_file(tmp_path / 'report.csv')
    monkeypatch.setattr(module.sys, 'stderr', Terminal())
    monkeypatch.setattr(module.sys, 'stdin', Terminal(choice))
    payload, code = module.run(arguments(source, json=False, output=str(tmp_path / 'out')))
    assert code == 130
    assert payload['results'][0]['status'] == 'cancelled'
    assert not (tmp_path / 'out').exists()


def test_archive_extraction_can_overwrite_an_existing_file_with_a_directory(tmp_path):
    module = conversion()
    source = tmp_path / 'package.zip'
    with zipfile.ZipFile(source, 'w') as archive:
        archive.writestr('nested/data.txt', 'complete contents')
    out = tmp_path / 'out'
    out.mkdir()
    (out / 'package').write_text('old result')
    payload, code = module.run(arguments(source, to='folder', output=str(out), naming='overwrite'))
    assert code == 0
    assert payload['results'][0]['outputs'] == [{'path': str(out / 'package'), 'kind': 'directory'}]
    assert (out / 'package' / 'nested' / 'data.txt').read_text() == 'complete contents'
    assert sorted(path.name for path in out.iterdir()) == ['package']


def test_parent_rejects_child_output_that_failed_validation(tmp_path, monkeypatch):
    module = conversion()
    from converters.models import ConversionResult
    source = csv_file(tmp_path / 'report.csv')

    def invalid_output(input_path, input_name, source, target, output_dir, **options):
        produced = output_dir / 'output.json'
        produced.write_text('bad output')
        return ConversionResult(True, output_path=produced, validation={'valid': False})

    monkeypatch.setattr(module, 'convert_file_with_timeout', invalid_output)
    payload, code = module.run(arguments(source, to='json', output=str(tmp_path / 'out')))
    assert code == 1
    assert payload['results'][0]['error']['code'] == 'invalid_output'
    assert not (tmp_path / 'out').exists()


def test_animated_gif_to_png_publishes_a_frame_directory(tmp_path):
    module = conversion()
    source = tmp_path / 'animation.gif'
    Image.new('RGB', (8, 6), 'red').save(
        source, save_all=True, append_images=[Image.new('RGB', (8, 6), 'blue')],
        duration=100, loop=0)
    payload, code = module.run(arguments(source, to='png', output=str(tmp_path / 'out')))
    assert code == 0
    output = payload['results'][0]['outputs'][0]
    assert output['kind'] == 'directory'
    assert Path(output['path']).name == 'animation_converted'
    assert len(list(Path(output['path']).glob('*.png'))) == 2


def test_without_a_terminal_missing_target_returns_candidates(tmp_path, monkeypatch):
    module = conversion()
    from streamdock.common import CommandError
    source = csv_file(tmp_path / 'report.csv')
    monkeypatch.setattr(module.sys, 'stderr', io.StringIO())
    monkeypatch.setattr(module.sys, 'stdin', io.StringIO())
    with pytest.raises(CommandError) as captured:
        module.run(arguments(source, json=False))
    assert captured.value.code == 'target_required'
    assert any(candidate['target'] == 'json' for candidate in captured.value.candidates)


def test_stdin_path_list_uses_independent_control_terminal(tmp_path, monkeypatch):
    module = conversion()
    import builtins
    source = csv_file(tmp_path / 'report.csv')
    terminal = Terminal('json\n')
    real_open = builtins.open

    def open_control_terminal(path, *args, **kwargs):
        if str(path) in {'/dev/tty', 'CONIN$'}:
            return terminal
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(module.sys, 'stderr', Terminal())
    monkeypatch.setattr(module.sys, 'stdin', io.StringIO(f'{source}\n'))
    monkeypatch.setattr(builtins, 'open', open_control_terminal)
    payload, code = module.run(arguments(input_file='-', json=False, output=str(tmp_path / 'out')))
    assert code == 0
    assert payload['results'][0]['targetFormat'] == 'json'
    assert terminal.closed


def test_unavailable_engine_has_no_number_and_returns_failure(tmp_path, monkeypatch):
    module = conversion()
    from streamdock.common import CommandError
    source = csv_file(tmp_path / 'report.csv')
    real_info = module.capability_info

    def unavailable(capability):
        return {**real_info(capability), 'available': False, 'missingDependencies': ['missing-engine']}

    stderr = Terminal()
    monkeypatch.setattr(module.sys, 'stderr', stderr)
    monkeypatch.setattr(module.sys, 'stdin', Terminal('1\n'))
    monkeypatch.setattr(module, 'capability_info', unavailable)
    with pytest.raises(CommandError) as captured:
        module.run(arguments(source, json=False))
    assert captured.value.exit_code == 1
    assert captured.value.code == 'no_available_target'
    assert 'missing-engine' in stderr.getvalue()
    assert '  1  ' not in stderr.getvalue()


def test_incompatible_options_filter_interactive_routes(tmp_path, monkeypatch):
    module = conversion()
    from streamdock.common import CommandError
    source = csv_file(tmp_path / 'report.csv')
    with pytest.raises(CommandError) as captured:
        module.run(arguments(source, image_quality=80))
    assert all(not candidate['available'] for candidate in captured.value.candidates)
    assert all('image-quality' in candidate['unavailableReason'] for candidate in captured.value.candidates)


def test_declared_content_mismatch_fails_preflight_before_menu(tmp_path, monkeypatch):
    module = conversion()
    source = tmp_path / 'fake.png'
    source.write_text('name,score\nAda,42\n')
    valid = image_file(tmp_path / 'good.png')
    stderr = Terminal()
    monkeypatch.setattr(module.sys, 'stderr', stderr)
    monkeypatch.setattr(module.sys, 'stdin', Terminal('webp\n'))
    payload, code = module.run(arguments(source, valid, json=False))
    assert code == 1
    assert [row['status'] for row in payload['results']] == ['failed', 'not_started']
    assert '--from' in payload['results'][0]['error']['message']
    assert '输入编号' not in stderr.getvalue()


def test_missing_split_rar_member_is_reported_during_dry_run(tmp_path):
    module = conversion()
    first = tmp_path / 'backup.part1.rar'
    first.write_bytes(b'Rar!\x1a\x07\x00' + b'\x00' * 30)
    payload, code = module.run(arguments(first, tmp_path / 'backup.part2.rar', to='folder', dry_run=True))
    assert code == 1
    assert payload['summary']['total'] == 1
    assert payload['results'][0]['error']['code'] == 'invalid_input'
    assert 'part2.rar' in payload['results'][0]['error']['message']


def test_live_collision_during_conversion_preserves_other_file(tmp_path, monkeypatch):
    module = conversion()
    source = csv_file(tmp_path / 'report.csv')
    out = tmp_path / 'out'
    original_convert = module.convert_file_with_timeout

    def introduce_collision(*args, **kwargs):
        result = original_convert(*args, **kwargs)
        out.mkdir(exist_ok=True)
        (out / 'report_converted.json').write_text('created by another command')
        return result

    monkeypatch.setattr(module, 'convert_file_with_timeout', introduce_collision)
    payload, code = module.run(arguments(source, to='json', output=str(out)))
    assert code == 0
    assert (out / 'report_converted.json').read_text() == 'created by another command'
    assert payload['results'][0]['outputs'][0]['path'] == str(out / 'report_converted_2.json')


@pytest.mark.parametrize('naming', ['append', 'keep', 'timestamp', 'skip'])
def test_publication_race_preserves_files_created_after_copy(tmp_path, monkeypatch, naming):
    module = conversion()
    source = csv_file(tmp_path / 'report.csv')
    out = tmp_path / 'out'
    real_publish = module._publish
    real_copy = module.shutil.copy2
    publishing = []
    competing = {}

    def remember_destination(source, destination, *, overwrite):
        publishing.append(destination)
        return real_publish(source, destination, overwrite=overwrite)

    def copy_then_create_competitor(source, destination, *args, **kwargs):
        copied = real_copy(source, destination, *args, **kwargs)
        if Path(destination).parent == out and len(competing) < 2:
            competitor = publishing[-1]
            contents = f'created by another command {len(competing) + 1}'
            competitor.write_text(contents)
            competing[competitor] = contents
        return copied

    monkeypatch.setattr(module, '_publish', remember_destination)
    monkeypatch.setattr(module.shutil, 'copy2', copy_then_create_competitor)
    payload, code = module.run(arguments(source, to='json', output=str(out), naming=naming))
    assert code == 0
    assert competing
    assert {path: path.read_text() for path in competing} == competing
    row = payload['results'][0]
    if naming == 'skip':
        assert row['status'] == 'skipped'
        assert row['outputs'][0]['path'] == str(out / 'report.json')
        assert set(out.iterdir()) == {out / 'report.json'}
    else:
        assert row['status'] == 'success'
        output = Path(row['outputs'][0]['path'])
        assert output not in competing
        if naming == 'append':
            assert output.name == 'report_converted_3.json'
        elif naming == 'keep':
            assert output.name == 'report_3.json'
        else:
            assert re.fullmatch(r'report_\d{8}_\d{6}(?:_\d+)?\.json', output.name)
        assert json.loads(output.read_text()) == [{'name': 'Ada', 'score': '42'}]
        assert set(out.iterdir()) == {*competing, output}


@pytest.mark.parametrize('naming', ['append', 'skip'])
def test_publication_race_preserves_directory_created_after_copy(tmp_path, monkeypatch, naming):
    module = conversion()
    source = tmp_path / 'package.zip'
    with zipfile.ZipFile(source, 'w') as archive:
        archive.writestr('data.txt', 'decoded contents')
    out = tmp_path / 'out'
    competitor = out / ('package_converted' if naming == 'append' else 'package')
    real_copy = module.shutil.copytree

    def copy_then_create_competitor(source, destination, *args, **kwargs):
        copied = real_copy(source, destination, *args, **kwargs)
        if Path(destination).parent == out and not competitor.exists():
            competitor.mkdir()
            (competitor / 'existing.txt').write_text('created by another command')
        return copied

    monkeypatch.setattr(module.shutil, 'copytree', copy_then_create_competitor)
    payload, code = module.run(arguments(source, to='folder', output=str(out), naming=naming))
    assert code == 0
    assert (competitor / 'existing.txt').read_text() == 'created by another command'
    row = payload['results'][0]
    if naming == 'skip':
        assert row['status'] == 'skipped'
        assert row['outputs'] == [{'path': str(competitor), 'kind': 'directory'}]
        assert set(out.iterdir()) == {competitor}
    else:
        output = out / 'package_converted_2'
        assert row['status'] == 'success'
        assert row['outputs'] == [{'path': str(output), 'kind': 'directory'}]
        assert (output / 'data.txt').read_text() == 'decoded contents'
        assert set(out.iterdir()) == {competitor, output}


def test_gif_to_png_publishes_a_frame_directory(tmp_path):
    module = conversion()
    source = tmp_path / 'animation.gif'
    first = Image.new('RGB', (8, 6), color='red')
    first.save(source, save_all=True, append_images=[Image.new('RGB', (8, 6), color='blue')], duration=100)
    payload, code = module.run(arguments(source, to='png', output=str(tmp_path / 'out')))
    assert code == 0
    output = payload['results'][0]['outputs'][0]
    assert output['kind'] == 'directory'
    assert len(list(Path(output['path']).glob('*.png'))) == 2


def test_vendor_execution_fails_with_external_tool_recommendations(tmp_path):
    module = conversion()
    source = tmp_path / 'document.pdf'
    source.write_bytes(b'%PDF-1.4\n%%EOF\n')
    payload, code = module.run(arguments(source, to='docx', output=str(tmp_path / 'out')))
    assert code == 1
    assert payload['results'][0]['error']['code'] == 'vendor_required'
    assert payload['results'][0]['vendorRecommendations']
    assert not (tmp_path / 'out').exists()


@pytest.mark.parametrize('target', ['', '.', 'unknown-format'])
def test_explicit_invalid_target_is_a_command_error(tmp_path, target):
    module = conversion()
    from streamdock.common import CommandError
    source = csv_file(tmp_path / 'report.csv')
    with pytest.raises(CommandError) as captured:
        module.run(arguments(source, to=target))
    assert captured.value.code == 'invalid_target'
    assert captured.value.exit_code == 2


def test_overwrite_directory_cannot_replace_an_ancestor_of_any_source(tmp_path, monkeypatch):
    module = conversion()
    from converters.pipeline import convert_file
    monkeypatch.setattr(module, 'convert_file_with_timeout',
                        lambda *args, timeout_seconds, **kwargs: convert_file(*args, **kwargs))
    out = tmp_path / 'out'
    source = out / 'package' / 'package.zip'
    source.parent.mkdir(parents=True)
    with zipfile.ZipFile(source, 'w') as archive:
        archive.writestr('data.txt', 'decoded contents')
    original = source.read_bytes()
    payload, code = module.run(arguments(source, to='folder', output=str(out), naming='overwrite'))
    assert code == 1
    assert payload['results'][0]['error']['code'] == 'input_output_conflict'
    assert source.read_bytes() == original
    assert not (source.parent / 'data.txt').exists()


def test_overwrite_archive_cannot_replace_an_existing_file_inside_directory_input(tmp_path):
    module = conversion()
    source = tmp_path / 'project'
    source.mkdir()
    existing = source / 'project.zip'
    existing.write_bytes(b'original input contents')
    payload, code = module.run(arguments(source, to='zip', output=str(source), naming='overwrite'))
    assert code == 1
    assert payload['results'][0]['error']['code'] == 'input_output_conflict'
    assert existing.read_bytes() == b'original input contents'
