"""Filesystem regressions for title and asset-label byte budgets."""
from pathlib import Path

import pytest

from fetchers.pipeline import available_output_path, safe_asset_label, sanitize_filename
from runtime_checks import commit_partial, partial_output_path


@pytest.mark.parametrize('extension', ['mp4', 'webm'])
@pytest.mark.parametrize(('title', 'expected_stem'), [
    pytest.param('中' * 120, '中' * 40, id='chinese'),
    pytest.param('😀' * 120, '😀' * 30, id='four-byte-unicode'),
    pytest.param('a' * 118 + '😀ending', 'a' * 118, id='incomplete-character-boundary'),
])
def test_media_final_partial_and_collision_paths(tmp_path, title, expected_stem, extension):
    base = sanitize_filename(title)
    first = available_output_path(tmp_path, base, extension)
    first.write_bytes(b'first naming fixture')

    second = available_output_path(tmp_path, base, extension)
    partial = partial_output_path(second, token='0123456789abcdef0123456789abcdef')
    partial.write_bytes(b'second naming fixture')
    commit_partial(partial, second)

    third = available_output_path(tmp_path, base, extension)
    third.write_bytes(b'third naming fixture')

    assert first.name == f'{expected_stem}.{extension}'
    assert second.name == f'{expected_stem}_2.{extension}'
    assert third.name == f'{expected_stem}_3.{extension}'
    assert partial.suffix == f'.{extension}'
    assert len(base.encode('utf-8')) <= 120
    for path in (first, second, third, partial):
        assert len(path.name.encode('utf-8')) <= 255
    assert first.read_bytes() == b'first naming fixture'
    assert second.read_bytes() == b'second naming fixture'
    assert third.read_bytes() == b'third naming fixture'
    assert not partial.exists()


def test_image_archive_partial_has_room_for_images_suffix(tmp_path):
    base = sanitize_filename('图' * 120)
    final = available_output_path(tmp_path, f'{base}_images', 'zip')
    partial = partial_output_path(final, token='0123456789abcdef0123456789abcdef')
    partial.write_bytes(b'archive naming fixture')
    commit_partial(partial, final)

    assert final.name == '图' * 40 + '_images.zip'
    assert len(partial.name.encode('utf-8')) <= 255
    assert final.read_bytes() == b'archive naming fixture'


@pytest.mark.parametrize(('label', 'expected_label'), [
    pytest.param('字' * 48, '字' * 16, id='chinese-label'),
    pytest.param('😀' * 48, '😀' * 12, id='four-byte-label'),
])
def test_long_asset_labels_leave_room_for_title_extension_and_collision(tmp_path, label, expected_label):
    base = sanitize_filename('a' * 120)
    asset_label = safe_asset_label(label, 'asset')
    first = available_output_path(tmp_path, f'{base}_{asset_label}', 'jpeg')
    first.write_bytes(b'first asset naming fixture')
    second = available_output_path(tmp_path, f'{base}_{asset_label}', 'jpeg')
    second.write_bytes(b'second asset naming fixture')

    assert asset_label == expected_label
    assert len(asset_label.encode('utf-8')) <= 48
    assert first.name == 'a' * 120 + f'_{expected_label}.jpeg'
    assert second.name == 'a' * 120 + f'_{expected_label}_2.jpeg'
    assert first.read_bytes() == b'first asset naming fixture'
    assert second.read_bytes() == b'second asset naming fixture'


@pytest.mark.parametrize(('title', 'expected_stem'), [
    ('short ASCII name', 'short ASCII name'),
    ('a' * 130, 'a' * 120),
    (' 中文 😀 ', '中文 😀'),
    (' \tclip:/name? \n . ', 'clip__name_'),
    ('clip.final', 'clip.final'),
    ('', 'media_output'),
    ('...', 'media_output'),
])
def test_short_names_and_existing_cleanup_still_create_files(tmp_path, title, expected_stem):
    final = available_output_path(tmp_path, sanitize_filename(title), 'mp4')
    final.write_bytes(b'short naming fixture')
    assert final.name == expected_stem + '.mp4'
    assert final.read_bytes() == b'short naming fixture'


@pytest.mark.parametrize(('budget', 'expected_stem'), [(9, '汉字'), (10, '汉字😀')])
def test_explicit_byte_budget_keeps_complete_characters(tmp_path, budget, expected_stem):
    final = available_output_path(tmp_path, sanitize_filename('汉字😀尾', max_length=budget), 'srt')
    final.write_text('subtitle naming fixture', encoding='utf-8')
    assert final.stem == expected_stem
    assert final.read_text(encoding='utf-8') == 'subtitle naming fixture'


def test_short_asset_fallback_and_spaces_remain_compatible(tmp_path):
    label = safe_asset_label(None, 'native audio')
    final = available_output_path(tmp_path, 'clip_' + label, 'srt')
    final.write_text('subtitle naming fixture', encoding='utf-8')
    assert final.name == 'clip_native_audio.srt'
    assert final.read_text(encoding='utf-8') == 'subtitle naming fixture'
