"""Human-readable CLI results; structured output retains the original envelope."""
from __future__ import annotations

import json
import math
import sys


def _stream_description(stream):
    parts = [stream.get('id'), stream.get('quality')]
    if stream.get('width') and stream.get('height'):
        parts.append(f"{stream['width']}×{stream['height']}")
    parts.extend((stream.get('codec'), stream.get('container')))
    if stream.get('bitrate'):
        try:
            bitrate = float(stream['bitrate'])
        except (TypeError, ValueError, OverflowError):
            bitrate = 0
        parts.append(f'{bitrate / 1000:g} kbps' if math.isfinite(bitrate) and bitrate > 0 else '码率未知')
    if 'sizeBytes' in stream:
        size = stream['sizeBytes']
        parts.append(f'{size} B（平台声明，待核实）' if size is not None else '大小未知')
    if (stream.get('verification') or {}).get('status') == 'unverified':
        parts.append('尚未验证')
    return '  '.join(str(part) for part in parts if part is not None and part != '')


def _render_validation(validation):
    if not validation:
        return
    if validation.get('valid') is True:
        label = '结构校验通过'
        if validation.get('kind') in {'video', 'audio'}:
            label += '（未执行完整解码）'
    elif validation.get('valid') is False:
        label = '校验未通过'
    else:
        label = '尚未验证（仅完成资源识别）'
    print(f'  验证 {label}')
    details = []
    if validation.get('width') and validation.get('height'):
        details.append(f"{validation['width']}×{validation['height']}")
    details.extend(validation.get(key) for key in ('videoCodec', 'audioCodec', 'detectedFormat'))
    if validation.get('durationSeconds') is not None:
        details.append(f"{validation['durationSeconds']:g} s")
    if validation.get('sizeLabel'):
        details.append(validation['sizeLabel'])
    if any(details):
        print('  产物 ' + '  '.join(str(value) for value in details if value))


def _render_assets(item):
    if item.get('subtitleStrategy'):
        print(f"  字幕策略 {item['subtitleStrategy']}")
    assets = item.get('assets')
    if assets is None:
        return
    counts = [f"封面 {int(bool(assets.get('cover')))}", f"字幕 {len(assets.get('subtitles') or [])}"]
    if assets.get('images'):
        counts.append(f"图片 {len(assets['images'])}")
    print('  附件 ' + ' · '.join(counts))
    for detail in assets.get('subtitleDetails') or []:
        fields = [detail.get('path'), detail.get('label')]
        fields.extend(f'{label} {detail[key]}' for key, label in (
            ('source', '来源'), ('quality', '质量'), ('language', '语言'), ('format', '格式')) if detail.get(key))
        print('  字幕 ' + ' · '.join(str(value) for value in fields if value))


def _render_diagnostics(item, command):
    def notice(message):
        print('  ' + str(message), file=sys.stderr)

    if item.get('scopeWarning'):
        notice('范围提示：' + item['scopeWarning'])
    for warning in item.get('warnings') or []:
        if isinstance(warning, dict):
            prefix = f"附件 {warning['assetKind']}：" if warning.get('assetKind') else ''
            notice(prefix + str(warning.get('message') or warning.get('code') or '处理警告'))
        else:
            notice(warning)
    for warning in (item.get('validation') or {}).get('warnings') or []:
        notice(warning)
    if item.get('subtitlePending'):
        notice('字幕处理未完成，已交付的媒体路径见结果。')
    for detail in (item.get('assets') or {}).get('subtitleDetails') or []:
        if detail.get('needsReview') or detail.get('quality') in {'low', 'medium'}:
            notice('字幕需要人工校对：' + str(detail.get('path') or detail.get('label') or '生成字幕'))
    if item.get('vendorRecommendations'):
        notice('推荐工具：' + '、'.join(item['vendorRecommendations']))
    if command == 'convert':
        for log in item.get('logs') or []:
            # Published paths and validation appear in results. Core defaults
            # may not apply to the output's tracks or selected bitrate mode.
            if not str(log).startswith(('转换路径：', '输出校验通过：', '输出文件：',
                                        '参数：', '视频编码：', '引擎并发槽：')):
                for marker in (' 已解压到 ', ' 已安全解压到 ', ' 已通过 libarchive 安全解压到 '):
                    if marker in str(log):
                        log = str(log).partition(marker)[0] + marker.removesuffix('到 ')
                        break
                notice(log)
    if item.get('error'):
        from error_guidance import STEPS
        notice(item['error']['message'])
        for step in STEPS.get(item['error'].get('code'), []):
            notice('建议：' + step)


def _render_result(item, command):
    print(f"{item['input']}  {item['status']}")
    if item.get('platform'):
        print(f"  {item.get('title') or ''}  {item['platform']}  {item.get('mediaKind') or ''}")
    if item.get('author'):
        print(f"  作者 {item['author']}")
    if item.get('sourceFormat') and item.get('targetFormat'):
        print(f"  {item['sourceFormat'].upper()} → {item['targetFormat'].upper()}")
    elif item.get('targetFormat'):
        print(f"  输出格式 {item['targetFormat']}")
    if item.get('engine'):
        print(f"  路径引擎 {item['engine']}")
    if command == 'media.probe':
        for kind in ('video', 'audio'):
            for stream in item.get('streams', {}).get(kind) or []:
                print(f'  {kind}  {_stream_description(stream)}')
        for track in item.get('subtitleTracks') or []:
            print('  字幕轨 ' + ' · '.join(str(track[key]) for key in ('language', 'label', 'format', 'source')
                                         if track.get(key)))
    if item.get('imageCount'):
        print(f"  图片数量 {item['imageCount']}")
    for kind in ('video', 'audio'):
        stream = (item.get('selectedStreams') or {}).get(kind)
        if stream:
            if kind == 'audio':
                validation = item.get('validation') or {}
                if validation.get('hasAudio') is False:
                    continue
                if stream.get('type') == 'video':
                    if validation.get('hasAudio') is True:
                        print('  音频来自选中视频流' + ('  ' + validation['audioCodec']
                              if validation.get('audioCodec') else ''))
                    else:
                        print('  音频来源候选为选中视频流（是否含音轨尚未验证）')
                    continue
            label = '推荐流' if command == 'media.probe' else '实际选中'
            print(f'  {label} {kind}  {_stream_description(stream)}')
    authorization = item.get('authorization')
    if authorization:
        label = '已配置（有效性未验证）' if authorization.get('configured') else '未提供命令授权配置'
        print(f'  授权配置 {label}')
    _render_validation(item.get('validation'))
    if item.get('planned'):
        print(f"  计划 {json.dumps(item.get('plan'), ensure_ascii=False)}")
    for output in item.get('outputs') or []:
        print(f"  {output['path']}" + ('（目录）' if output.get('kind') == 'directory' else ''))
    _render_assets(item)


def render(payload, json_output):
    """Write one final envelope, or text results with diagnostics on stderr."""
    if json_output:
        print(json.dumps(payload, ensure_ascii=False))
        return
    command = payload['command']
    for item in payload['results']:
        if command == 'formats':
            if 'source' in item:
                availability = '可用' if item['available'] else '需要 ' + ', '.join(item['missingDependencies'])
                print(f"{item['source']} → {item['target']}  {item['level']}  {availability}")
                if item.get('engine'):
                    print(f"  路径引擎 {item['engine']}")
                if item.get('notes') and item['level'] in {'basic', 'vendor'}:
                    print(f"  {item['notes']}")
                if item.get('vendors'):
                    print('  推荐工具：' + '、'.join(item['vendors']))
            else:
                print(f"{item['format']}  {item['kind']}  {item['mode']}")
                if item.get('description'):
                    print(f"  {item['description']}")
        elif command == 'doctor':
            print(f"{item['input']}  {item.get('dependencyStatus', item['status'])}  {item.get('detail', '')}")
        else:
            _render_result(item, command)
        _render_diagnostics(item, command)
    if payload.get('error'):
        print(payload['error']['message'], file=sys.stderr)
    if payload.get('candidates'):
        values = [candidate.get('target', candidate.get('format', '')) for candidate in payload['candidates']]
        print('可选目标 ' + ', '.join(values), file=sys.stderr)
    if command == 'convert' or command.startswith('media.'):
        summary = payload['summary']
        print('汇总 ' + ' · '.join(f'{label} {summary[key]}' for key, label in (
            ('total', '总计'), ('succeeded', '成功'), ('skipped', '跳过'),
            ('failed', '失败'), ('cancelled', '取消'), ('notStarted', '未开始'))))
