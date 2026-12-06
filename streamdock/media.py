"""Synchronous CLI adaptation of the shared media pipeline."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import sys
import tempfile

from streamdock.common import CommandError, classify_exception, collect_inputs, make_envelope, make_result
from streamdock.publication import defer_sigint, publish_no_replace


_CHECKPOINT = '.completed-media.json'
_PUBLICATION = '.publication.json'


def _write_json(path, data):
    pending = path.with_suffix('.tmp')
    pending.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    pending.replace(path)


def run_worker(function, args=(), *, timeout_seconds, on_progress=None):
    from streamdock.processes import run_worker as execute
    return execute(function, args, timeout_seconds=timeout_seconds, on_progress=on_progress)


def _public_stream(stream):
    from fetchers.stream_identity import stream_id
    if stream is None:
        return None
    return {'id': stream_id(stream), 'type': stream.stream_type, 'container': stream.container,
            'codec': stream.codec, 'width': stream.width, 'height': stream.height,
            'bitrate': stream.bitrate, 'sizeBytes': stream.filesize, 'quality': stream.quality_label,
            'verification': {'status': 'unverified'}}


def _public_media(fetched, *, authorized=False):
    return {'platform': fetched.platform, 'title': fetched.title, 'author': fetched.author,
            'mediaKind': fetched.content_type,
            'scopeWarning': fetched.metadata.get('scope_warning'),
            'streams': {'video': [_public_stream(stream) for stream in fetched.video_streams],
                        'audio': [_public_stream(stream) for stream in fetched.audio_streams]},
            'selectedStreams': {'video': _public_stream(fetched.preferred_video),
                                'audio': _public_stream(fetched.preferred_audio)},
            'imageCount': len(fetched.image_assets),
            'subtitleTracks': [{'language': track.language, 'label': track.label,
                                'format': track.format, 'source': track.source}
                               for track in fetched.subtitle_tracks],
            'authorization': {'platform': fetched.platform, 'configured': authorized},
            'validation': {'valid': None, 'status': 'unverified',
                           'source': fetched.metadata.get('capture_strategy')}}


def _output_type(fetched, requested, selection):
    from fetchers.exporters import OUTPUT_FORMATS
    kind = fetched.content_type
    output_type = {'video': 'mp4', 'audio': 'm4a', 'images': 'zip'}.get(kind) if requested == 'auto' else requested
    if (not output_type or (kind == 'images' and output_type != 'zip')
            or (kind != 'images' and output_type == 'zip')
            or (kind != 'video' and selection)
            or (kind == 'audio' and OUTPUT_FORMATS[output_type].kind == 'video')):
        raise CommandError('media_type_mismatch', '请求的输出格式或视频选流参数不适用于该媒体类型。',
                           exit_code=1, stage='selection')
    return output_type


def _export_fields(core, public, output_type):
    assets = core.get('assets') or {'cover': None, 'subtitles': [], 'subtitleDetails': []}
    outputs = [{'path': core['output_file'], 'kind': 'file'}]
    images = assets.get('images') or []
    if images:
        outputs.append({'path': str(Path(images[0]).parent), 'kind': 'directory'})
    if assets.get('cover'):
        outputs.append({'path': assets['cover'], 'kind': 'file', 'assetKind': 'cover'})
    outputs.extend({'path': path, 'kind': 'file', 'assetKind': 'subtitle'} for path in assets.get('subtitles') or [])
    return {**public, 'targetFormat': output_type, 'outputs': outputs,
            'validation': core['validation'], 'assets': assets,
            'warnings': core.get('warnings', []), 'subtitleStrategy': core.get('subtitle_strategy'),
            'subtitlePending': core.get('subtitle_pending', False)}


@contextmanager
def _temporary_root(directory):
    """Keep library and child-process scratch files inside the owned workspace."""
    previous_root = tempfile.tempdir
    previous_env = {name: os.environ.get(name) for name in ('TMPDIR', 'TEMP', 'TMP')}
    try:
        tempfile.tempdir = directory
        os.environ.update({name: directory for name in previous_env})
        yield
    finally:
        tempfile.tempdir = previous_root
        for name, value in previous_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _media_worker(input_value, action, options, staging_dir, scratch_dir=None, *, progress):
    from fetchers import pipeline
    from fetchers.auth_context import PLATFORM_DOMAINS, AuthProfile, parse_cookie_file, use_auth
    from fetchers.link_normalization import normalize_share_url
    from fetchers.models import ExportRequest
    def report(value, stage):
        progress({'percent': value, 'stage': stage})

    raw_link = normalize_share_url(input_value)
    adapter = pipeline.detect_platform_adapter(raw_link)
    profile = None
    if options.get('cookies') is not None:
        if adapter.platform_name not in PLATFORM_DOMAINS:
            supported = '、'.join(PLATFORM_DOMAINS)
            raise CommandError('unsupported_cookie_platform',
                               f'平台 {adapter.platform_name} 暂不支持 --cookies-file。支持的平台：{supported}。',
                               exit_code=1, stage='auth')
        try:
            cookie, scopes = parse_cookie_file(adapter.platform_name, options['cookies'], with_scopes=True)
        except ValueError as exc:
            raise CommandError('invalid_cookie_file', str(exc), exit_code=1, stage='auth') from exc
        profile = AuthProfile(adapter.platform_name, 'cli', 1, cookie,
                              datetime.now(timezone.utc).isoformat(), cookie_scopes=tuple(scopes))
    with _temporary_root(scratch_dir or staging_dir), use_auth(profile):
        report(8, '正在识别平台资源')
        fetched = pipeline.probe_media(raw_link, adapter=adapter)
        report(15, '资源识别完成')
        public = _public_media(fetched, authorized=profile is not None)
        if action == 'probe':
            return public
        selection_value = options.get('stream') or options.get('quality')
        output_type = _output_type(fetched, options['format'], selection_value)
        if output_type != 'zip':
            if options.get('quality') and not any(stream.quality_label == options['quality'] for stream in fetched.video_streams):
                raise CommandError('stream_unavailable', '找不到该平台清晰度标签，请重新探测可用媒体流。',
                                   exit_code=1, stage='selection')
            try:
                selection = pipeline.resolve_media_selection(fetched, output_type=output_type,
                                                            video_quality=selection_value)
            except ValueError as exc:
                raise CommandError('stream_unavailable', '所选视频流或清晰度已失效，请重新探测可用媒体流。',
                                   exit_code=1, stage='selection') from exc
            from fetchers.exporters import is_video_output
            public['selectedStreams'] = {
                'video': _public_stream(selection.video_stream) if is_video_output(output_type) else None,
                'audio': _public_stream(selection.audio_stream or selection.video_stream),
            }
        def checkpoint(core):
            payload = _export_fields(core, public, output_type)
            _write_json(Path(staging_dir) / _CHECKPOINT, payload)
        core = pipeline.export_resolved_media(
            fetched, export_request=ExportRequest(staging_dir, output_type), adapter=adapter,
            normalized_link=fetched.source_url, video_quality=selection_value, progress_callback=report,
            save_assets=options['save_assets'], subtitle_strategy=options['subtitle_strategy'],
            defer_generated_subtitles=False, on_media_committed=checkpoint, temporary_directory=staging_dir)
        data = _export_fields(core, public, output_type)
        checkpoint(core)
        return data


def _remap_paths(value, replacements):
    if isinstance(value, dict):
        return {key: _remap_paths(item, replacements) for key, item in value.items()}
    if isinstance(value, list):
        return [_remap_paths(item, replacements) for item in value]
    if isinstance(value, str):
        for original, target in replacements.items():
            if value == original or value.startswith((original + '/', original + '\\')):
                return target + value[len(original):]
    return value


def _publish(data, staging_dir, output_dir):
    """Publish only complete products named by the verified worker result."""
    staging = Path(staging_dir).resolve()
    journal_path = staging / _PUBLICATION
    journal = json.loads(journal_path.read_text(encoding='utf-8')) if journal_path.exists() else {}
    roots = []
    for output in data.get('outputs', []):
        path = Path(output['path']).resolve()
        try:
            relative = path.relative_to(staging)
        except ValueError as exc:
            raise RuntimeError('媒体产物不在当前暂存目录中') from exc
        if not relative.parts:
            raise RuntimeError('已验证的媒体产物不存在')
        root = staging / relative.parts[0]
        published = journal.get(str(root))
        existing = Path(published) / path.relative_to(root) if published and not root.exists() else path
        if not existing.exists():
            raise RuntimeError('已验证的媒体产物不存在')
        if root not in roots:
            roots.append(root)
    output = Path(output_dir).expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    replacements = {}
    for source in roots:
        if not source.exists():
            replacements[str(source)] = journal[str(source)]
            continue
        directory = source.is_dir()
        index = 1
        while True:
            name = (source.name if index == 1 else
                    f'{source.name}_{index}' if directory else f'{source.stem}_{index}{source.suffix}')
            destination = output / name
            # Save intent before moving: a cancellation immediately after the
            # move can then recover this item even before Python records it.
            journal[str(source)] = str(destination)
            cancellation = {}
            try:
                with defer_sigint() as cancellation:
                    _write_json(journal_path, journal)
                    publish_no_replace(source, destination)
            except FileExistsError:
                index += 1
            else:
                break
            finally:
                if cancellation.get('interrupted'):
                    raise KeyboardInterrupt
        replacements[str(source)] = str(destination)
    return _remap_paths(data, replacements)


def _options(args):
    from fetchers.exporters import OUTPUT_FORMATS
    output_format = (getattr(args, 'format', None) or 'auto').lower()
    stream = getattr(args, 'stream', None)
    quality = getattr(args, 'quality', None)
    subtitle_strategy = getattr(args, 'subtitle_strategy', None)
    if output_format not in {'auto', 'zip', *OUTPUT_FORMATS}:
        raise CommandError('invalid_format', '不支持该媒体输出格式。')
    if stream and quality:
        raise CommandError('conflicting_options', '--stream 与 --quality 不能同时使用。')
    if stream and not stream.startswith('sid:'):
        raise CommandError('invalid_stream', '--stream 必须使用 probe 返回的 sid: 流标识。')
    if (stream or quality) and output_format in OUTPUT_FORMATS and OUTPUT_FORMATS[output_format].kind == 'audio':
        raise CommandError('invalid_selection', '音频输出不能使用 --stream 或 --quality。')
    strategy = subtitle_strategy or 'native'
    if strategy not in {'native', 'native-asr', 'native-asr-ocr', 'ocr'}:
        raise CommandError('invalid_subtitle_strategy', '不支持该字幕策略。')
    timeout = args.timeout if args.timeout is not None else (90 if args.media_action == 'probe' else 1200)
    if not math.isfinite(timeout) or timeout <= 0 or (args.media_action == 'probe' and timeout > 180):
        raise CommandError('invalid_timeout', '超时预算必须大于 0，probe 最多为 180 秒。')
    cookies = None
    if args.cookies_file:
        try:
            cookie_path = Path(args.cookies_file).expanduser()
            with cookie_path.open('rb') as source:
                cookies = source.read(32 * 1024 + 1)
        except OSError as exc:
            raise CommandError('cookie_file_unreadable', '无法读取 Cookie 文件。', stage='auth') from exc
    return {'format': output_format, 'stream': stream, 'quality': quality,
            'save_assets': bool(getattr(args, 'save_assets', False) or subtitle_strategy), 'subtitle_strategy': strategy,
            'cookies': cookies}, timeout


def _recover_completed(staging_dir, output_dir):
    path = Path(staging_dir) / _CHECKPOINT
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding='utf-8'))
    data = _publish(data, staging_dir, output_dir)
    data['warnings'].append({'code': 'assets_interrupted',
                             'message': '媒体已完成校验，后续附件处理未完成。',
                             'stage': 'assets', 'assetKind': 'subtitle'})
    return data


def run(args):
    options, timeout = _options(args)
    inputs = collect_inputs(args.inputs, args.input_file)
    action = args.media_action
    results = []
    exit_code = 0
    for index, input_value in enumerate(inputs):
        cancelled = False
        try:
            # Staging beside final files keeps publication on the same filesystem.
            staging_parent = None
            if action == 'download':
                from fetchers.pipeline import ensure_output_dir
                staging_parent = ensure_output_dir(args.output)
            with ExitStack() as temporary:
                staging_dir = temporary.enter_context(tempfile.TemporaryDirectory(
                    prefix='.streamdock-media-', dir=staging_parent))
                # Chromium creates a Unix socket under TMPDIR. Keep engine
                # scratch paths short even when the chosen output is deep.
                # Both directories belong to the parent and survive until the
                # worker process tree has stopped, including cancellation.
                scratch_parent = '/tmp' if os.name == 'posix' and Path('/tmp').is_dir() else None
                scratch_dir = temporary.enter_context(tempfile.TemporaryDirectory(
                    prefix='sd-', dir=scratch_parent))
                try:
                    def progress(data):
                        if not args.quiet:
                            value, stage = data.get('percent'), data.get('stage', '')
                            prefix = '' if value is None else f'{value:g}% '
                            print(prefix + str(stage), file=sys.stderr)
                    data = run_worker(_media_worker, (input_value, action, options, staging_dir, scratch_dir),
                                      timeout_seconds=timeout, on_progress=progress)
                    if action == 'download':
                        data = _publish(data, staging_dir, args.output)
                    result = make_result(input_value, 'success', **data)
                except (Exception, KeyboardInterrupt) as exc:
                    cancelled = isinstance(exc, KeyboardInterrupt)
                    data = _recover_completed(staging_dir, args.output) if action == 'download' else {}
                    error = ({'code': 'task_cancelled', 'message': '媒体任务已取消', 'stage': 'execute', 'retryable': True}
                             if cancelled else classify_exception(exc))
                    result = make_result(input_value, 'cancelled' if cancelled else 'failed', error=error, **data)
        except (Exception, KeyboardInterrupt) as exc:
            cancelled = isinstance(exc, KeyboardInterrupt)
            error = ({'code': 'task_cancelled', 'message': '媒体任务已取消', 'stage': 'execute', 'retryable': True}
                     if cancelled else classify_exception(exc))
            result = make_result(input_value, 'cancelled' if cancelled else 'failed', error=error)
        results.append(result)
        if result['status'] != 'success':
            exit_code = 130 if cancelled else 1
            if cancelled or args.fail_fast:
                results.extend(make_result(value, 'not_started') for value in inputs[index + 1:])
                break
    return make_envelope('media.' + action, results), exit_code
