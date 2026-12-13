"""Public, deterministic guidance. Never copy arbitrary exception text into diagnostics."""
import re

# Match the final failure, not earlier attempts in the log.
RULES = [
    ('multiple_sheets', 'input', r'多个非空工作表', '目标格式无法保留多张工作表', '请把每张表单独另存后分别转换，或选择支持多工作表的 XLSX。'),
    ('invalid_page', 'input', r'Bilibili 分 P 参数', 'B 站分集编号无效', '在作品页面选择存在的分集，重新复制带正确页码的链接。'),
    ('media_unavailable', 'parser', r'no (?:youtube|tiktok|weibo|channels|xiaohongshu|bilibili|twitter|kuaishou) (?:video|audio) streams? found|weibo render data is empty', '页面未提供可用媒体', '本次未找到可用的媒体地址，尚不能确定是否需要登录。'),
    ('archive_password', 'input', r'ZIP 成员已加密|ZIP 密码错误', '无法解密压缩包', '核对密码和加密方式，重新选择文件并输入密码。'),
    ('archive_safety', 'input', r'压缩比异常|不安全路径|解压后大小过大|压缩包成员过多|包含符号链接|包含链接文件', '压缩包未通过安全检查', '检查压缩包成员和解压大小，请来源方重新打包，不要关闭安全检查。'),
    ('image_limit', 'decode', r'图片像素数超过|图片帧数超过|decompression bomb', '图片规模超限', '使用图片编辑器缩小尺寸或分段导出动画。'),
    ('sheet_formula', 'input', r'XLSX 含未计算公式', '缺少公式计算结果', '在 Excel 或 LibreOffice 重新计算并保存，再上传工作簿。'),
    ('sheet_headers', 'input', r'XLSX 表头重复', '表格存在重复列名', '重命名重复列，或改用 CSV / TSV 以保留列位置。'),
    ('ebook_asset', 'decode', r'EPUB 图片资源缺失|EPUB 图片必须', '电子书图片资源不可用', '请将图片嵌入书内并检查章节引用，再导出 EPUB。'),
    ('engine_failed', 'convert', r'转换子进程异常退出|转换子进程未返回结果|ffmpeg 转换失败|libreoffice 转换失败|libreoffice 未生成输出文件', '转换程序未正常完成', '请检查输入是否完整、运行环境和资源限制；这不一定是缺少程序。'),
    ('dependency_unavailable', 'convert', r'缺少 (?:LibreOffice|Pillow|openpyxl|PyYAML|TOML|ebooklib|cairosvg|python-docx|markdown|reportlab|ffmpeg)', '转换组件不可用', '请检查运行服务所用环境中的转换组件。'),
    ('format_mismatch', 'input', r'文件内容与(?:输入格式|扩展名)不一致', '文件内容和格式不符', '请用原应用打开并重新导出文件，不要仅修改扩展名。'),
    ('invalid_structure', 'decode', r'文件结构损坏|XML 结构损坏|cannot identify image file', '无法读取文件结构', '请先在原应用中打开文件，确认完整后重新导出。'),
    ('pdf_locked', 'input', r'PDF.*(?:需要密码|已加密)', 'PDF 需要密码', '请用有权限的阅读器解锁并另存副本后再上传。'),
    ('subtitle_dependency', 'decode', r'简体中文转换依赖缺失', '无法转换为简体中文', '请在运行服务的 Python 环境安装 OpenCC 后重启，原字幕仍可使用。'),
    ('disk_full', 'storage', r'no space left on device|磁盘(?:可用)?空间不足|disk quota exceeded', '存储空间不足', '释放服务所在设备的空间，或选择空间充足的保存目录。'),
    ('storage_denied', 'storage', r'\[errno 13\]|read-only file system|输出目录不可写|permissionerror:', '文件或目录无法读写', '确认服务账号有文件读取权限，并换到可写的保存目录。'),
    ('file_missing', 'input', r'原始上传文件已被清理|no such file or directory: .*(?:/|\\\\).+\.\w+', '找不到任务文件', '检查文件是否已移动或清理，重新选择原文件。'),
    ('invalid_media', 'decode', r'invalid data found when processing input|moov atom not found', '媒体文件无法解码', '用播放器打开原文件，检查能否播放到结尾；必要时重新获取完整文件。'),
    ('upload_too_large', 'upload', r'\b413\b.*(?:large|大)|上传文件过大', '上传超过大小限制', '缩小文件或分批上传；单文件仍失败时请管理员核对网关和服务的上传上限。'),
    ('dns_failed', 'network', r'name resolution|name or service not known|getaddrinfo failed|err_name_not_resolved', '无法找到目标网站的网络地址', '核对链接域名；若地址正确，请检查运行服务的设备能否解析该域名。'),
    ('tls_interrupted', 'tls', r'unexpected_eof_while_reading|ssl_eof_error', '安全连接意外中断', '检查服务所在网络和代理是否稳定，不要关闭证书校验。'),
    ('gateway_timeout', 'network', r'(?:http[ /:]*)?504 gateway timeout', '网关等待超时', '先到任务中心确认任务是否仍在运行，避免重复提交。'),
    ('archive_password', 'input', r'bad password for file|password required|压缩包密码错误', '压缩包需要正确的密码', '用解压软件确认密码后，重新选择文件并输入密码。'),
    ('damaged_archive', 'decode', r'bad crc-32|badzipfile|file is not a zip file', '压缩结构无法读取', '检查文件是否下载完整、所有分卷是否齐全，不要仅修改扩展名。'),
]

LABELS = {'storage':'读写文件', 'input':'检查输入', 'upload':'上传文件', 'decode':'读取文件内容',
          'network':'连接服务', 'tls':'建立安全连接', 'auth':'检查访问权限', 'parser':'识别内容',
          'browser_page':'读取网页', 'browser_capture_page':'读取网页', 'normalization':'检查链接', 'browser_capture':'读取网页', 'http':'请求平台', 'download':'下载文件',
          'convert':'转换文件', 'pdf':'解析 PDF', 'media':'获取媒体', 'web_archive':'保存网页'}
STEPS = {
    'file_missing': ['原文件已清理时，直接点击重新执行无法恢复文件，请重新上传。'],
    'disk_full': ['先清理或更换服务端输出目录，再到环境检查确认可用空间。'],
    'storage_denied': ['若使用远程服务，请管理员检查保存目录权限；修改浏览器下载目录无效。'],
    'proxy_connect_rejected': ['确认运行服务的设备上代理正在运行，地址和端口与代理软件一致。'],
    'network_timeout': ['先打开原链接，若网页可访问，请在设置中检查服务到平台的连接。'],
    'operation_timeout': ['先检查任务中心，避免重复提交；大文件可用小样本定位问题。'],
    'content_unavailable': ['打开原分享链接，确认内容仍公开且未过期，再复制新的作品链接。'],
    'download_size_exceeded': ['选择较低清晰度；仍超限时请管理员确认单个文件的下载限制。'],
    'resource_unverified': ['请核对作品链接，重新解析后确认标题和时长与原作品一致。'],
    'browser_unavailable': ['在设置中重新检查浏览器解析状态，请管理员确认运行服务的账号能启动浏览器。'],
    'verification_required': ['在原平台打开同一作品，按页面提示完成验证。', '如使用平台授权，请在设置中更新对应平台的登录态，再重新解析。'],
    'authentication_required': ['确认账号能在原平台打开作品。', '在设置 → 平台授权配置中更新登录态。'],
    'rate_limited': ['暂停批量请求，等待平台解除限制后先试一条链接。'],
    'tls_certificate_error': ['核对服务设备的日期和时间。', '请管理员检查证书有效期和代理的受信任证书，不要关闭校验。'],
    'network_unavailable': ['检查运行服务的设备能否访问目标网站。', '若仅某个平台失败，请检查该平台与代理连接。'],
    'dependency_unavailable': ['打开环境检查，确认当前功能依赖的程序是否可用。', '安装缺失组件后重启服务。'],
    'parser_failed': ['打开原链接确认内容仍可访问。', '如果只有这条失败，重新复制作品分享链接；仍失败请提供诊断编号。'],
    'quality_unavailable': ['重新解析原链接，选择当前可用的清晰度。'],
    'upstream_access_rejected': ['在原平台确认访问权限。拒绝访问不一定是登录过期，请勿连续重试。'],
    'unknown_error': ['先确认原文件或链接可用。', '如仍失败，请提供诊断编号和复现步骤，不要发送账号凭据。'],
}


def specific_failure(raw):
    last = raw.strip().splitlines()[-1] if raw.strip() else ''
    for code, stage, pattern, title, message in RULES:
        if re.search(pattern, last, re.I):
            action, label = ('reselect', '重新选择') if stage in ('input','decode','upload') else ('logs', '查看运行记录')
            if code == 'dependency_unavailable':
                action, label = 'health', '检查运行环境'
            return dict(code=code, stage=stage, title=title, message=message, action=action,
                        actionLabel=label, category=stage, retryable=code in ('dns_failed','tls_interrupted'))
    return None


def guidance(info, kind='', trace=''):
    data = dict(info)
    code = data.get('code', 'unknown_error')
    stage = data.get('stage') or data.get('category')
    data['stageLabel'] = LABELS.get(stage, LABELS.get(kind, '具体阶段未确定'))
    data['impact'] = '本次操作未确认完成，请先检查已有结果。'
    if kind in ('convert', 'pdf', 'web_archive'):
        data['impact'] = '当前任务未确认产出有效文件，请勿将中间文件作为最终结果。'
    elif kind == 'media':
        data['impact'] = '尚未确认取得完整媒体，其他作品的任务不受影响。'
    steps = list(STEPS.get(code, []))
    platform = data.get('platform')
    if code == 'upstream_access_rejected' and platform == 'bilibili':
        steps.append('B 站拒绝请求时，可先在设置中检查 B 站连接；首页返回 412 不等于作品已删除。')
    if code == 'verification_required' and platform in ('youtube', 'douyin'):
        name = 'YouTube' if platform == 'youtube' else '抖音'
        steps[0] = f'用浏览器打开同一条{name}作品，按平台提示完成验证。'
    if code == 'unknown_error':
        data['title'] = '尚未确定失败原因'
    if data.get('retryAfter'):
        steps.insert(0, f"请至少等待 {data['retryAfter']} 秒后再试。")
    data['steps'] = steps or ['请按上方提示处理；若仍失败，请提供诊断编号和复现步骤。']
    data['possibleCauses'] = {
        'tls_interrupted': ['服务所在网络连接不稳定', '代理或目标网站提前关闭连接'],
        'network_timeout': ['网络响应缓慢', '目标网站暂时繁忙'],
        'parser_failed': ['页面内容不完整', '平台页面结构变化'],
        'dns_failed': ['域名填写有误', '服务所在网络的域名解析异常'],
    }.get(code, [])
    if data.get('action') == 'auth':
        data['actionLabel'] = '前往授权设置'
    safe_code = code if re.fullmatch('[a-z_]{1,64}', str(code)) else 'unknown_error'
    ref = trace if re.fullmatch('[a-f0-9]{32}', str(trace)) else ''
    data['diagnostic'] = f"阶段：{data['stageLabel']}；错误码：{safe_code}" + (f"；编号：{ref}" if ref else '')
    return data


PLATFORMS = {
    'douyin': ('抖音', '从作品分享菜单重新复制链接，检查是否跳到了验证页或作者主页。'),
    'bilibili': ('B 站', '检查 BV 号和分 P 页码；互动视频请确认当前节点能播放。'),
    'kuaishou': ('快手', '确认分享页打开的是目标作品而非直播或作者页，再复制作品链接。'),
    'xiaohongshu': ('小红书', '从原笔记重新分享，保留完整链接参数；图文笔记不一定有视频。'),
    'weibo': ('微博', '确认原微博仍可查看，转发内容请打开原帖再复制链接。'),
    'channels': ('微信视频号', '在微信内确认原视频可播放，重新复制视频号作品链接；仅微信内可见的页面可能无法在网页打开。'),
    'youtube': ('YouTube', '检查视频是否有地区、年龄或账号限制；播放列表请改用单个视频链接。'),
    'tiktok': ('TikTok', '检查运行服务所在地区能否访问该作品，确认链接打开的是单条视频。'),
    'twitter_x': ('X', '打开原帖确认含有媒体；引用帖请尝试打开被引用的原始帖子。'),
}

ENGINES = {
    'pillow': ('图片转换', '用看图工具完整打开原图，检查尺寸、动画帧数及目标格式是否支持透明通道。'),
    'ffmpeg': ('音视频转换', '确认文件能播放到结尾，并检查所需音轨或画面是否存在；自定义编码参数可先恢复默认。'),
    'python/openpyxl': ('数据表格', '核对列名、分隔符和文件编码；含公式的工作簿请先重新计算并保存。'),
    'python-archive': ('压缩包', '用压缩软件测试完整性，确认所有分卷齐全；不要关闭解压安全限制。'),
    'python-docx/libreoffice': ('Office 文档', '用办公软件打开副本，检查加密、字体和兼容模式，再另存为新版格式。'),
    'python-docx/markdown/reportlab': ('轻文档', '检查正文编码和嵌入资源，确认目标格式支持原有图文结构。'),
    'ebooklib': ('电子书', '在阅读器中确认目录、章节及书内图片能打开，再重新导出 EPUB。'),
    'cairosvg': ('矢量图', '检查 SVG 画布尺寸和 XML 结构，请嵌入所需图片并移除外部引用。'),
    'local': ('字幕转换', '检查字幕编码、时间戳和每段起止顺序，另存为 UTF-8 后再试。'),
    'vendor-only': ('专业格式', '此路径仅提供工具建议，请使用推荐软件导出。'),
}


def platform_for_link(link):
    # History rendering must not resolve redirects or make network calls.
    from urllib.parse import urlsplit
    from fetchers.registry import get_registered_adapters
    match = re.search(r'https?://[^\s]+', str(link or ''), re.I)
    if not match:
        return None
    try:
        host = urlsplit(match.group()).hostname or ''
    except ValueError:
        return None
    for adapter in get_registered_adapters():
        for domain in (*adapter.supported_hosts, *getattr(adapter, 'short_link_hosts', ())):
            if host == domain or host.endswith('.' + domain):
                return adapter.platform_name
    return None


def contextual(info, *, platform=None, source=None, target=None):
    data = dict(info)
    steps = list(info.get('steps') or [])
    if platform in PLATFORMS:
        label, hint = PLATFORMS[platform]
        data.update(platform=platform, platformLabel=label)
        if info.get('code') in {'parser_failed', 'media_unavailable', 'content_unavailable',
                                'unknown_error', 'resource_invalid', 'resource_unverified',
                                'unsupported_link_variant', 'upstream_access_rejected'}:
            steps.insert(0, f'{label}：{hint}')
    if source and target:
        from converters.registry import find_capability
        cap = find_capability(source, target)
        if cap and cap.engine in ENGINES:
            label, hint = ENGINES[cap.engine]
            data.update(engine=cap.engine, engineLabel=label)
            if data.get('code') in {'unknown_error', 'invalid_structure', 'invalid_media', 'operation_timeout', 'engine_failed'}:
                steps.insert(0, f'{label}（{cap.source.upper()} → {cap.target.upper()}）：{hint}')
    data['steps'] = list(dict.fromkeys(steps))
    return data


def summarize_batches(tasks):
    groups = {}
    for task in tasks:
        payload = task.get('payload') or {}
        key = payload.get('batchId')
        if not key or payload.get('retryOf'):
            continue
        stats = groups.setdefault(key, {'total': 0, 'counts': {}, 'errors': {}, 'expected': payload.get('batchSize')})
        stats['total'] += 1
        state = task.get('outcome') or task['status']
        counts = stats['counts']
        counts[state] = counts.get(state, 0) + 1
        if state in ('failed', 'needs_action', 'partial'):
            code = (task.get('errorInfo') or {}).get('code') or ('attachment' if state == 'partial' else 'unknown_error')
            errors = stats['errors']
            errors[code] = errors.get(code, 0) + 1
    return groups
