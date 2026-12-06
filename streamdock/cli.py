from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import re
import sys

from . import __version__
from .common import CommandError, classify_exception, make_envelope, make_result


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise CommandError('invalid_arguments', message)


def _positive(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError('数值必须为大于 0 的有限数值')
    return number


def _integer_between(minimum, maximum):
    def parse(value):
        number = int(value)
        if not minimum <= number <= maximum:
            raise argparse.ArgumentTypeError(f'数值必须在 {minimum} 到 {maximum} 之间')
        return number
    return parse


def _global_options(parser):
    parser.add_argument('--json', action='store_true', default=argparse.SUPPRESS, help='输出 JSON 结果')
    parser.add_argument('--quiet', action='store_true', default=argparse.SUPPRESS, help='关闭日常进度输出')
    parser.add_argument('--version', action='version', version=f'StreamDock {__version__}')


def _inputs(parser):
    parser.add_argument('inputs', nargs='*', help='文件路径、链接或分享文案')
    parser.add_argument('--input-file', help='UTF-8 输入清单，- 表示标准输入')
    parser.add_argument('-o', '--output', default='./streamdock-output', help='结果保存目录')
    parser.add_argument('--timeout', type=_positive, help='每项执行预算，单位为秒')
    parser.add_argument('--fail-fast', action='store_true', help='遇到失败停止后续处理')


def build_parser():
    parser = Parser(prog='sd', description='StreamDock 媒体获取与文件转换。sd 链接直接下载；sd 文件路径选择转换格式。')
    parser.set_defaults(json=False, quiet=False)
    _global_options(parser)
    commands = parser.add_subparsers(dest='command')

    convert = commands.add_parser('convert', help='转换文件，省略 --to 时选择目标格式')
    _global_options(convert)
    _inputs(convert)
    convert.add_argument('--to', help='目标格式')
    convert.add_argument('--from', dest='source_format', help='指定源格式')
    convert.add_argument('--recursive', action='store_true', help='递归转换目录内文件')
    convert.add_argument('--naming', choices=('append', 'keep', 'skip', 'overwrite', 'timestamp'), default='append')
    convert.add_argument('--image-quality', type=_integer_between(1, 100))
    convert.add_argument('--audio-bitrate', type=_integer_between(32, 512), help='音频码率，kbit/s，输入需含音轨')
    convert.add_argument('--audio-sample-rate', type=_integer_between(0, 192000),
                         help='音频采样率，Hz；0 使用默认，正数要求输入含音轨')
    convert.add_argument('--video-max-width', type=_integer_between(0, 7680))
    convert.add_argument('--video-fps', type=_integer_between(0, 240))
    convert.add_argument('--video-crf', type=_integer_between(0, 51))
    convert.add_argument('--video-bitrate', type=_integer_between(0, 100000), help='视频码率，kbit/s，0 表示自动')
    convert.add_argument('--hardware-acceleration', choices=('software', 'videotoolbox'),
                         help='software 或 macOS MP4 编码 videotoolbox，实际能力取决于 FFmpeg')
    convert.add_argument('--password-file')
    convert.add_argument('--dry-run', action='store_true', help='输出转换计划')

    media = commands.add_parser('media', help='解析和下载媒体')
    _global_options(media)
    actions = media.add_subparsers(dest='media_action', required=True)
    for action, help_text in (('probe', '查看作品和可选流'), ('download', '下载媒体及可选附件')):
        subcommand = actions.add_parser(action, help=help_text)
        _global_options(subcommand)
        _inputs(subcommand)
        subcommand.add_argument('--cookies-file', help='单次授权文件，仅支持 B站、抖音、快手、微博、小红书、视频号')
        if action == 'download':
            subcommand.add_argument('--format', default='auto', help='auto 或媒体导出格式')
            selection = subcommand.add_mutually_exclusive_group()
            selection.add_argument('--stream', help='选择视频流 sid')
            selection.add_argument('--quality', help='选择平台返回的清晰度标签')
            subcommand.add_argument('--save-assets', action='store_true')
            subcommand.add_argument('--subtitle-strategy', choices=('native', 'native-asr', 'native-asr-ocr', 'ocr'))

    formats = commands.add_parser('formats', help='查询转换路径和媒体输出格式')
    _global_options(formats)
    formats.add_argument('--from', dest='source_format')
    formats.add_argument('--to')
    formats.add_argument('--media', action='store_true')

    doctor = commands.add_parser('doctor', help='检查本地处理依赖')
    _global_options(doctor)
    doctor.add_argument('--for', dest='purpose', choices=('media', 'convert'))
    doctor.add_argument('--from', dest='source_format')
    doctor.add_argument('--to')
    doctor.add_argument('--check-browser', action='store_true')
    return parser


def _formats(args):
    from .capabilities import capability_info
    if args.media:
        if args.source_format or args.to:
            raise CommandError('invalid_arguments', '--media 与 --from/--to 不能同时使用。')
        from fetchers.exporters import OUTPUT_FORMATS
        items = [make_result(name, 'success', format=name, kind=spec.kind, mode=spec.mode)
                 for name, spec in OUTPUT_FORMATS.items()]
        items.insert(0, make_result('auto', 'success', format='auto', kind='auto', mode='auto',
                                    description='按作品类型选择 MP4、M4A 或图片 ZIP'))
        items.append(make_result('zip', 'success', format='zip', kind='images', mode='archive',
                                 description='保存原图及图片 ZIP'))
    else:
        from converters.registry import list_capabilities, normalize_format
        seen = set()
        items = []
        for capability in list_capabilities():
            source, target = normalize_format(capability.source), normalize_format(capability.target)
            if (source, target) in seen:
                continue
            seen.add((source, target))
            if args.source_format and source != normalize_format(args.source_format):
                continue
            if args.to and target != normalize_format(args.to):
                continue
            items.append(make_result(f'{source} → {target}', 'success', **capability_info(capability)))
    return make_envelope('formats', items), 0


def _doctor(args):
    from .capabilities import dependency_status
    names = {'python', 'ffmpeg', 'ffprobe', 'pillow', 'openpyxl', 'playwright', 'libreoffice', 'libarchive', 'tesseract', 'asr'}
    required = {'python'}
    if args.purpose == 'media':
        required.update(('ffmpeg', 'ffprobe'))
    if args.source_format or args.to:
        if args.purpose != 'convert' or not (args.source_format and args.to):
            raise CommandError('invalid_arguments', '转换依赖检查需要 --for convert --from 和 --to。')
        from converters.registry import find_capability
        capability = find_capability(args.source_format, args.to)
        if capability is None:
            raise CommandError('unsupported_conversion', '所选转换路径未登记。')
        required.update(capability.to_dict()['contract']['dependencies'])
    names.update(required)
    items = []
    for name in sorted(names):
        info = dependency_status(name)
        available = info['status'] == 'ok'
        items.append(make_result(name, 'success' if available or name not in required else 'failed',
                                 dependencyStatus=info['status'], detail=info['detail'], required=name in required))
    if args.check_browser:
        from fetchers.browser_runtime import browser_capability
        browser = browser_capability(refresh=True)
        items.append(make_result('browser', 'success' if browser['status'] == 'ok' else 'failed',
                                 dependencyStatus=browser['status'], detail=browser.get('detail', ''), check=browser))
    payload = make_envelope('doctor', items)
    return payload, 0 if payload['success'] else 1


def _render(payload, json_output):
    from .presentation import render
    return render(payload, json_output)


def _is_media_input(value):
    try:
        path = Path(value).expanduser()
        if (path.is_absolute() or value.startswith(('./', '../', '.\\', '..\\'))
                or re.match(r'^[A-Za-z]:[\\/]|^\\\\', value) or path.exists()):
            return False
    except (OSError, ValueError, RuntimeError):
        pass
    return re.search(r'https?://\S+', value, re.IGNORECASE) is not None


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    json_output = '--json' in arguments
    insertion = 0
    while insertion < len(arguments) and arguments[insertion] in {'--json', '--quiet'}:
        insertion += 1
    commands = {'convert', 'media', 'formats', 'doctor', '--help', '-h', '--version'}
    if insertion < len(arguments) and arguments[insertion] not in commands:
        arguments[insertion:insertion] = ['media', 'download'] if _is_media_input(arguments[insertion]) else ['convert']
    command = arguments[insertion] if insertion < len(arguments) and arguments[insertion] in commands else 'convert'
    if command == 'media':
        actions = [value for value in arguments[insertion + 1:] if value not in {'--json', '--quiet'}]
        if actions and actions[0] in {'probe', 'download'}:
            command = f'media.{actions[0]}'
    try:
        args = build_parser().parse_args(arguments)
        json_output = args.json
        command = args.command or 'convert'
        if args.command is None:
            raise CommandError('input_required', '使用 sd 链接下载、sd 文件路径转换，或使用 --help 查看命令。')
        if args.command == 'convert':
            from .conversion import run
            payload, code = run(args)
        elif args.command == 'media':
            from .media import run
            command = f'media.{args.media_action}'
            payload, code = run(args)
        elif args.command == 'formats':
            payload, code = _formats(args)
        else:
            payload, code = _doctor(args)
    except CommandError as exc:
        extra = {'error': classify_exception(exc)}
        if exc.candidates is not None:
            extra['candidates'] = exc.candidates
        payload = make_envelope(command, exc.results, **extra)
        code = exc.exit_code
    except KeyboardInterrupt:
        payload = make_envelope(command, [], error={'code': 'task_cancelled', 'message': '操作已取消',
                                                   'stage': 'execute', 'retryable': False})
        code = 130
    except Exception as exc:
        payload = make_envelope(command, [], error=classify_exception(exc))
        code = 1
    _render(payload, json_output)
    return code
