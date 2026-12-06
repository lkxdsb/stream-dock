"""Bounded yt-dlp trust recovery and one transient metadata retry."""

from __future__ import annotations

import re
import subprocess
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from math import ceil

from fetchers.errors import MediaProbeError
from runtime_checks import augmented_path, network_subprocess_environment


_HTTP_STATUS = re.compile(r'\bHTTP(?:\s+Error)?\s*[:=]?\s*([45]\d{2})\b|\b([45]\d{2})\s+(?:Client|Server)\s+Error\b', re.I)
_CONNECT_FAILURE = re.compile(r'\btunnel connection (?:failed|rejected)|\bCONNECT[ -]+tunnel\b[^\n]{0,100}(?:fail|reject|denied)', re.I)
_CERTIFICATE_FAILURE = re.compile(r'certificate_verify_failed|certificate verif(?:y|ication) failed|\berr_cert_', re.I)
_SIZE_FAILURE = re.compile(r'larger than max-filesize|maximum file size exceeded|download size exceeded', re.I)
_TRANSIENT_HTTP = {'HTTP 502', 'HTTP 503', 'HTTP 504'}


def _safe_diagnostic(raw: str | bytes | None) -> str:
    if isinstance(raw, bytes):
        raw = raw.decode('utf-8', errors='replace')
    text = str(raw or '')
    text = re.sub(r'\b[a-z][a-z0-9+.-]*://[^\s\'"<>]+', '[url]', text, flags=re.I)
    text = re.sub(r'(?im)\b(?:cookie|authorization|proxy-authorization)\s*:[^\r\n]*', '[credential]', text)
    text = re.sub(r'(?i)\b(?:SESSDATA|bili_jct|sessionid|cookie|token|access_token|refresh_token|xsec_token|api_key|password)=[^\s;]+', '[credential]', text)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return 'yt-dlp returned no diagnostic'
    errors = [line for line in lines if re.search(r'\berror\s*:', line, flags=re.I)]
    meaningful = [line for line in lines if not line.lower().startswith(('warning:', 'retry-after:'))
                  and line != '[credential]']
    primary = (errors or meaningful or lines)[-1]
    if len(primary) > 320:
        return primary[:80] + ' … ' + primary[-237:]
    context = [line for line in reversed(lines[-8:]) if line != primary]
    return ' | '.join([primary, *context])[:320]


def _retry_after_seconds(raw: str) -> int | None:
    """Preserve an explicit SDK diagnostic header; never invent a server delay."""
    values = re.findall(r'^\s*Retry-After\s*:\s*([^\r\n]+)', raw, flags=re.I | re.M)
    if not values:
        return None
    value = values[-1].strip()
    if value.isascii() and value.isdigit():
        return min(int(value.lstrip('0')[:6] or '0'), 86400)
    try:
        target = parsedate_to_datetime(value)
        if target.tzinfo is None:
            target = target.replace(tzinfo=timezone.utc)
        return max(0, min(ceil((target - datetime.now(timezone.utc)).total_seconds()), 86400))
    except (TypeError, ValueError, OverflowError):
        return None


def _failure_kind(raw: str, phase: str) -> tuple[str, str, str]:
    # The last explicit error in this execution wins; earlier attempts are causes.
    for line in reversed(raw.splitlines()):
        lowered = line.lower()
        if _CONNECT_FAILURE.search(line):
            return 'proxy_connect_rejected', f'{phase}_proxy_connect', 'CONNECT proxy tunnel rejected'
        status = _HTTP_STATUS.search(line)
        http_code = int(status.group(1) or status.group(2)) if status else None
        if http_code is not None and http_code < 500:
            mapped = {
                401: 'authentication_required', 403: 'upstream_access_rejected',
                404: 'content_unavailable', 412: 'upstream_access_rejected', 429: 'rate_limited',
            }.get(http_code, 'network_unavailable')
            return mapped, f'{phase}_http', f'HTTP {http_code}'
        # An explicit access gate must not become a transient retry just because
        # the same error line also mentions a 5xx response.
        if any(marker in lowered for marker in ('captcha', 'verification required', 'challenge required')):
            return 'verification_required', f'{phase}_verification', 'interactive verification required'
        if any(marker in lowered for marker in ('login required', 'requiring login', 'log in', 'log into', 'sign in', 'unauthorized', 'not logged in')):
            return 'authentication_required', f'{phase}_auth', 'platform authentication required'
        if any(marker in lowered for marker in ('permission denied', 'do not have permission', 'members only', 'membership required', 'private video', 'account is private')):
            return 'content_entitlement_required', f'{phase}_auth', 'content permission required'
        if any(marker in lowered for marker in ('too many requests', 'rate limit exceeded')):
            return 'rate_limited', f'{phase}_http', 'platform rate limit reached'
        if 'ip address is blocked' in lowered:
            return 'upstream_access_rejected', f'{phase}_http', 'platform access rejected'
        if http_code is not None:
            return 'network_unavailable', f'{phase}_http', f'HTTP {http_code}'
        if _CERTIFICATE_FAILURE.search(line):
            return 'tls_certificate_error', f'{phase}_tls', 'TLS certificate verification failed'
        if _SIZE_FAILURE.search(line):
            return 'download_size_exceeded', 'download_budget', 'download size budget exceeded'
        if any(marker in lowered for marker in ('no module named yt_dlp', 'no such option', 'unrecognized arguments')) or (
            'compat-options' in lowered and any(marker in lowered for marker in ('wrong', 'invalid', 'unsupported'))
        ):
            return 'dependency_unavailable', f'{phase}_dependency', 'yt-dlp dependency does not support this operation'
        if 'timed out' in lowered or 'timeout' in lowered:
            return 'network_timeout', f'{phase}_network', 'network request timed out'
        if any(marker in lowered for marker in ('ssl', 'connection', 'network', 'name resolution', 'unable to resolve', 'temporary failure')):
            return 'network_unavailable', f'{phase}_network', 'network connection failed'
    return ('parser_failed', 'metadata', 'metadata extraction failed') if phase == 'metadata' else (
        'download_failed', 'download', 'download failed')


def _uses_system_roots(command: list[str]) -> bool:
    for index, argument in enumerate(command):
        if argument.startswith('--compat-options='):
            value = argument.split('=', 1)[1]
        elif argument == '--compat-options' and index + 1 < len(command):
            value = command[index + 1]
        else:
            continue
        if 'no-certifi' in value.split(','):
            return True
    return False


def run_ytdlp(
    command: list[str],
    *,
    phase: str,
    timeout: float,
    capture_stdout: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Use at most three executions inside one timeout, with TLS still verified.

    There is at most one system-trust recovery and one 502/503/504 metadata
    retry. Downloads are not automatically repeated after HTTP failure.
    stdout remains separate from stderr, including for JSON metadata.
    """
    deadline = time.monotonic() + timeout
    child_env = network_subprocess_environment()
    child_env['PATH'] = augmented_path(child_env.get('PATH'))
    base_command = list(command)
    initial_system_roots = _uses_system_roots(base_command)
    system_roots = initial_system_roots
    transient_retried = False
    causes: list[str] = []

    def budget_failure() -> MediaProbeError:
        return MediaProbeError(
            'network_timeout', f'{phase}_budget',
            f'yt-dlp {phase} 超时，已停止任务（总预算 {timeout:g} 秒）', causes=causes,
            retryable=True, action='retry',
        )

    for _attempt in range(3):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise budget_failure()
        profile = 'system-roots' if system_roots else 'default'
        attempt_command = ([*base_command, '--compat-options', 'no-certifi']
                           if system_roots and not initial_system_roots else base_command)
        try:
            completed = subprocess.run(
                attempt_command, stdout=subprocess.PIPE if capture_stdout else subprocess.DEVNULL,
                stderr=subprocess.PIPE, text=True, timeout=remaining, env=child_env,
            )
        except subprocess.TimeoutExpired as exc:
            causes.append(f'{phase}/{profile}/timeout: {_safe_diagnostic(exc.stderr)}')
            raise budget_failure() from None
        except OSError as exc:
            causes.append(f'{phase}/{profile}/dependency: {_safe_diagnostic(str(exc))}')
            raise MediaProbeError(
                'dependency_unavailable', f'{phase}_dependency',
                f'yt-dlp 无法启动：{_safe_diagnostic(str(exc))}', causes=causes,
            ) from None
        raw = str(completed.stderr or '')
        if phase == 'download':
            # Native max-filesize skips may exit zero and print only to stdout.
            size_lines = [line for line in str(completed.stdout or '').splitlines() if _SIZE_FAILURE.search(line)]
            if size_lines:
                raw = '\n'.join([raw, size_lines[-1]])
        if completed.returncode == 0 and not (phase == 'download' and _SIZE_FAILURE.search(raw)):
            return completed
        code, stage, detail = _failure_kind(raw, phase)
        diagnostic = _safe_diagnostic(raw)
        causes.append(f'{phase}/{profile}/{code}: {diagnostic}')
        if code == 'tls_certificate_error' and not system_roots:
            system_roots = True
            continue
        retry_after = _retry_after_seconds(raw) if code in {'rate_limited', 'network_unavailable'} else None
        if phase == 'metadata' and detail in _TRANSIENT_HTTP and not transient_retried:
            # Long explicit server delays are left to the caller. Do not sleep
            # past the shared deadline or hide a long wait in a CLI operation.
            delay = max(1.0, float(retry_after or 0))
            if delay <= 5:
                if deadline - time.monotonic() <= delay:
                    raise budget_failure() from None
                transient_retried = True
                time.sleep(delay)
                continue
        retryable = code in {'network_unavailable', 'network_timeout', 'rate_limited'}
        raise MediaProbeError(
            code, stage, f'yt-dlp {detail}: {diagnostic}', causes=causes,
            retryable=retryable, retry_after=retry_after, action='retry' if retryable else None,
        ) from None
    raise AssertionError('unreachable yt-dlp recovery state')
