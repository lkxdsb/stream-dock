"""CLI engine descriptions follow real routes without changing scheduling keys."""
import json
from pathlib import Path
import zipfile

import pytest


@pytest.mark.parametrize(('source', 'target', 'contents', 'engine'), [
    ('txt', 'rtf', 'Local text', 'python'),
    ('md', 'pdf', '# Local text', 'reportlab'),
    ('html', 'md', '<h1>Local text</h1>', 'beautifulsoup4/markdownify'),
    ('csv', 'json', 'name,value\nLocal,42\n', 'python'),
])
def test_successful_conversion_reports_route_engine(tmp_path, capsys, source, target, contents, engine):
    from streamdock.cli import main

    input_path = tmp_path / f'input.{source}'
    input_path.write_text(contents, encoding='utf-8')
    assert main([str(input_path), '--to', target, '-o', str(tmp_path / 'out'), '--json']) == 0
    row = json.loads(capsys.readouterr().out)['results'][0]
    assert row['engine'] == engine
    assert row['validation']['valid'] is True
    assert Path(row['outputs'][0]['path']).is_file()


def test_epub_pdf_engine_includes_pdf_writer(tmp_path, capsys):
    from ebooklib import epub
    from streamdock.cli import main

    source = tmp_path / 'book.epub'
    book = epub.EpubBook()
    book.set_identifier('cli-engine-test')
    book.set_title('Local book')
    book.set_language('en')
    chapter = epub.EpubHtml(title='Chapter', file_name='chapter.xhtml', lang='en')
    chapter.content = '<h1>Local book</h1><p>Text for conversion.</p>'
    book.add_item(chapter)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ['nav', chapter]
    book.toc = [chapter]
    epub.write_epub(source, book)
    assert main([str(source), '--to', 'pdf', '-o', str(tmp_path / 'out'), '--json']) == 0
    row = json.loads(capsys.readouterr().out)['results'][0]
    assert row['engine'] == 'ebooklib/reportlab'
    assert Path(row['outputs'][0]['path']).read_bytes().startswith(b'%PDF-')


def test_cli_labels_preserve_existing_office_concurrency_keys(monkeypatch):
    from converters.engine_limits import engine_for_route, engine_limit
    from converters.registry import find_capability
    from streamdock.capabilities import capability_info

    assert engine_for_route('docx', 'txt') == 'python-docx/libreoffice'
    assert engine_for_route('docx', 'rtf') == 'python-docx/libreoffice'
    monkeypatch.setenv('STREAMDOCK_ENGINE_PYTHON_DOCX_LIBREOFFICE_CONCURRENCY', '3')
    assert engine_limit(engine_for_route('docx', 'rtf')) == 3
    assert capability_info(find_capability('docx', 'txt'))['engine'] == 'python-docx'
    assert capability_info(find_capability('docx', 'rtf'))['engine'] == 'libreoffice'


def test_archive_human_result_uses_published_paths(tmp_path, capsys):
    from streamdock.cli import main

    source = tmp_path / 'archive.zip'
    with zipfile.ZipFile(source, 'w') as archive:
        archive.writestr('file.txt', 'Local file')
    output = tmp_path / 'out'
    assert main([str(source), '--to', 'folder', '-o', str(output)]) == 0
    out, err = capsys.readouterr()
    assert 'streamdock-cli-convert-' not in out + err
    assert 'ZIP 已解压' in err
    assert str(output) in out
    assert (output / 'archive_converted' / 'file.txt').read_text() == 'Local file'
