"""One isolated HTTPS GET retry for YouTube handshake EOF."""
import ssl
from urllib.parse import urlsplit

import requests
from urllib3.util.ssl_ import create_urllib3_context


class _TicketAdapter(requests.adapters.HTTPAdapter):
    def __init__(self):
        self.context = create_urllib3_context()
        self.context.options &= ~ssl.OP_NO_TICKET
        super().__init__()

    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, ssl_context=self.context, **kwargs)

    def proxy_manager_for(self, proxy, **kwargs):
        return super().proxy_manager_for(proxy, ssl_context=self.context, **kwargs)


def youtube_get(url, **kwargs):
    try:
        return requests.get(url, **kwargs)
    except requests.exceptions.SSLError as exc:
        from fetchers.read_retry import retry_used
        if retry_used.get():
            raise
        parts = urlsplit(url)
        host = parts.hostname or ''
        domains = ('youtube.com', 'youtu.be', 'googlevideo.com', 'ytimg.com')
        if (parts.scheme != 'https' or not any(host == d or host.endswith('.' + d) for d in domains)
                or 'UNEXPECTED_EOF_WHILE_READING' not in str(exc)
                or 'CERTIFICATE_VERIFY_FAILED' in str(exc) or kwargs.get('verify') is False):
            raise
    if retry_used.get(None) is False:
        retry_used.set(True)
    with requests.Session() as session:
        session.mount('https://', _TicketAdapter())
        return session.get(url, **kwargs)
