from __future__ import annotations

import importlib.util
from pathlib import Path
import shutil


MODULES = {'pillow': 'PIL', 'openpyxl': 'openpyxl', 'pyyaml': 'yaml',
           'python-docx': 'docx', 'reportlab': 'reportlab', 'ebooklib': 'ebooklib',
           'cairosvg': 'cairosvg', 'rarfile': 'rarfile', 'playwright': 'playwright',
           'opencc': 'opencc'}
COMMANDS = {'libreoffice': ('soffice', 'libreoffice'), 'libarchive': ('bsdtar',),
            'ffmpeg': ('ffmpeg',), 'ffprobe': ('ffprobe',), 'tesseract': ('tesseract',)}


def dependency_status(name):
    if name in {'python', 'python-archive'}:
        return {'name': name, 'status': 'ok', 'detail': 'Python 内置能力'}
    if name in MODULES:
        try:
            available = importlib.util.find_spec(MODULES[name]) is not None
        except (ImportError, ValueError):
            available = False
        return {'name': name, 'status': 'ok' if available else 'missing',
                'detail': MODULES[name] if available else f'需要安装 {name}'}
    if name == 'asr':
        from fetchers.subtitle_asr import asr_available, asr_engine_status
        engine = asr_engine_status()
        available = asr_available()
        return {'name': name, 'status': 'ok' if available else 'missing',
                'detail': engine.detail if available or not engine.available else '需要安装 FFmpeg'}
    if name in COMMANDS:
        from runtime_checks import augmented_path
        binary = None
        for command in COMMANDS[name]:
            binary = shutil.which(command, path=augmented_path())
            if binary:
                break
        if not binary and name == 'libreoffice':
            bundled = Path.home() / '.cache/codex-runtimes/codex-primary-runtime/dependencies/bin/soffice'
            if bundled.is_file():
                binary = str(bundled)
        return {'name': name, 'status': 'ok' if binary else 'missing',
                'detail': binary or f'需要安装 {name}'}
    return {'name': name, 'status': 'missing', 'detail': '外部工具能力'}


def capability_info(capability):
    info = capability.to_dict()
    dependencies = info['contract']['dependencies']
    missing = [name for name in dependencies if dependency_status(name)['status'] != 'ok']
    return {**info, 'available': not missing and info['level'] != 'vendor',
            'missingDependencies': missing}
