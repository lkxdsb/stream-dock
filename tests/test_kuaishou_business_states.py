"""Regressions from archived photo/simple/info business refusals.

The payload fields below are sanitized target-node excerpts from real responses:
226: d37fad23c58394c38424cad54f5efaffab660cae5207d286434df953c9bc5096
20113: 5a27a597634074aae03d48ed171e5ccfda7e69c5ef7e03e17740ed1ea8868bdc
No network or media availability is simulated by these parser/CLI-contract checks.
"""
import json

import pytest

from fetchers.adapters.kuaishou import KuaishouAdapter
from fetchers.errors import MediaProbeError
from streamdock.common import classify_exception


def state_key(path):
    # Actual mobile state keys encode each character with an ordinal offset.
    return ''.join(chr(ord(character) + 1) for character in 'string-' + path + '?redacted=true')


PHOTO_INFO = state_key('/rest/wd/ugH5App/photo/simple/info')
USER_INFO = state_key('/rest/wd/ugH5App/user/profile')


@pytest.mark.parametrize(('result', 'message'), [
    (226, '作品在审核中，请稍后观看。'),
    (20113, '当前用户已注销，去首页看看吧'),
])
def test_target_business_refusal_reaches_cli_without_parser_or_auth_misclassification(result, message):
    state = {PHOTO_INFO: {'result': result, 'error_msg': message}}
    with pytest.raises(MediaProbeError) as caught:
        KuaishouAdapter()._extract_photo_payload(state)

    error = classify_exception(caught.value)
    assert (error['code'], error['stage']) == ('content_unavailable', 'metadata')
    assert error['retryable'] is False
    assert message in error['message']
    assert str(result) in error['message']
    assert 'redacted=true' not in json.dumps(error)


@pytest.mark.parametrize('result', [226, 20113])
def test_unrelated_user_business_refusal_does_not_become_target_media_refusal(result):
    with pytest.raises(RuntimeError) as caught:
        KuaishouAdapter()._extract_photo_payload({USER_INFO: {'result': result}})
    assert not isinstance(caught.value, MediaProbeError)


@pytest.mark.parametrize('result', [223, 226, 20113])
def test_usable_photo_takes_precedence_over_stale_target_refusal(result):
    photo = {'photoId': 5229805182084287773, 'type': 1, 'singlePicture': False,
             'mainMvUrls': [{'url': 'https://cdn.example/target.mp4'}]}
    state = {PHOTO_INFO: {'result': result}, 'existing-success': {'result': 1, 'photo': photo}}
    assert KuaishouAdapter()._extract_photo_payload(state) is photo


@pytest.mark.parametrize('result', [533, '226', [], {}])
def test_unrecognized_target_result_stays_a_parser_failure(result):
    with pytest.raises(RuntimeError) as caught:
        KuaishouAdapter()._extract_photo_payload({PHOTO_INFO: {'result': result}})
    assert not isinstance(caught.value, MediaProbeError)
