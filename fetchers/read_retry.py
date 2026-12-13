"""One optional retry for bounded metadata GETs, never for streamed downloads."""
from contextvars import ContextVar
from time import monotonic, sleep
import requests

# Shared by the requests in one metadata probe, not across concurrent tasks.
retry_used = ContextVar('metadata_retry_used', default=False)


def retry_read(get, url, **kwargs):
    timeout = kwargs.get('timeout')
    if (retry_used.get() or kwargs.get('stream') or kwargs.get('data') is not None
            or not isinstance(timeout, (int, float)) or timeout <= 0 or kwargs.get('verify') is False):
        return get(url, **kwargs)
    deadline = monotonic() + timeout
    try:
        response = get(url, **kwargs)
    except (requests.exceptions.SSLError, requests.exceptions.ProxyError):
        raise
    except (requests.Timeout, requests.ConnectionError) as exc:
        if (retry_used.get() or getattr(exc, 'response', None) is not None or monotonic() + .5 >= deadline
                or not isinstance(exc, requests.Timeout) and not any(
                    word in str(exc).lower() for word in ('connection reset', 'remote end closed', 'temporary failure in name resolution'))):
            raise
    else:
        if (retry_used.get() or getattr(response, 'status_code', None) not in (502, 503, 504)
                or 'Retry-After' in getattr(response, 'headers', {}) or monotonic() + .5 >= deadline):
            return response
        response.close()
    token = retry_used.set(True)
    try:
        sleep(.2)
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise requests.Timeout('metadata retry budget exhausted')
        return get(url, **{**kwargs, 'timeout': remaining})
    finally:
        # Outside a probe there is no shared budget across independent calls.
        if token.old_value is token.MISSING:
            retry_used.reset(token)
