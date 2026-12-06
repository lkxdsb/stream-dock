"""Synthetic URL contracts only; these responses are not captured media evidence."""

from unittest.mock import patch

import pytest
import requests

from fetchers.adapters.kuaishou import KuaishouAdapter, USER_AGENT


MOBILE_HOSTS = (
    'm.gifshow.com',
    'chenzhongtech.com',
    'www.gifshow.com',
    'v.m.chenzhongtech.com',
    'kph8gvfz.m.chenzhongtech.com',
    'kphm5nf3.m.chenzhongtech.com',
    'new-shard.m.chenzhongtech.com',
    'edge.region.m.chenzhongtech.com',
)


def synthetic_redirect(url):
    response = requests.Response()
    response.status_code = 200
    response.url = url
    return response


@pytest.mark.parametrize('host', MOBILE_HOSTS)
@pytest.mark.parametrize('route', ('photo', 'long-video'))
def test_mobile_routes_preserve_the_complete_target(host, route):
    # Removing subtree recognition, the long-video route, or query preservation
    # must reject or change this independently supplied target.
    url = f'https://{host}/fw/{route}/synthetic-work?sig=a%2Fb&x=&x=2#part'
    adapter = KuaishouAdapter()
    assert adapter.can_handle(url)
    assert adapter.normalize_link(url) == url


@pytest.mark.parametrize('url', (
    'http://www.gifshow.com/fw/photo/synthetic-work',
    'HTTPS://NEW-SHARD.M.CHENZHONGTECH.COM/fw/long-video/synthetic-work/',
))
def test_http_and_case_insensitive_authority_keep_original_url(url):
    adapter = KuaishouAdapter()
    assert adapter.can_handle(url)
    assert adapter.normalize_link(url) == url


def test_share_text_preserves_the_first_mobile_target_and_query():
    adapter = KuaishouAdapter()
    raw = ('复制打开快手 https://new-shard.m.chenzhongtech.com/fw/long-video/synthetic-work'
           '?next=https%3A%2F%2Felsewhere.invalid%2F&x=1&x=2 观看作品')
    assert adapter.can_handle(raw)
    assert adapter.normalize_link(raw) == (
        'https://new-shard.m.chenzhongtech.com/fw/long-video/synthetic-work'
        '?next=https%3A%2F%2Felsewhere.invalid%2F&x=1&x=2')


@pytest.mark.parametrize(('raw', 'expected'), (
    ('Share: https://m.gifshow.com/fw/photo/synthetic-work',
     'https://m.gifshow.com/fw/photo/synthetic-work'),
    ('link: https://m.gifshow.com/fw/photo/synthetic-work',
     'https://m.gifshow.com/fw/photo/synthetic-work'),
    ('Link: https://www.kuaishou.com/short-video/synthetic-work',
     'https://m.gifshow.com/fw/photo/synthetic-work'),
    ('Download: https://new-shard.m.chenzhongtech.com/fw/long-video/synthetic-work?x=1&x=2',
     'https://new-shard.m.chenzhongtech.com/fw/long-video/synthetic-work?x=1&x=2'),
))
def test_english_colon_prose_still_extracts_the_shared_url(raw, expected):
    # A broad leading-scheme rejection must not turn a prose label plus space
    # into a URI or regress the existing share-text entry contract.
    adapter = KuaishouAdapter()
    assert adapter.can_handle(raw)
    assert adapter.normalize_link(raw) == expected


@pytest.mark.parametrize('raw', (
    'http:https://m.gifshow.com/fw/photo/synthetic-work',
    'https:http://m.gifshow.com/fw/photo/synthetic-work',
    'HTTP:https://m.gifshow.com/fw/photo/synthetic-work',
    'https:////https://m.gifshow.com/fw/photo/synthetic-work',
    'http: https://m.gifshow.com/fw/photo/synthetic-work',
))
def test_malformed_http_uri_does_not_select_an_inner_url(raw):
    # Starting with an HTTP scheme commits the input to that URI; searching
    # farther into malformed syntax must not silently select another target.
    adapter = KuaishouAdapter()
    assert not adapter.can_handle(raw)
    with pytest.raises(ValueError):
        adapter.normalize_link(raw)


@pytest.mark.parametrize('host', ('kuaishou.com', 'www.kuaishou.com'))
def test_existing_desktop_route_preserves_its_query(host):
    url = f'https://{host}/short-video/synthetic-work?sig=a%2Fb&x=&x=2'
    adapter = KuaishouAdapter()
    assert adapter.can_handle(url)
    assert adapter.normalize_link(url) == (
        'https://m.gifshow.com/fw/photo/synthetic-work?sig=a%2Fb&x=&x=2')


INVALID_URLS = (
    'https://new-shard.m.chenzhongtech.com.evil.invalid/fw/photo/synthetic-work',
    'https://evilm.chenzhongtech.com/fw/photo/synthetic-work',
    'https://m.chenzhongtech.com/fw/photo/synthetic-work',
    'https://random.chenzhongtech.com/fw/photo/synthetic-work',
    'https://random.gifshow.com/fw/photo/synthetic-work',
    'https://user@new-shard.m.chenzhongtech.com/fw/photo/synthetic-work',
    'https://user:pass@new-shard.m.chenzhongtech.com/fw/photo/synthetic-work',
    'https://new-shard.m.chenzhongtech.com@evil.invalid/fw/photo/synthetic-work',
    'https://new-shard.m.chenzhongtech.com:443/fw/photo/synthetic-work',
    'http://m.gifshow.com:80/fw/photo/synthetic-work',
    'https://v.kuaishou.com:443/synthetic-token',
    'https://www.kuaishou.com:443/short-video/synthetic-work',
    'https://new-shard.m.chenzhongtech.com:/fw/photo/synthetic-work',
    'https://new-shard.m.chenzhongtech.com:bad/fw/photo/synthetic-work',
    'ftp://m.gifshow.com/fw/photo/synthetic-work',
    'javascript:https://m.gifshow.com/fw/photo/synthetic-work',
    'https://new-shard.m.chenzhongtech.com./fw/photo/synthetic-work',
    'https://bad_label.m.chenzhongtech.com/fw/photo/synthetic-work',
    'https://-bad.m.chenzhongtech.com/fw/photo/synthetic-work',
    'https://bad-.m.chenzhongtech.com/fw/photo/synthetic-work',
    'https://bad..m.chenzhongtech.com/fw/photo/synthetic-work',
    'https://%65dge.m.chenzhongtech.com/fw/photo/synthetic-work',
    'https://edge\\.m.chenzhongtech.com/fw/photo/synthetic-work',
    'https://[new-shard.m.chenzhongtech.com/fw/photo/synthetic-work',
    'https://new-shard.m.chenzhongtech.com/fw/photo/',
    'https://new-shard.m.chenzhongtech.com/fw/photo/synthetic-work/extra',
    'https://new-shard.m.chenzhongtech.com/fw/long-video/synthetic-work/extra',
    'https://new-shard.m.chenzhongtech.com/fw/user/synthetic-work',
    'https://new-shard.m.chenzhongtech.com/fw/photo/..',
    'https://evil.invalid/?next=https://m.gifshow.com/fw/photo/synthetic-work',
)


@pytest.mark.parametrize('url', INVALID_URLS)
def test_invalid_input_is_neither_recognized_nor_normalized(url):
    adapter = KuaishouAdapter()
    assert not adapter.can_handle(url)
    with pytest.raises(ValueError):
        adapter.normalize_link(url)


@pytest.mark.parametrize('source', (
    'https://v.kuaishou.com/synthetic-token',
    'https://www.kuaishou.com/f/synthetic-token',
))
@pytest.mark.parametrize('target', (
    'https://new-shard.m.chenzhongtech.com/fw/photo/synthetic-work?x=1&x=2&sig=a%2Fb',
    'https://v.m.chenzhongtech.com/fw/long-video/synthetic-work?x=&x=2',
    'https://www.gifshow.com/fw/photo/synthetic-work?x=2',
))
def test_synthetic_redirect_preserves_the_final_url_and_request_profile(source, target):
    adapter = KuaishouAdapter()
    with patch('fetchers.adapters.kuaishou.requests.get',
               return_value=synthetic_redirect(target)) as fetch:
        assert adapter.normalize_link(source) == target
    fetch.assert_called_once_with(source, headers={'User-Agent': USER_AGENT}, timeout=30)


@pytest.mark.parametrize('target', INVALID_URLS + (
    'https://new-shard.m.chenzhongtech.com\n.evil.invalid/fw/photo/synthetic-work',
    'https://new-shard.m.chenzhongtech.com\t/fw/photo/synthetic-work',
    'https://new-shard.m.chenzhongtech.com/fw/photo/synthetic-work trailing',
    'redirect text https://m.gifshow.com/fw/photo/synthetic-work',
    'https://evil.invalid/?next=https://m.gifshow.com/fw/photo/synthetic-work',
    'file:///ignored?next=https://m.gifshow.com/fw/photo/synthetic-work',
    '//m.gifshow.com/fw/photo/synthetic-work',
))
def test_synthetic_redirect_validates_the_whole_final_url(target):
    with patch('fetchers.adapters.kuaishou.requests.get',
               return_value=synthetic_redirect(target)) as fetch:
        with pytest.raises(ValueError):
            KuaishouAdapter().normalize_link('https://v.kuaishou.com/synthetic-token')
    assert fetch.call_count == 1


@pytest.mark.parametrize('target', (
    'https://v.kuaishou.com/synthetic-token',
    'https://v.kuaishou.com/another-synthetic-token?redirect=1',
    'https://www.kuaishou.com/f/another-synthetic-token',
))
def test_unresolved_share_target_does_not_repeat_the_request(target):
    with patch('fetchers.adapters.kuaishou.requests.get',
               return_value=synthetic_redirect(target)) as fetch:
        with pytest.raises(ValueError):
            KuaishouAdapter().normalize_link('https://v.kuaishou.com/synthetic-token')
    assert fetch.call_count == 1


def test_existing_pc_share_can_finish_at_desktop_short_video():
    with patch('fetchers.adapters.kuaishou.requests.get', return_value=synthetic_redirect(
            'https://www.kuaishou.com/short-video/synthetic-work?shareToken=a%2Fb&x=1&x=2')):
        assert KuaishouAdapter().normalize_link('https://www.kuaishou.com/f/synthetic-token') == (
            'https://m.gifshow.com/fw/photo/synthetic-work?shareToken=a%2Fb&x=1&x=2')
