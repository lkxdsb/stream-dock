from __future__ import annotations

import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys

from .engines import route_engine


MODULES = {'pillow': 'PIL', 'openpyxl': 'openpyxl', 'pyyaml': 'yaml',
           'python-docx': 'docx', 'reportlab': 'reportlab', 'ebooklib': 'ebooklib',
           'cairosvg': 'cairosvg', 'rarfile': 'rarfile', 'playwright': 'playwright',
           'opencc': 'opencc'}
COMMANDS = {'libreoffice': ('soffice', 'libreoffice'), 'libarchive': ('bsdtar',),
            'ffmpeg': ('ffmpeg',), 'ffprobe': ('ffprobe',), 'tesseract': ('tesseract',)}


def dependency_status(name):
    if name in {'python', 'python-archive'}:
        return {'name': name, 'status': 'ok', 'detail': 'Python 内置能力'}
    if name == 'rar-extractor':
        # rarfile reads stored members itself; compressed/encrypted members may
        # need one of its native helpers. libarchive is the import fallback.
        rarfile = dependency_status('rarfile')
        libarchive = dependency_status('libarchive')
        if rarfile['status'] == 'ok':
            return {'name': name, 'status': 'ok',
                    'detail': 'rarfile 可读取存储 RAR；压缩、加密或分卷 RAR 可能还需要兼容的外部解压引擎，以实际转换为准'}
        if libarchive['status'] == 'ok':
            return {'name': name, 'status': 'ok',
                    'detail': 'libarchive 回退可用；加密和分卷 RAR 需要 rarfile 及兼容的解压引擎'}
        return {'name': name, 'status': 'missing',
                'detail': '需要安装 rarfile 或 bsdtar/libarchive；压缩、加密或分卷 RAR 可能还需要兼容的外部解压引擎'}
    if name == 'videotoolbox':
        if sys.platform != 'darwin':
            return {'name': name, 'status': 'missing', 'detail': 'VideoToolbox 仅支持 macOS，当前平台不可用'}
        ffmpeg = dependency_status('ffmpeg')
        if ffmpeg['status'] != 'ok':
            return {'name': name, 'status': 'missing', 'detail': 'VideoToolbox 需要可用的 FFmpeg h264_videotoolbox 编码器'}
        try:
            completed = subprocess.run([ffmpeg['detail'], '-hide_banner', '-encoders'],
                                       text=True, capture_output=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            return {'name': name, 'status': 'missing', 'detail': '无法确认 FFmpeg 的 VideoToolbox h264_videotoolbox 编码器'}
        encoders = [line.split() for line in completed.stdout.splitlines()]
        if completed.returncode or not any(len(fields) > 1 and fields[1] == 'h264_videotoolbox' for fields in encoders):
            return {'name': name, 'status': 'missing', 'detail': 'FFmpeg 未提供 VideoToolbox h264_videotoolbox 编码器'}
        return {'name': name, 'status': 'ok', 'detail': 'FFmpeg 提供 h264_videotoolbox；设备硬件支持以实际执行为准'}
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
    optional = info['contract'].get('optionalDependencies', [])
    missing_optional = [name for name in optional if dependency_status(name)['status'] != 'ok']
    if info['source'] == 'docx' and info['target'] in {'txt', 'html', 'md'}:
        info['notes'] = info['notes'].removeprefix('依赖本机 LibreOffice；')
    if info['source'] == 'rar':
        info['notes'] += ' 存储 RAR 可由 rarfile 读取；压缩、加密或分卷 RAR 可能还需要兼容的外部解压引擎，以实际转换为准。'
        if 'rarfile' in missing_optional:
            info['notes'] += ' 未安装 rarfile 时使用 libarchive 回退；加密和分卷 RAR 需要 rarfile 及兼容的解压引擎。'
    return {**info, 'available': not missing and info['level'] != 'vendor',
            'missingDependencies': missing, 'missingOptionalDependencies': missing_optional,
            'engine': route_engine(capability)}
