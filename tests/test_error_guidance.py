import pytest
from error_catalog import classify_error
from tasks.models import TaskItem, TaskKind, TaskStatus


@pytest.mark.parametrize('raw,code', [
    ('FFmpeg: No space left on device', 'disk_full'),
    ('[Errno 2] No such file or directory: /tmp/input.csv', 'file_missing'),
    ('FFmpeg: Invalid data found when processing input', 'invalid_media'),
    ('[Errno 13] Permission denied', 'storage_denied'),
    ('Temporary failure in name resolution', 'dns_failed'),
    ('HTTP 413 Request Entity Too Large', 'upload_too_large'),
])
def test_guidance(raw, code):
    info = classify_error(raw)
    assert info['code'] == code
    assert info['steps'] and info['impact'] and info['stageLabel']


def test_partial():
    task = TaskItem(id='demo', kind=TaskKind.MEDIA, title='demo', payload={}, status=TaskStatus.COMPLETED,
                    result={'downloadCompleted': True, 'outputPath': 'movie.mp4', 'subtitleJob': {'status':'failed'}})
    assert task.to_dict()['outcome'] == 'partial'
    task.result['subtitleJob']['status'] = 'running'
    assert task.to_dict()['outcome'] == 'completed'


def test_cover_partial_and_copy_excludes_secrets():
    task = TaskItem(id='a'*32, kind=TaskKind.MEDIA, title='test', payload={}, status=TaskStatus.COMPLETED,
                    result={'downloadCompleted':True, 'outputPath':'movie.mp4', 'coverFailed':True})
    assert task.to_dict()['outcome'] == 'partial'
    task.status = TaskStatus.FAILED
    task.error = 'token=SECRET /Users/example/private.mp4'
    info = task.to_dict()['guidance']
    assert 'SECRET' not in str(info) and 'private.mp4' not in str(info)
    assert task.id in info['diagnostic']


def test_cover_retry_rejects_untrusted_urls(tmp_path):
    from fetchers.cover_retry import save_cover
    for url in ('http://i.ytimg.com/x', 'https://ytimg.com.example.com/a', 'https://localhost/x'):
        with pytest.raises(ValueError):
            save_cover(url, tmp_path, {})
    assert not list(tmp_path.iterdir())


def test_network_check_rejects_arbitrary_destinations():
    from app import check_platform_network
    assert check_platform_network('https://example.org').status_code == 400
