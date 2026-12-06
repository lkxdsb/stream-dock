"""Cookie-file errors identify unsupported platforms before parsing or fetching."""
from __future__ import annotations

import json

import pytest

from fetchers.adapters.base import BasePlatformAdapter
from fetchers.auth_context import current_auth
from fetchers.models import MediaFetchResult
from streamdock.common import CommandError
from streamdock.media import _media_worker


class CookieFixtureAdapter(BasePlatformAdapter):
    def __init__(self, platform):
        self.platform_name = platform

    def normalize_link(self, value):
        return value

    def fetch_media(self, value):
        # This local adapter stands in for platform I/O, retaining real auth scoping.
        assert current_auth() is not None
        assert current_auth().platform == self.platform_name
        assert current_auth().cookie == 'sessionid=fixture-value'
        return MediaFetchResult(platform=self.platform_name, content_type='video', title='fixture',
                                source_url=value, final_url=value, cover_url=None, author=None)


@pytest.mark.parametrize('platform', ['youtube', 'tiktok', 'twitter_x'])
def test_cookie_file_unsupported_platform_explains_support_without_contents(tmp_path, monkeypatch, platform):
    monkeypatch.setattr('fetchers.pipeline.detect_platform_adapter', lambda value: CookieFixtureAdapter(platform))

    with pytest.raises(CommandError) as caught:
        _media_worker('https://example.org/fixture', 'probe', {'cookies': b'sessionid=fixture-value'},
                      str(tmp_path), progress=lambda value: None)

    error = caught.value
    assert error.code == 'unsupported_cookie_platform'
    assert error.exit_code == 1 and error.stage == 'auth'
    message = str(error)
    assert platform in message and '--cookies-file' in message
    assert all(name in message for name in ('bilibili', 'douyin', 'kuaishou', 'weibo', 'xiaohongshu', 'channels'))
    assert 'fixture-value' not in message
    assert current_auth() is None


@pytest.mark.parametrize('platform', ['bilibili', 'douyin', 'kuaishou', 'weibo', 'xiaohongshu', 'channels'])
def test_supported_cookie_headers_still_reach_scoped_probe(tmp_path, monkeypatch, platform):
    monkeypatch.setattr('fetchers.pipeline.detect_platform_adapter', lambda value: CookieFixtureAdapter(platform))

    result = _media_worker('https://example.org/fixture', 'probe', {'cookies': b'sessionid=fixture-value'},
                           str(tmp_path), progress=lambda value: None)

    assert result['platform'] == platform
    assert result['authorization']['configured'] is True
    assert 'fixture-value' not in json.dumps(result)
    assert current_auth() is None


@pytest.mark.parametrize('cookie_file', [
    b'{"cookies":[{"name":"sessionid","value":"fixture-value","domain":".douyin.com","path":"/","secure":true}]}',
    b'# Netscape HTTP Cookie File\n.douyin.com\tTRUE\t/\tTRUE\t0\tsessionid\tfixture-value\n',
])
def test_existing_scoped_cookie_file_formats_still_work(tmp_path, monkeypatch, cookie_file):
    monkeypatch.setattr('fetchers.pipeline.detect_platform_adapter', lambda value: CookieFixtureAdapter('douyin'))

    result = _media_worker('https://example.org/fixture', 'probe', {'cookies': cookie_file},
                           str(tmp_path), progress=lambda value: None)

    assert result['authorization']['configured'] is True
    assert current_auth() is None


def test_supported_platform_keeps_invalid_cookie_file_error(tmp_path, monkeypatch):
    monkeypatch.setattr('fetchers.pipeline.detect_platform_adapter', lambda value: CookieFixtureAdapter('douyin'))

    with pytest.raises(CommandError) as caught:
        _media_worker('https://example.org/fixture', 'probe', {'cookies': b'not-a-cookie'},
                      str(tmp_path), progress=lambda value: None)

    assert caught.value.code == 'invalid_cookie_file'
    assert caught.value.stage == 'auth'
