"""Terminal results retain useful evidence without changing the JSON contract."""
from __future__ import annotations

from copy import deepcopy
import json

import pytest

from streamdock.cli import _render
from streamdock.common import make_envelope, make_result


def test_probe_shows_author_candidate_verification_and_cookie_uncertainty(capsys):
    payload = make_envelope('media.probe', [make_result('分享文案', 'success',
        title='公开作品', author='测试作者', platform='douyin', mediaKind='video',
        streams={'video': [{'id': 'sid:video-1080', 'quality': '1080P', 'codec': 'h264',
                            'container': 'mp4', 'width': 1920, 'height': 1080,
                            'bitrate': 2000000, 'sizeBytes': 4096,
                            'verification': {'status': 'unverified'}}], 'audio': []},
        authorization={'platform': 'douyin', 'configured': True},
        validation={'valid': None, 'status': 'unverified', 'source': 'share-page'},
        subtitleTracks=[{'language': 'zh', 'label': '中文', 'format': 'vtt', 'source': 'native'}])])

    _render(payload, False)

    out, err = capsys.readouterr()
    assert all(value in out for value in ('公开作品', '测试作者', 'douyin', 'sid:video-1080',
                                         '1080P', '1920×1080', 'h264', 'mp4', '4096', 'zh', 'vtt'))
    assert '未验证' in out
    assert '已配置' in out and '已登录' not in out
    assert '平台声明' in out
    assert err == ''


@pytest.mark.parametrize(('bitrate', 'label'), [
    ('2000000', '2000 kbps'),
    ('2500000.0', '2500 kbps'),
    ('unknown', '码率未知'),
    ('nan', '码率未知'),
    ('inf', '码率未知'),
])
def test_adapter_bitrate_values_render_without_losing_success_or_changing_json(capsys, bitrate, label):
    from fetchers.adapters.xiaohongshu import XiaohongshuAdapter
    from fetchers.models import MediaFetchResult
    from streamdock.media import _public_media

    streams = XiaohongshuAdapter()._build_video_streams({'h264': [{
        'masterUrl': 'https://cdn.example.org/video.mp4', 'avgBitrate': bitrate,
        'width': 1920, 'height': 1080, 'qualityLabel': '1080P'}]})
    fetched = MediaFetchResult(platform='xiaohongshu', content_type='video', title='作品',
                              source_url='https://www.xiaohongshu.com/explore/fixture',
                              final_url='https://www.xiaohongshu.com/explore/fixture',
                              cover_url=None, author='作者', video_streams=streams,
                              preferred_video=streams[0])
    payload = make_envelope('media.probe', [make_result('分享链接', 'success', **_public_media(fetched))])
    original = deepcopy(payload)

    _render(payload, False)

    out, err = capsys.readouterr()
    assert label in out and 'success' in out and '1080P' in out
    assert err == ''
    assert payload == original

    _render(payload, True)
    out, err = capsys.readouterr()
    assert json.loads(out) == original
    assert json.loads(out)['results'][0]['streams']['video'][0]['bitrate'] == bitrate
    assert err == ''


def test_download_shows_actual_selection_and_structural_validation(capsys):
    payload = make_envelope('media.download', [make_result('link', 'success',
        title='媒体', author='作者', platform='bilibili', mediaKind='video', targetFormat='mp4',
        selectedStreams={
            'video': {'id': 'sid:chosen-video', 'quality': '1080P', 'codec': 'hevc',
                      'width': 1920, 'height': 1080, 'container': 'mp4'},
            'audio': {'id': 'sid:chosen-audio', 'codec': 'aac', 'container': 'm4a'}},
        validation={'valid': True, 'kind': 'video', 'width': 1920, 'height': 1080,
                    'videoCodec': 'hevc', 'audioCodec': 'aac', 'durationSeconds': 12.5,
                    'sizeLabel': '2 MB', 'hasVideo': True, 'hasAudio': True, 'warnings': []},
        outputs=[{'path': '/downloads/媒体.mp4', 'kind': 'file'}])])

    _render(payload, False)

    out, err = capsys.readouterr()
    assert 'sid:chosen-video' in out and 'sid:chosen-audio' in out
    assert '实际选中' in out and '结构校验通过' in out
    assert '未执行完整解码' in out
    assert '12.5' in out and '2 MB' in out
    assert '/downloads/媒体.mp4' in out
    assert err == ''


def test_scope_attachment_and_quality_warnings_are_diagnostics(capsys):
    payload = make_envelope('media.download', [make_result('link', 'success',
        scopeWarning='当前链接仅处理单个作品',
        warnings=[{'message': '封面下载失败', 'code': 'network_error', 'stage': 'assets.cover',
                   'assetKind': 'cover'}],
        validation={'valid': True, 'kind': 'video', 'warnings': ['无法确认媒体时长']},
        outputs=[{'path': '/downloads/video.mp4', 'kind': 'file'}])])

    _render(payload, False)

    out, err = capsys.readouterr()
    for notice in ('当前链接仅处理单个作品', '封面下载失败', '无法确认媒体时长'):
        assert notice in err and notice not in out
    assert '/downloads/video.mp4' in out


def test_subtitle_output_retains_strategy_source_quality_and_review_notice(capsys):
    payload = make_envelope('media.download', [make_result('link', 'success',
        subtitleStrategy='native-asr', subtitlePending=False,
        assets={'cover': '/downloads/cover.jpg', 'subtitles': ['/downloads/video.srt'],
                'subtitleDetails': [{'path': '/downloads/video.srt', 'source': 'speech-asr',
                                     'quality': 'medium', 'language': 'zh', 'needsReview': True,
                                     'label': '语音识别字幕'}]},
        outputs=[{'path': '/downloads/video.mp4', 'kind': 'file'},
                 {'path': '/downloads/video.srt', 'kind': 'file', 'assetKind': 'subtitle'}])])

    _render(payload, False)

    out, err = capsys.readouterr()
    assert all(value in out for value in ('native-asr', 'speech-asr', 'medium', 'zh',
                                         '语音识别字幕', '/downloads/video.srt', '封面', '字幕'))
    assert '校对' in err


def test_pending_subtitles_do_not_look_like_completed_attachments(capsys):
    payload = make_envelope('media.download', [make_result('link', 'failed',
        subtitleStrategy='ocr', subtitlePending=True,
        assets={'cover': None, 'subtitles': [], 'subtitleDetails': []},
        outputs=[{'path': '/downloads/video.mp4', 'kind': 'file'}],
        error={'code': 'operation_timeout', 'message': '附件处理超时'})])

    _render(payload, False)

    out, err = capsys.readouterr()
    assert 'ocr' in out and '/downloads/video.mp4' in out
    assert '字幕' in err and '未完成' in err
    assert '附件处理超时' in err


def test_conversion_shows_engine_and_keeps_loss_logs_on_stderr(capsys):
    payload = make_envelope('convert', [make_result('/input/table.xlsx', 'success',
        sourceFormat='xlsx', targetFormat='csv', engine='python/openpyxl',
        validation={'valid': True, 'kind': 'file', 'detectedFormat': 'csv', 'sizeLabel': '10 B'},
        outputs=[{'path': '/output/table.csv', 'kind': 'file'}],
        logs=['转换路径：XLSX → CSV', '能力等级：basic',
              '降级说明：合并单元格仅导出左上角值', '读取到 2 行',
              '输出校验通过：10 B', '输出文件：/tmp/removed-workspace/table.csv'])])

    _render(payload, False)

    out, err = capsys.readouterr()
    assert 'XLSX' in out and 'CSV' in out and 'python/openpyxl' in out
    assert '校验通过' in out and '/output/table.csv' in out
    assert '合并单元格仅导出左上角值' in err and '读取到 2 行' in err
    assert '合并单元格' not in out
    assert '/tmp/removed-workspace' not in out + err


def test_human_conversion_omits_unapplied_engine_defaults(capsys):
    payload = make_envelope('convert', [make_result('silent.mov', 'success',
        targetFormat='mp4', engine='ffmpeg',
        validation={'valid': True, 'kind': 'video', 'hasAudio': False},
        logs=['参数：音频 192 kbps', '视频编码：software · CRF 22 · 300 kbps',
              '音视频转换完成'])])
    _render(payload, False)
    out, err = capsys.readouterr()
    assert '音频 192' not in out + err and 'CRF 22' not in out + err
    assert '音视频转换完成' in err
    _render(payload, True)
    assert json.loads(capsys.readouterr().out) == payload


def test_vendor_failure_and_every_batch_status_remain_visible(capsys):
    payload = make_envelope('convert', [
        make_result('a.pdf', 'failed', vendorRecommendations=['Adobe Acrobat', 'ABBYY FineReader'],
                    error={'code': 'vendor_required', 'message': '此路径需要外部专业工具'}),
        make_result('b.csv', 'success'), make_result('c.csv', 'success'),
        make_result('d.csv', 'skipped'), make_result('e.csv', 'cancelled'),
        make_result('f.csv', 'not_started')])

    _render(payload, False)

    out, err = capsys.readouterr()
    assert 'Adobe Acrobat' in err and 'ABBYY FineReader' in err
    assert '此路径需要外部专业工具' in err
    assert all(value in out for value in ('总计 6', '成功 2', '跳过 1', '失败 1', '取消 1', '未开始 1'))


@pytest.mark.parametrize(('command', 'results', 'expected'), [
    ('formats', [make_result('png → gif', 'success', source='png', target='gif', level='basic',
                            available=False, missingDependencies=['pillow'], notes='透明度会量化')],
     ['png', 'gif', 'basic', 'pillow', '透明度会量化']),
    ('formats', [make_result('mp4', 'success', format='mp4', kind='video', mode='mux')],
     ['mp4', 'video', 'mux']),
    ('doctor', [make_result('ffmpeg', 'failed', dependencyStatus='missing', detail='未找到 ffmpeg', required=True)],
     ['ffmpeg', 'missing', '未找到 ffmpeg']),
])
def test_format_and_doctor_information_survives_presentation(capsys, command, results, expected):
    _render(make_envelope(command, results), False)
    out, _ = capsys.readouterr()
    assert all(value in out for value in expected)


def test_vendor_format_discovery_names_the_recommended_tools(capsys):
    from streamdock.cli import main

    assert main(['formats', '--from', 'pdf', '--to', 'docx']) == 0

    out, err = capsys.readouterr()
    assert 'pdf' in out and 'docx' in out and 'vendor' in out
    assert 'Adobe Acrobat' in out and 'ABBYY FineReader' in out
    assert err == ''


def test_top_level_error_keeps_target_candidates(capsys):
    payload = make_envelope('convert', [],
        error={'code': 'target_required', 'message': '请提供目标格式'},
        candidates=[{'target': 'webp'}, {'target': 'gif'}])

    _render(payload, False)

    _, err = capsys.readouterr()
    assert '请提供目标格式' in err and 'webp' in err and 'gif' in err


@pytest.mark.parametrize('command', ['convert', 'media.probe', 'media.download', 'formats', 'doctor'])
def test_json_is_one_unchanged_envelope_without_human_diagnostics(capsys, command):
    payload = make_envelope(command, [make_result('含空格的输入', 'success',
        author='作者', scopeWarning='范围提示', logs=['降级说明'],
        warnings=[{'message': '附件失败'}], vendorRecommendations=['外部工具'],
        validation={'valid': True, 'warnings': ['质量提示']})])
    original = deepcopy(payload)

    _render(payload, True)

    out, err = capsys.readouterr()
    assert len(out.splitlines()) == 1
    assert json.loads(out) == original
    assert payload == original
    assert err == ''
