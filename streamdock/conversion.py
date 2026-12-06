"""Local conversion and terminal selection, independent of the web service."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from uuid import uuid4

from converters.batch import BatchInput, collapse_split_archive_inputs
from converters.executor import convert_file_with_timeout
from converters.pipeline import IMAGE_FORMATS, MEDIA_FORMATS, build_output_path
from converters.registry import (
    find_capability, infer_input_format, list_capabilities, normalize_format,
    targets_for_source,
)
from converters.sniff import validate_declared_format
from runtime_checks import _ffprobe, cleanup_partial, partial_output_path, prepare_output_directory

from .capabilities import capability_info, dependency_status
from .common import CommandError, classify_exception, collect_inputs, make_envelope, make_result
from .publication import defer_sigint, publish_no_replace


@dataclass
class _Input:
    path: Path
    original: str
    source: str | None = None
    relative_path: Path | None = None
    original_directory: str | None = None
    members: list[str] = field(default_factory=list)
    error: dict | None = None

    def result(self, status, target=None, **fields):
        metadata = {'sourceFormat': self.source, 'targetFormat': target}
        if self.relative_path is not None:
            metadata.update(relativePath=self.relative_path.as_posix(),
                            originalDirectory=self.original_directory)
        if self.members:
            metadata['members'] = self.members
        return make_result(self.original, status, **metadata, **fields)


def _error(code, message, stage='validate'):
    return {'code': code, 'message': str(message), 'stage': stage, 'retryable': False}


def _expand_inputs(values, args, output_dir):
    expanded = []
    seen = set()

    def append(path, original, relative=None, directory=None):
        actual = path.expanduser().resolve()
        if actual in seen:
            return
        seen.add(actual)
        expanded.append(_Input(actual, original, relative_path=relative,
                               original_directory=directory))

    for value in values:
        path = Path(value).expanduser().resolve()
        if path.is_dir() and getattr(args, 'recursive', False):
            if getattr(args, 'to', None) and normalize_format(args.to) in {'zip', 'tar.gz'}:
                raise CommandError('ambiguous_input_mode',
                                   '目录打包请移除 --recursive，递归模式用于逐文件转换')
            for child in sorted(path.rglob('*'), key=lambda p: p.relative_to(path).as_posix()):
                if child.is_file() and not child.resolve().is_relative_to(output_dir):
                    append(child, str(child), child.relative_to(path), str(path))
        else:
            append(path, value)
    if not expanded:
        raise CommandError('invalid_input', '没有可转换的输入文件，请检查清单或递归目录')

    # The shared collapse helper assumes a single upload group.  Partition on
    # actual parent and group name before reusing it, retaining input order.
    pattern = re.compile(r'^(?P<base>.+)\.part\d+\.rar$', re.I)
    groups = {}
    for item in expanded:
        match = pattern.match(item.path.name)
        if match:
            groups.setdefault((item.path.parent, match.group('base').lower()), []).append(item)
    result = []
    handled = set()
    for item in expanded:
        match = pattern.match(item.path.name)
        if not match:
            result.append(item)
            continue
        key = item.path.parent, match.group('base').lower()
        if key in handled:
            continue
        handled.add(key)
        members = groups[key]
        try:
            collapsed = collapse_split_archive_inputs([
                BatchInput(member.path.name, 'rar', member.path) for member in members
            ])
            primary = next(member for member in members if member.path == collapsed[0].input_path)
        except RuntimeError as exc:
            primary = item
            primary.error = _error('invalid_input', exc)
        primary.members = [str(member.path) for member in members]
        result.append(primary)
    return result


def _preflight(item, source_format, args):
    override = normalize_format(source_format) if source_format else None
    item.source = override or ('folder' if item.path.is_dir() else infer_input_format(item.path.name))
    if item.error:
        return
    missing_members = [member for member in item.members if not Path(member).is_file()]
    if missing_members:
        item.error = _error('invalid_input', '分卷 RAR 成员不存在或不是文件 ' + '、'.join(missing_members))
        return
    if item.source == 'rar' and len(item.members) > 1 and dependency_status('rarfile')['status'] != 'ok':
        item.error = _error('missing_dependency', '分卷 RAR 需要 rarfile 及兼容的解压引擎；libarchive 回退不支持此输入', 'route')
        return
    if not item.path.exists() or not (item.path.is_file() or item.path.is_dir()):
        item.error = _error('invalid_input', f'输入路径不存在或不是普通文件 {item.path}')
    elif item.path.is_dir():
        if item.source != 'folder':
            item.error = _error('invalid_input', '目录输入的源格式应为 folder')
    elif not item.source or not targets_for_source(item.source):
        item.error = _error('invalid_input', '无法识别输入格式，请用 --from FORMAT 声明源格式')
    else:
        try:
            valid, detected = validate_declared_format(item.path, item.source)
            if not valid:
                item.error = _error('invalid_input',
                                    f'输入内容与声明格式 {item.source} 不匹配（检测为 {detected}），请检查文件或使用 --from FORMAT')
        except Exception as exc:
            item.error = _error('invalid_input', exc)
    if (not item.error and item.source in MEDIA_FORMATS
            and (getattr(args, 'audio_bitrate', None) is not None
                 or (getattr(args, 'audio_sample_rate', None) or 0) > 0)):
        if dependency_status('ffprobe')['status'] != 'ok':
            item.error = _error('missing_dependency', '检查显式音频参数需要 ffprobe', 'route')
            return
        try:
            media = _ffprobe(item.path)
        except Exception as exc:
            item.error = _error('invalid_input', f'无法检查输入音轨：{exc}')
        else:
            if not any(stream.get('codec_type') == 'audio' for stream in media.get('streams', [])):
                item.error = _error('incompatible_options', '输入媒体没有音轨，无法使用 --audio-bitrate 或 --audio-sample-rate', 'route')


def _options_error(args, source, target):
    if getattr(args, 'image_quality', None) is not None and not (source in IMAGE_FORMATS and target in IMAGE_FORMATS):
        return '--image-quality 仅适用于图片转换'
    if getattr(args, 'audio_bitrate', None) is not None and target not in {'mp3', 'm4a', 'aac', 'mp4', 'webm'}:
        return '--audio-bitrate 不适用于此转换路径'
    if getattr(args, 'audio_sample_rate', None) is not None and target not in {'mp3', 'm4a', 'aac', 'wav', 'flac', 'ogg', 'opus', 'mp4', 'webm'}:
        return '--audio-sample-rate 仅适用于音频或 MP4/WEBM 视频输出'
    if any(getattr(args, key, None) is not None for key in ('video_max_width', 'video_fps', 'video_crf', 'video_bitrate', 'hardware_acceleration')) and target not in {'mp4', 'webm'}:
        return '视频选项仅适用于 MP4 或 WEBM 视频输出'
    if getattr(args, 'hardware_acceleration', None) == 'videotoolbox' and target != 'mp4':
        return '--hardware-acceleration videotoolbox 仅适用于 MP4 视频输出'
    if target == 'mp4' and getattr(args, 'video_crf', None) is not None:
        if getattr(args, 'hardware_acceleration', None) == 'videotoolbox':
            return '--video-crf 不适用于 VideoToolbox 编码，请使用 --video-bitrate'
        if (getattr(args, 'video_bitrate', None) or 0) > 0:
            return 'MP4 输出不能同时使用正数 --video-bitrate 和 --video-crf，请选择一种质量控制方式'
    if getattr(args, 'hardware_acceleration', None) == 'videotoolbox':
        hardware = dependency_status('videotoolbox')
        if hardware['status'] != 'ok':
            return hardware['detail']
    if getattr(args, 'password_file', None) and source not in {'zip', 'rar'}:
        return '--password-file 仅适用于 ZIP 或 RAR 输入'
    if getattr(args, 'password_file', None) and source == 'rar' and dependency_status('rarfile')['status'] != 'ok':
        return 'RAR 密码选项需要 rarfile；libarchive 回退不支持加密 RAR'
    return None


def _candidates(items, args):
    sources = list(dict.fromkeys(item.source for item in items if not item.error))
    combined = {}
    for source in sources:
        seen = set()
        for capability in targets_for_source(source):
            target = normalize_format(capability.target)
            if target in seen:
                continue
            seen.add(target)
            info = capability_info(capability)
            option_error = _options_error(args, source, target)
            reason = option_error or (
                '建议使用外部工具 ' + '、'.join(info.get('vendors') or []) if info['level'] == 'vendor'
                else '缺少依赖 ' + '、'.join(info['missingDependencies']) if info['missingDependencies']
                else None)
            route = {**info, 'target': target, 'available': bool(info['available'] and not option_error),
                     'unavailableReason': reason}
            if target not in combined:
                combined[target] = {**route, 'sourceFormats': [], 'routes': []}
            combined[target]['sourceFormats'].append(source)
            combined[target]['routes'].append(route)
    for candidate in combined.values():
        candidate['common'] = len(candidate['sourceFormats']) == len(sources)
        candidate['available'] = candidate['common'] and all(route['available'] for route in candidate['routes'])
        candidate['missingDependencies'] = list(dict.fromkeys(
            name for route in candidate['routes'] for name in route['missingDependencies']))
        candidate['level'] = max((route['level'] for route in candidate['routes']),
                                 key=lambda level: {'stable': 0, 'basic': 1, 'vendor': 2}[level])
        reasons = [route['unavailableReason'] for route in candidate['routes'] if route['unavailableReason']]
        if not candidate['common']:
            reasons.append('并非所有输入均支持此目标，请拆分批次或显式指定 --to')
        candidate['unavailableReason'] = '，'.join(dict.fromkeys(reasons)) or None
    return sorted(combined.values(), key=lambda info: (
        not info['available'], {'stable': 0, 'basic': 1, 'vendor': 2}[info['level']]))


@contextmanager
def _selection_terminal(args):
    terminal = None
    owned = False
    if not getattr(args, 'json', False) and sys.stderr.isatty():
        if getattr(args, 'input_file', None) != '-' and sys.stdin.isatty():
            terminal = sys.stdin
        else:
            try:
                terminal = open('CONIN$' if os.name == 'nt' else '/dev/tty', 'r', encoding='utf-8')
                owned = True
            except OSError:
                pass
    try:
        yield terminal
    finally:
        if owned:
            terminal.close()


def _choose_target(items, args, output_dir):
    rows = [item.result('failed' if item.error else 'not_started', error=item.error) for item in items]
    if any(item.error for item in items):
        return None, (make_envelope('convert', rows), 1)
    candidates = _candidates(items, args)
    with _selection_terminal(args) as terminal:
        if terminal is None:
            raise CommandError('target_required',
                               '请指定目标格式，例如 sd convert INPUT --to json，可选目标见 candidates',
                               results=rows, candidates=candidates)
        available = [candidate for candidate in candidates if candidate['available']]
        print(f'输入数量    {len(items)}\n识别类型    {", ".join(dict.fromkeys(item.source.upper() for item in items))}\n'
              f'输出目录    {output_dir}\n重名规则    {getattr(args, "naming", None) or "append"}\n\n可转换为', file=sys.stderr)
        for index, candidate in enumerate(available, start=1):
            notes = candidate.get('notes') or ''
            if any(route['source'] == 'gif' and route['target'] == 'png' for route in candidate['routes']):
                notes += '，输出为帧目录'
            print(f'  {index}  {candidate["target"].upper()}  {candidate["description"]} {notes}', file=sys.stderr)
        for candidate in candidates:
            if not candidate['available']:
                print(f'  -  {candidate["target"].upper()}  {candidate["unavailableReason"]}', file=sys.stderr)
        if not available:
            if len({item.source for item in items}) > 1:
                raise CommandError('no_common_target', '共同可用目标为空，请拆分批次或显式指定 --to',
                                   results=rows, candidates=candidates)
            raise CommandError('no_available_target', '当前没有可执行路径，请安装所需引擎或使用推荐工具',
                               exit_code=1, results=rows, candidates=candidates)
        while True:
            print('输入编号或格式名，q 取消 > ', end='', file=sys.stderr, flush=True)
            value = terminal.readline()
            if not value or value.strip().lower() == 'q':
                raise KeyboardInterrupt
            choice = value.strip()
            if choice.isdigit() and 1 <= int(choice) <= len(available):
                return available[int(choice) - 1]['target'], None
            target = normalize_format(choice)
            if any(candidate['target'] == target for candidate in available):
                return target, None
            print('无效选择，请输入可用编号或格式名。', file=sys.stderr)


def _output_target(item, target, output_dir, naming, reserved=()):
    directory = output_dir / item.relative_path.parent if item.relative_path is not None else output_dir
    output_format = 'folder' if item.source == 'gif' and target == 'png' else target
    candidate = build_output_path(item.path.name, directory, output_format, naming_strategy=naming)
    if candidate not in reserved or naming in {'overwrite', 'skip'}:
        return candidate
    stem = item.path.name[:-7] if item.path.name.endswith('.tar.gz') else item.path.stem
    suffix = '' if output_format == 'folder' else f'.{output_format}'
    if naming == 'append':
        stem += '_converted'
    elif naming == 'timestamp':
        # Preserve the timestamp selected by the core naming helper.
        stem = candidate.name[:-len(suffix)] if suffix else candidate.name
    index = 2
    while True:
        candidate = directory / f'{stem}_{index}{suffix}'
        if not candidate.exists() and candidate not in reserved:
            return candidate
        index += 1


def _same_path(first, second):
    if first.resolve() == second.resolve():
        return True
    try:
        return first.samefile(second)
    except OSError:
        return False


def _input_output_conflict(destination, protected_paths, *, overwrite):
    actual_destination = destination.resolve()
    for source in protected_paths:
        actual_source = source.resolve()
        if _same_path(destination, source) or actual_source.is_relative_to(actual_destination):
            return True
        if overwrite and source.is_dir() and destination.exists() and actual_destination.is_relative_to(actual_source):
            return True
    return False


def _publish(source, destination, *, overwrite):
    """Copy across file systems, then atomically publish a complete artifact."""
    prepare_output_directory(destination.parent)
    partial = partial_output_path(destination, token=uuid4().hex)
    backup = None
    try:
        if source.is_dir():
            shutil.copytree(source, partial)
        else:
            shutil.copy2(source, partial)
        with defer_sigint() as cancellation:
            try:
                if not overwrite:
                    publish_no_replace(partial, destination)
                else:
                    # A directory cannot atomically replace a populated
                    # directory. Preserve it until replacement is ready.
                    if destination.exists() and (destination.is_dir() or source.is_dir()):
                        backup = partial_output_path(destination, token=uuid4().hex)
                        destination.replace(backup)
                    partial.replace(destination)
            except BaseException:
                if backup is not None and backup.exists():
                    backup.replace(destination)
                raise
            finally:
                cleanup_partial(partial)
                if backup is not None:
                    cleanup_partial(backup)
        return cancellation['interrupted']
    finally:
        # Copying remains interruptible, before the publication critical section.
        cleanup_partial(partial)


def _convert_one(item, args, target, output_dir, archive_options, protected_paths, reserved):
    if item.error:
        return item.result('failed', target, error=item.error)
    capability = find_capability(item.source, target)
    if capability is None:
        return item.result('failed', target, error=_error('unsupported_conversion',
                           f'暂不支持 {item.source.upper()} → {target.upper()} 转换路径', 'route'))
    info = capability_info(capability)
    if info['level'] == 'vendor' and not getattr(args, 'dry_run', False):
        return item.result('failed', target, error=_error('vendor_required', '此路径需要外部专业工具', 'route'),
                           vendorRecommendations=info.get('vendors') or [])
    option_error = _options_error(args, item.source, target)
    if option_error:
        return item.result('failed', target, error=_error('incompatible_options', option_error, 'route'))
    naming = getattr(args, 'naming', None) or 'append'
    skip_existing = False
    try:
        destination = _output_target(item, target, output_dir, naming, reserved)
    except FileExistsError:
        destination = _output_target(item, target, output_dir, 'overwrite')
        skip_existing = True
    if _input_output_conflict(destination, protected_paths, overwrite=naming == 'overwrite'):
        return item.result('failed', target, error=_error('input_output_conflict', '输出路径与输入相同，不能覆盖源文件', 'output'))
    if not destination.parent.resolve().is_relative_to(output_dir):
        return item.result('failed', target, error=_error('invalid_output', '输出目录中的链接指向指定输出目录之外', 'output'))
    if skip_existing or (naming == 'skip' and destination in reserved):
        return item.result('skipped', target, outputs=[{'path': str(destination), 'kind': 'directory' if destination.is_dir() else 'file'}])
    if not info['available'] and not getattr(args, 'dry_run', False):
        return item.result('failed', target, error=_error('missing_dependency',
                           '缺少依赖 ' + '、'.join(info['missingDependencies']), 'route'))
    output_kind = 'directory' if target == 'folder' or (item.source == 'gif' and target == 'png') else 'file'
    plan = {'capability': info, 'outputs': [{'path': str(destination), 'kind': output_kind}],
            'executable': info['available'],
            'timeoutSeconds': getattr(args, 'timeout', None) or 120}
    if getattr(args, 'dry_run', False):
        reserved.add(destination)
        return item.result('success', target, planned=True, plan=plan,
                           vendorRecommendations=info.get('vendors') or [])
    media_options = {output_key: getattr(args, key) for key, output_key in (
        ('audio_bitrate', 'audioBitrateKbps'), ('audio_sample_rate', 'audioSampleRate'),
        ('video_max_width', 'videoMaxWidth'), ('video_fps', 'videoFrameRate'),
        ('video_crf', 'videoCrf'), ('video_bitrate', 'videoBitrateKbps'),
        ('hardware_acceleration', 'hardwareAcceleration')) if getattr(args, key, None) is not None}
    if not getattr(args, 'quiet', False):
        print(f'正在转换 {item.path.name} {item.source.upper()} → {target.upper()} ...', file=sys.stderr)
    # The parent owns this directory, so hard termination of the converter
    # cannot leave untracked output or partially published user files behind.
    with tempfile.TemporaryDirectory(prefix='streamdock-cli-convert-') as workspace:
        result = convert_file_with_timeout(
            item.path, item.path.name, item.source, target, Path(workspace),
            timeout_seconds=getattr(args, 'timeout', None) or 120, naming_strategy='append',
            image_quality=getattr(args, 'image_quality', None),
            media_options=media_options or None, archive_options=archive_options)
        if not result.success:
            error = classify_exception(RuntimeError(result.error or '转换失败'))
            return item.result('failed', target, error=error, logs=result.logs,
                               vendorRecommendations=result.vendor_recommendations)
        if not result.validation or not result.validation.get('valid'):
            return item.result('failed', target, error=_error('invalid_output', '转换产物未通过校验', 'validate'))
        produced = Path(result.output_path) if result.output_path else None
        if produced is None or not produced.resolve().is_relative_to(Path(workspace).resolve()) or not produced.exists():
            return item.result('failed', target, error=_error('invalid_output', '转换器未生成工作目录内的有效产物', 'validate'))
        # Publication itself detects collisions, including names created while
        # copying the complete artifact into the output directory.
        occupied = set(reserved)
        while True:
            if _input_output_conflict(destination, protected_paths, overwrite=naming == 'overwrite'):
                return item.result('failed', target, error=_error('input_output_conflict', '输出路径与输入相同，不能覆盖源文件', 'output'))
            if not destination.parent.resolve().is_relative_to(output_dir):
                return item.result('failed', target, error=_error('invalid_output', '输出目录中的链接指向指定输出目录之外', 'output'))
            try:
                interrupted = _publish(produced, destination, overwrite=naming == 'overwrite')
                break
            except FileExistsError:
                if naming == 'overwrite':
                    raise
                if naming == 'skip':
                    return item.result('skipped', target,
                                       outputs=[{'path': str(destination), 'kind': 'directory' if destination.is_dir() else 'file'}])
                occupied.add(destination)
                destination = _output_target(item, target, output_dir, naming, occupied)
        cancellation_error = {'error': _error('cancelled', '用户取消操作', 'execute')} if interrupted else {}
        return item.result('cancelled' if interrupted else 'success', target,
                           outputs=[{'path': str(destination), 'kind': 'directory' if produced.is_dir() else 'file'}],
                           engine=info['engine'], validation=result.validation, logs=result.logs,
                           vendorRecommendations=result.vendor_recommendations, **cancellation_error)


def run(args):
    """Run one serial conversion batch and return its final public envelope."""
    target = normalize_format(args.to) if getattr(args, 'to', None) is not None else None
    if target is not None and target not in {normalize_format(cap.target) for cap in list_capabilities()}:
        raise CommandError('invalid_target', f'未知目标格式 {target}')
    values = collect_inputs(getattr(args, 'inputs', None) or [], getattr(args, 'input_file', None), paths=True)
    output_dir = Path(getattr(args, 'output', None) or './streamdock-output').expanduser().resolve()
    items = _expand_inputs(values, args, output_dir)
    protected_paths = [item.path for item in items]
    protected_paths.extend(Path(member) for item in items for member in item.members)
    reserved = set()
    for item in items:
        _preflight(item, getattr(args, 'source_format', None), args)
    results = []
    try:
        if target is None:
            target, early_result = _choose_target(items, args, output_dir)
            if early_result:
                return early_result
        archive_options = None
        if getattr(args, 'password_file', None):
            try:
                password = Path(args.password_file).read_text(encoding='utf-8').rstrip('\r\n')
            except (OSError, UnicodeError) as exc:
                raise CommandError('invalid_input', f'无法读取密码文件 {exc}') from exc
            archive_options = {'password': password}
        for item in items:
            try:
                result = _convert_one(item, args, target, output_dir, archive_options, protected_paths, reserved)
            except Exception as exc:
                result = item.result('failed', target, error=classify_exception(exc))
            results.append(result)
            if result['status'] == 'cancelled' or (result['status'] == 'failed' and getattr(args, 'fail_fast', False)):
                break
    except KeyboardInterrupt:
        if len(results) < len(items):
            results.append(items[len(results)].result('cancelled', target,
                           error=_error('cancelled', '用户取消操作', 'execute')))
        results.extend(item.result('not_started', target) for item in items[len(results):])
        return make_envelope('convert', results), 130
    results.extend(item.result('not_started', target) for item in items[len(results):])
    exit_code = (130 if any(row['status'] == 'cancelled' for row in results)
                 else 1 if any(row['status'] == 'failed' for row in results) else 0)
    return make_envelope('convert', results), exit_code
