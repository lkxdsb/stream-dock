from unittest.mock import patch
import requests
import pytest
from error_catalog import classify_probe_exception
from fetchers.auth_context import scoped_request


def test_tls_eof():
    error = requests.exceptions.SSLError('UNEXPECTED_EOF_WHILE_READING')
    assert classify_probe_exception(error)['code'] == 'network_unavailable'
    with patch('requests.get', side_effect=error), patch('requests.Session.get') as retry:
        url = 'https://rr.googlevideo.com/test'
        scoped_request('get', url, stream=True)
        retry.assert_called_once_with(url, stream=True)


def test_bad_certificate():
    error = requests.exceptions.SSLError('CERTIFICATE_VERIFY_FAILED')
    assert classify_probe_exception(error)['code'] == 'tls_certificate_error'
    with patch('requests.get', side_effect=error), patch('requests.Session.get') as retry:
        with pytest.raises(requests.exceptions.SSLError):
            scoped_request('get', 'https://www.youtube.com/')
        retry.assert_not_called()


def test_eof_retry_is_scoped_and_keeps_verification():
    import ssl
    from fetchers.youtube_tls import _TicketAdapter
    adapter = _TicketAdapter()
    assert adapter.context.verify_mode == ssl.CERT_REQUIRED
    assert not adapter.context.options & ssl.OP_NO_TICKET
    assert adapter.proxy_manager_for('http://localhost:7890').connection_pool_kw['ssl_context'] is adapter.context
    error = requests.exceptions.SSLError('UNEXPECTED_EOF_WHILE_READING')
    with patch('requests.get', side_effect=error), patch('requests.Session.get') as retry:
        with pytest.raises(requests.exceptions.SSLError):
            scoped_request('get', 'https://notyoutube.com/')
        retry.assert_not_called()


def test_youtube_profile_scope():
    from fetchers.auth_context import AuthProfile, use_auth
    with use_auth(AuthProfile('youtube', 'test', 1, 'example=test', 'now')), patch('requests.get') as get:
        scoped_request('get', 'https://www.youtube.com/watch?v=test')
        assert get.call_args.kwargs['cookies']['example'] == 'test'
        scoped_request('get', 'https://rr.googlevideo.com/test')
        assert 'cookies' not in get.call_args.kwargs
