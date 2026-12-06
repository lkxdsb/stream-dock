"""Describe CLI conversion routes without changing shared scheduling keys."""


def route_engine(capability):
    source, target, category = capability.source, capability.target, capability.category
    if category == '数据表格':
        if 'xlsx' in {source, target}:
            return 'openpyxl'
        return 'pyyaml' if 'yaml' in {source, target} else 'python'
    if category == '轻文档':
        if target == 'docx':
            return 'python-docx'
        if target == 'pdf':
            return 'reportlab'
        if source == 'html':
            return 'beautifulsoup4/markdownify' if target == 'md' else 'beautifulsoup4'
        if source in {'md', 'markdown'} and target == 'html':
            return 'markdown/python'
        return 'python'
    if category == 'Office 基础':
        if source == 'docx' and target in {'txt', 'html', 'md'}:
            return 'python-docx/markdownify' if target == 'md' else 'python-docx'
        if source in {'xls', 'ods'} and target == 'csv':
            return 'libreoffice/openpyxl'
        return 'libreoffice'
    if category == '电子书':
        if target == 'pdf':
            return 'ebooklib/reportlab'
        return 'ebooklib/markdownify' if target == 'md' else 'ebooklib'
    if category == '矢量图文档' and target == 'jpg':
        return 'cairosvg/pillow'
    if category == '压缩包':
        if source == 'rar':
            return 'rarfile/libarchive'
        if source == '7z':
            return 'libarchive'
    return capability.engine
