"""API denial controls remain meaningful inside visible HTML containers."""
import pytest
import requests

from fetchers.adapters.bilibili import VIEW_ENDPOINT, _http_failure


@pytest.mark.parametrize('container', ['header', 'nav', 'footer'])
@pytest.mark.parametrize(('prompt', 'expected_code', 'retry_after'), [
    ('请先登录', 'authentication_required', None),
    ('权限不足', 'content_entitlement_required', None),
    ('请求过于频繁', 'rate_limited', 17),
    ('请完成安全验证', 'verification_required', None),
])
def test_api_container_button_denial_preserves_gate(container, prompt, expected_code, retry_after):
    response = requests.Response()
    response.status_code = 403
    response.url = VIEW_ENDPOINT
    response.encoding = 'utf-8'
    response.headers['Retry-After'] = '17'
    response._content = (
        f'<html><title>Denied</title><{container}><button>{prompt}</button>'
        f'</{container}></html>'
    ).encode('utf-8')
    with pytest.raises(requests.HTTPError) as caught:
        response.raise_for_status()

    status, failure = _http_failure(caught.value, stage='metadata')

    assert status == 403
    assert failure.code == expected_code
    assert failure.retry_after == retry_after
    # Normal webpage navigation/footer UI still does not become an API gate.
    _, page_failure = _http_failure(caught.value, stage='metadata', page_response=True)
    assert page_failure.code == 'upstream_access_rejected'
