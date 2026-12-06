from __future__ import annotations

from pathlib import Path
import sys


class CommandError(Exception):
    def __init__(self, code, message, *, exit_code=2, stage='arguments', results=None, candidates=None):
        super().__init__(message)
        self.code = code
        self.exit_code = exit_code
        self.stage = stage
        self.results = results or []
        self.candidates = candidates

    def __reduce__(self):
        return type(self), (self.code, str(self)), self.__dict__


def make_result(input_value, status, **fields):
    return {'input': str(input_value), 'status': status, 'outputs': [], 'validation': None,
            'warnings': [], 'error': None, **fields}


def make_envelope(command, results, **extra):
    summary = {'total': len(results), 'succeeded': 0, 'skipped': 0, 'failed': 0,
               'cancelled': 0, 'notStarted': 0}
    keys = {'success': 'succeeded', 'skipped': 'skipped', 'failed': 'failed',
            'cancelled': 'cancelled', 'not_started': 'notStarted'}
    for result in results:
        summary[keys[result['status']]] += 1
    success = not (summary['failed'] or summary['cancelled'] or summary['notStarted'] or extra.get('error'))
    return {'schemaVersion': 1, 'command': command, 'success': success,
            'summary': summary, 'results': results, **extra}


def classify_exception(exc, stage='execute'):
    from error_catalog import _last_error_line, classify_probe_exception
    if isinstance(exc, CommandError):
        return {'code': exc.code, 'message': _last_error_line(str(exc), '操作失败'),
                'stage': exc.stage, 'retryable': False}
    if isinstance(exc, TimeoutError):
        return {'code': 'operation_timeout', 'message': _last_error_line(str(exc), '操作超时'),
                'stage': stage, 'retryable': True}
    info = classify_probe_exception(exc)
    result = {'code': info['code'], 'message': info['message'], 'stage': info.get('stage', stage),
              'retryable': info.get('retryable', False)}
    for field in ('causes', 'retryAfter'):
        if field in info:
            result[field] = info[field]
    return result


def collect_inputs(values, input_file, *, paths=False):
    inputs = [(str(value), Path.cwd()) for value in values]
    if input_file:
        try:
            if str(input_file) == '-':
                text = sys.stdin.read()
                base = Path.cwd()
            else:
                manifest = Path(input_file).expanduser().resolve()
                text = manifest.read_text(encoding='utf-8-sig')
                base = manifest.parent
        except (OSError, UnicodeError) as exc:
            raise CommandError('input_list_unreadable', f'无法读取输入清单 {input_file}，{exc}') from exc
        inputs.extend((line.strip(), base) for line in text.splitlines() if line.strip())
    if not inputs:
        raise CommandError('input_required', '请提供输入路径、链接或 --input-file。')
    if paths:
        return [str((base / Path(value).expanduser()).absolute()) for value, base in inputs]
    return [value for value, _ in inputs]
