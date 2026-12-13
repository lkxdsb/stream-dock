(function () {
  const convertList = document.getElementById('convertTaskList');
  const convertEmpty = document.getElementById('convertTaskEmpty');
  const downloadingTasks = document.getElementById('downloadingTasks');
  const completedTasks = document.getElementById('completedTasks');
  const downloadingEmpty = document.getElementById('downloadingEmpty');
  const completedEmpty = document.getElementById('completedEmpty');
  const detailLayer = document.getElementById('taskDetailLayer');
  const detailTitle = document.getElementById('taskDetailTitle');
  const detailContent = document.getElementById('taskDetailContent');
  const detailFooter = document.getElementById('taskDetailFooter');
  const mediaTaskSearch = document.getElementById('mediaTaskSearch');
  const mediaTaskStatusFilter = document.getElementById('mediaTaskStatusFilter');
  const mediaFinishedSummary = document.getElementById('mediaFinishedSummary');
  const convertTaskSearch = document.getElementById('convertTaskSearch');
  const convertTaskStatusFilter = document.getElementById('convertTaskStatusFilter');
  const pauseMediaTasks = document.getElementById('pauseMediaTasks');
  const resumeMediaTasks = document.getElementById('resumeMediaTasks');
  const POLL_MS = 3500;
  const MEDIA_FINISHED_PREVIEW_LIMIT = 3;
  let timer = null;
  let lastPresentedMediaTaskKey = '';
  let currentDetailTaskId = '';
  let latestMediaTasks = [];
  const batchStats = { media: {}, convert: {} };

  function batchSummary(kind, id) {
    const stats = batchStats[kind][id];
    if (!stats) return '';
    const labels = { completed: '成功', partial: '部分成功', needs_action: '需要处理',
      failed: '失败', pending: '排队', running: '进行中', cancelled: '取消', skipped: '跳过' };
    const counts = Object.entries(stats.counts).map(([key, count]) => (labels[key] || key) + ' ' + count);
    if (stats.expected > stats.total) counts.push('记录已清理 ' + (stats.expected - stats.total));
    return counts.join(' · ');
  }
  let latestConvertTasks = [];
  let mediaQueuePaused = false;
  let refreshPromise = null;
  let detailReturnFocus = null;

  function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch]));
  }

  function mediaCoverSrc(value) {
    const raw = String(value || '').trim();
    if (!raw) return '';
    if (raw.startsWith('data:') || raw.startsWith('blob:') || raw.startsWith('/')) return raw;
    const normalized = raw.startsWith('//') ? `https:${raw}` : raw;
    if (/^https?:\/\//i.test(normalized)) {
      return `/api/media/cover-proxy?url=${encodeURIComponent(normalized)}`;
    }
    return normalized;
  }

  function mediaLocalAssetSrc(taskId, path) {
    const raw = String(path || '').trim();
    if (!taskId || !raw) return '';
    return `/api/media/tasks/${encodeURIComponent(taskId)}/asset?path=${encodeURIComponent(raw)}`;
  }

  function cssEscape(value) {
    if (window.CSS?.escape) return CSS.escape(String(value || ''));
    return String(value || '').replace(/["\\]/g, '\\$&');
  }

  function fileLabel(value) {
    return String(value || '').split(/[\\/]/).pop() || '字幕文件';
  }

  function statusLabel(status) {
    return status === 'pending' ? '等待中'
      : status === 'running' ? '处理中'
        : status === 'completed' ? '已完成'
          : status === 'failed' ? '失败'
            : status === 'skipped' ? '已跳过'
              : status === 'cancelled' ? '已取消'
                : status || '未知';
  }

  function subtitleJob(task) {
    const job = task?.result?.subtitleJob;
    return job && typeof job === 'object' ? job : {};
  }

  function subtitleJobActive(task) {
    return ['pending', 'running'].includes(String(subtitleJob(task).status || ''));
  }

  function subtitleJobLabel(task) {
    const job = subtitleJob(task);
    const status = String(job.status || '');
    if (status === 'pending') return '字幕等待后台识别';
    if (status === 'running') return '字幕正在后台识别';
    if (status === 'completed') return job.message || '字幕已生成';
    if (status === 'unavailable') return job.message || '未生成字幕（视频可用）';
    if (status === 'failed' || status === 'interrupted') return job.message || '字幕识别未完成（视频可用）';
    if (status === 'skipped') return job.message || '已跳过字幕';
    return '';
  }

  function stageLabel(task) {
    if (task.outcome === 'partial') {
      const missing = [task.result?.coverFailed && '封面',
        ['failed', 'unavailable', 'interrupted'].includes(subtitleJob(task).status) && '字幕'].filter(Boolean);
      return '部分成功 · 主文件已保存，' + missing.join('、') + '未保存';
    }
    if (task.outcome === 'needs_action') return '需要处理';
    if (task.status === 'pending' && mediaQueuePaused) return '队列已暂停';
    if (task.status === 'completed' && subtitleJobActive(task)) return '视频已下载';
    if (task.status !== 'running') return statusLabel(task.status);
    if (task.stage && !['处理中', '等待中'].includes(task.stage)) return task.stage;
    const log = String((task.logs || []).filter(Boolean).slice(-1)[0] || '').toLowerCase();
    if (log.includes('等待')) return '等待中';
    if (log.includes('校验') || log.includes('verify')) return '校验中';
    if (log.includes('合并') || log.includes('merge') || log.includes('mux')) return '合并中';
    if (log.includes('下载') || log.includes('download')) return '下载中';
    if (log.includes('转换') || log.includes('convert') || log.includes('ffmpeg')) return '转换中';
    if (log.includes('识别') || log.includes('解析') || log.includes('probe')) return '识别中';
    return '处理中';
  }

  function elapsedLabel(task) {
    const started = Date.parse(task.createdAt || '');
    const ended = ['completed', 'failed', 'cancelled', 'skipped'].includes(task.status)
      ? Date.parse(task.updatedAt || '')
      : Date.now();
    if (!Number.isFinite(started) || !Number.isFinite(ended)) return '';
    const seconds = Math.max(0, Math.round((ended - started) / 1000));
    if (seconds < 60) return `${seconds} 秒`;
    if (seconds < 3600) return `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`;
    return `${Math.floor(seconds / 3600)} 小时 ${Math.floor((seconds % 3600) / 60)} 分`;
  }

  function dateLabel(value) {
    const date = new Date(value || '');
    if (!Number.isFinite(date.getTime())) return '-';
    return new Intl.DateTimeFormat('zh-CN', {
      year: 'numeric', month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
    }).format(date);
  }

  function taskMeta(task) {
    const payload = task.payload || {};
    const result = task.result || {};
    return [
      payload.source && payload.target ? `${String(payload.source).toUpperCase()} → ${String(payload.target).toUpperCase()}` : '',
      result.platform || payload.platform || '',
      payload.outputType ? String(payload.outputType).toUpperCase() : '',
      payload.videoQuality || '',
      result.outputPath || payload.outputPath || '',
    ].filter(Boolean).join(' · ');
  }

  function taskDisplayTitle(task) {
    return task.result?.title || task.title || '本地任务';
  }

  function validationSummary(task) {
    const validation = task.result?.validation || {};
    if (!validation.valid) return '';
    const resolution = validation.width && validation.height ? `${validation.width}×${validation.height}` : '';
    const codecs = [validation.videoCodec, validation.audioCodec].filter(Boolean).join('/');
    return [resolution, codecs, validation.sizeLabel, '校验通过'].filter(Boolean).join(' · ');
  }

  function conversionComparisonSection(task) {
    if (task.kind !== 'convert') return '';
    const comparison = task.result?.comparison;
    if (!comparison) return '';
    if (!comparison.available) {
      return `<section class="task-detail-section"><h3>转换前后对比</h3><span>${escapeHtml(comparison.reason || '暂不可用')}</span></section>`;
    }
    if (comparison.kind === 'table') {
      const before = comparison.before || {};
      const after = comparison.after || {};
      const preview = (after.preview || []).map((row) => `<tr>${row.map((cell) => `<td>${escapeHtml(cell)}</td>`).join('')}</tr>`).join('');
      const headers = (after.headers || []).map((header) => `<th>${escapeHtml(header)}</th>`).join('');
      const workbookRows = (before.sheets > 1 || after.sheets > 1 || before.formulas || after.formulas || before.mergedRanges || after.mergedRanges || before.charts || after.charts)
        ? detailRow('工作簿结构', `工作表 ${before.sheets || 1}→${after.sheets || 1} · 公式 ${before.formulas || 0}→${after.formulas || 0} · 合并 ${before.mergedRanges || 0}→${after.mergedRanges || 0} · 图表 ${before.charts || 0}→${after.charts || 0}`)
        + detailRow('隐藏行列', `${before.hiddenRows || 0}/${before.hiddenColumns || 0} → ${after.hiddenRows || 0}/${after.hiddenColumns || 0}`) : '';
      return `<section class="task-detail-section"><h3>转换前后对比 · 表格</h3><div class="task-detail-grid">${detailRow('转换前', `${before.rows || 0} 行 × ${before.columns || 0} 列`)}${detailRow('转换后', `${after.rows || 0} 行 × ${after.columns || 0} 列`)}${detailRow('行列变化', `${comparison.rowDelta >= 0 ? '+' : ''}${comparison.rowDelta || 0} 行 · ${comparison.columnDelta >= 0 ? '+' : ''}${comparison.columnDelta || 0} 列`)}${detailRow('列结构', comparison.schemaChanged ? '已变化' : '保持一致')}${detailRow('预览区变化', `${comparison.changedPreviewCells || 0} 个单元格`)}${workbookRows}</div>${headers ? `<div class="conversion-table-preview"><table><thead><tr>${headers}</tr></thead><tbody>${preview}</tbody></table></div>` : ''}</section>`;
    }
    if (comparison.kind === 'text') {
      const before = comparison.before || {};
      const after = comparison.after || {};
      const previewNote = comparison.previewTruncated
        ? `差异预览仅展示前 ${Math.max(before.sampleCharacters || 0, after.sampleCharacters || 0).toLocaleString()} 字符${comparison.diffTruncated ? '，且差异行已截断' : ''}；全文变化由内容摘要判定。`
        : (comparison.diffTruncated ? '差异行过多，当前仅展示前 120 行。' : '已比较全部可提取文本。');
      const emptyDiff = comparison.contentChanged
        ? '全文内容已变化，差异位于当前预览范围之外。'
        : '全部可提取文本内容一致。';
      return `<section class="task-detail-section"><h3>转换前后对比 · 文本</h3><div class="task-detail-grid">${detailRow('转换前', `${before.lines || 0} 行 · ${before.characters || 0} 字符`)}${detailRow('转换后', `${after.lines || 0} 行 · ${after.characters || 0} 字符`)}${detailRow('全文内容摘要', comparison.contentChanged ? '已变化' : '一致')}${detailRow('行变化（预览内）', `+${comparison.addedLines || 0} / -${comparison.removedLines || 0}`)}</div><p class="task-detail-note">${escapeHtml(previewNote)}</p><pre class="task-detail-logs conversion-diff">${escapeHtml((comparison.diff || []).join('\n') || emptyDiff)}</pre></section>`;
    }
    const before = comparison.before || {};
    const after = comparison.after || {};
    const label = comparison.kind === 'image' ? '图片' : '音视频';
    const preview = `<img class="conversion-media-preview" src="/api/convert/tasks/${encodeURIComponent(task.id)}/preview" alt="转换结果预览" loading="lazy" />`;
    const beforeText = comparison.kind === 'image' ? `${before.width || '-'}×${before.height || '-'} · ${before.mode || '-'} · ${before.frames || 1} 帧` : `${before.durationSeconds || 0} 秒 · ${before.format || '-'}`;
    const afterText = comparison.kind === 'image' ? `${after.width || '-'}×${after.height || '-'} · ${after.mode || '-'} · ${after.frames || 1} 帧` : `${after.durationSeconds || 0} 秒 · ${after.format || '-'}`;
    return `<section class="task-detail-section"><h3>转换前后对比 · ${label}</h3>${preview}<div class="task-detail-grid">${detailRow('转换前', beforeText)}${detailRow('转换后', afterText)}${detailRow('视频编码', after.videoCodec || '')}${detailRow('音频编码', after.audioCodec || '')}</div></section>`;
  }

  function compactActivity(task) {
    if (task.status === 'completed' && subtitleJobActive(task)) {
      return subtitleJob(task).message || '视频已可用，字幕正在后台识别';
    }
    if (task.status !== 'running') return statusLabel(task.status);
    const lines = (task.logs || []).flatMap((item) => String(item || '').split('\n'))
      .map((item) => item.replace(/^\[douyin-fetch\]\s*/, '').trim())
      .filter((item) => item && !item.startsWith('http'));
    const value = lines.slice(-1)[0] || task.stage || stageLabel(task);
    return value.length > 110 ? `${value.slice(0, 107)}...` : value;
  }

  function filterTasks(tasks, searchControl, statusControl) {
    const query = String(searchControl?.value || '').trim().toLowerCase();
    const status = statusControl?.value || 'all';
    return tasks.filter((task) => {
      if (status !== 'all' && task.status !== status) return false;
      if (!query) return true;
    const result = task.result || {};
    const payload = task.payload || {};
      const haystack = [
        task.title, task.status, task.stage, task.error,
        result.title, result.platform, result.author, result.outputPath, result.finalUrl, result.coverUrl,
        payload.link, payload.filename, payload.source, payload.target, payload.outputType, payload.videoQuality, payload.outputPath,
        ...(Array.isArray(task.logs) ? task.logs : []),
      ]
        .filter(Boolean).join(' ').toLowerCase();
      return haystack.includes(query);
    });
  }

  function renderMediaFinished() {
    const finished = latestMediaTasks.filter((task) => ['completed', 'failed', 'skipped', 'cancelled'].includes(task.status));
    const filtered = filterTasks(finished, mediaTaskSearch, mediaTaskStatusFilter);
    const hasSearch = Boolean(String(mediaTaskSearch?.value || '').trim());
    const hasStatusFilter = (mediaTaskStatusFilter?.value || 'all') !== 'all';
    const shouldPreview = !hasSearch && !hasStatusFilter && filtered.length > MEDIA_FINISHED_PREVIEW_LIMIT;
    const visible = shouldPreview ? filtered.slice(0, MEDIA_FINISHED_PREVIEW_LIMIT) : filtered;
    if (completedEmpty) {
      completedEmpty.textContent = (hasSearch || hasStatusFilter)
        ? '没有符合条件的记录。'
        : '还没有完成记录。';
    }
    render(completedTasks, completedEmpty, visible);
    showMediaBatches(completedTasks, visible);
    if (mediaFinishedSummary) {
      if (!finished.length) {
        mediaFinishedSummary.textContent = '';
      } else if (shouldPreview) {
        mediaFinishedSummary.textContent = `默认展示最近 ${MEDIA_FINISHED_PREVIEW_LIMIT} 条，共 ${filtered.length} 条历史；搜索或筛选可查看全部记录。`;
      } else {
        mediaFinishedSummary.textContent = `当前显示 ${filtered.length} 条，共 ${finished.length} 条历史。`;
      }
    }
  }

  function renderConvertTasks() {
    const filtered = filterTasks(latestConvertTasks, convertTaskSearch, convertTaskStatusFilter);
    const hasSearch = Boolean(String(convertTaskSearch?.value || '').trim());
    const hasStatusFilter = (convertTaskStatusFilter?.value || 'all') !== 'all';
    if (convertEmpty) {
      convertEmpty.textContent = (hasSearch || hasStatusFilter)
        ? '没有符合条件的转换任务。'
        : '当前没有转换任务。批量转换或单文件转换完成后会显示在这里。';
    }
    render(convertList, convertEmpty, filtered);
    const batches = new Map();
    filtered.forEach((task) => {
      const batchId = String(task.payload?.batchId || '');
      if (!batchId || task.payload?.retryOf) return;
      if (!batches.has(batchId)) batches.set(batchId, []);
      batches.get(batchId).push(task);
    });
    Array.from(batches.entries()).reverse().forEach(([batchId, members]) => {
      const successful = latestConvertTasks.filter((task) => task.payload?.batchId === batchId && !task.payload?.retryOf && task.status === 'completed' && task.result?.artifact);
      const summary = document.createElement('article');
      summary.className = 'task-card task-batch-summary';
      const params = successful.map((task) => `taskId=${encodeURIComponent(task.id)}`).join('&');
      summary.innerHTML = `<div class="task-body"><div class="task-title">批次 ${escapeHtml(batchId.slice(0, 8))}</div><div class="task-meta">${escapeHtml(batchSummary('convert', batchId))} · ${successful.length} 个可下载</div></div><div class="task-actions">${successful.length ? `<a class="task-detail-action primary" href="/api/convert/tasks/download?${params}">重新打包本批次</a>` : '<span>暂无可打包结果</span>'}</div>`;
      convertList.prepend(summary);
    });
  }

  function sourceLabel(task) {
    const payload = task.payload || {};
    return payload.link || payload.filename || (payload.source && payload.target
      ? `${String(payload.source).toUpperCase()} → ${String(payload.target).toUpperCase()}`
      : '-');
  }

  function errorPresentation(rawError, structured) {
    if (structured && structured.message) {
      return {
        title: structured.title || '任务未完成',
        hint: structured.message,
        action: structured.action || 'logs',
        actionLabel: structured.actionLabel || '查看运行记录',
      };
    }
    const error = String(rawError || '').trim();
    const lowered = error.toLowerCase();
    if (!error) return { title: '任务未完成', hint: '这次没有拿到完整结果，可以重新提交链接，或打开运行记录查看原因。', action: 'logs', actionLabel: '查看运行记录' };
    if (lowered.includes('timeout') || error.includes('超时')) {
      return { title: '处理超时', hint: '平台响应较慢或文件较大，可以稍后重新执行。', action: 'retry', actionLabel: '重新执行' };
    }
    if (error.includes('登录') || lowered.includes('cookie') || error.includes('权限')) {
      return { title: '当前内容需要登录或权限', hint: '打开高级选项，确认浏览器登录态或补充 Cookie 后重试。', action: 'openAdvanced', actionLabel: '打开高级选项' };
    }
    if (lowered.includes('ffmpeg') || lowered.includes('mineru') || error.includes('引擎') || error.includes('依赖')) {
      return { title: '本地依赖不可用', hint: '打开本地环境状态，检查 FFmpeg、PDF 引擎或转换依赖。', action: 'health', actionLabel: '检查本地环境' };
    }
    if (error.includes('不支持') || error.includes('无法识别') || error.includes('未识别') || lowered.includes('unsupported')) {
      return { title: '暂不支持当前链接', hint: '请粘贴抖音、B站、快手、小红书、微博、视频号、YouTube、TikTok 或 X 的媒体分享链接。', action: 'capability', actionLabel: '查看支持平台' };
    }
    if (error.includes('磁盘') || lowered.includes('no space')) {
      return { title: '磁盘空间不足', hint: '清理空间或更换输出目录后再次执行。', action: 'settings', actionLabel: '打开保存设置' };
    }
    if (error.includes('格式') || error.includes('内容与')) {
      return { title: '文件格式校验失败', hint: '文件扩展名与真实内容可能不一致，请重新选择源文件。', action: 'reselect', actionLabel: '重新选择文件' };
    }
    if (error.includes('取消')) {
      return { title: '任务已取消', hint: '任务记录已保留，可以重新提交。', action: 'retry', actionLabel: '重新提交' };
    }
    if (error.includes('网络') || lowered.includes('connection') || lowered.includes('http')) {
      return { title: '网络连接失败', hint: '请检查网络后重新执行；平台临时资源链接也可能已经失效。', action: 'retry', actionLabel: '重新执行' };
    }
    return { title: '这次没有成功完成', hint: '可以换一个链接、稍后重试，或打开运行记录查看最后停在哪一步。', action: 'logs', actionLabel: '查看运行记录' };
  }

  async function retryTask(task) {
    const response = await fetch(`/api/tasks/${encodeURIComponent(task.id)}/retry`, { method: 'POST' });
    const data = await response.json();
    if (!response.ok || !data.success) throw new Error(data.error || '重新执行失败');
    closeDetail();
    window.StreamDockUI?.showToast?.('已重新加入任务队列');
    if (task.kind === 'media') document.querySelector('[data-use-tab="downloading"]')?.click();
    await refresh();
  }

  function runFailureAction(task, action) {
    if (!action || action === 'logs') {
      detailContent?.querySelector('.task-detail-logs')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
      return;
    }
    if (action === 'retry') {
      if (task.kind === 'media' || task.kind === 'convert') {
        retryTask(task).catch((error) => window.StreamDockUI?.showToast?.(error.message || '重新执行失败'));
        return;
      }
      closeDetail();
      const route = task.kind === 'pdf' ? '/pdf#workbench' : '/convert#workbench';
      const focus = task.kind === 'pdf' ? '#pdfPickButton' : '#convertPickButton';
      window.StreamDockUI?.schedulePageAction?.(route, { focus });
      return;
    }
    if (action === 'auth') {
      closeDetail();
      window.StreamDockUI?.schedulePageAction?.('/use#settings', { scroll: '#mediaAuthPlatform' });
      return;
    }
    if (action === 'reselect' && task.kind === 'media') {
      closeDetail();
      window.StreamDockUI?.schedulePageAction?.('/use#parse', { focus: '#link' });
      return;
    }
    if (action === 'openAdvanced') {
      closeDetail();
      window.StreamDockUI?.schedulePageAction?.('/use#parse', { openAdvanced: true });
      return;
    }
    if (action === 'health') {
      closeDetail();
      const target = task.kind === 'pdf' ? '/pdf#workbench' : task.kind === 'convert' ? '/convert#settings' : '/use#settings';
      const scroll = task.kind === 'pdf' ? '.pdf-engine-card,#pdfHealth' : '.system-health-card';
      window.StreamDockUI?.schedulePageAction?.(target, { scroll });
      return;
    }
    if (action === 'settings') {
      closeDetail();
      const target = task.kind === 'convert' ? '/convert#settings' : task.kind === 'pdf' ? '/pdf#workbench' : '/use#settings';
      const scroll = task.kind === 'convert' ? '.convert-settings-card,.settings-form' : task.kind === 'pdf' ? '.pdf-fields' : '.settings-form';
      window.StreamDockUI?.schedulePageAction?.(target, { scroll });
      return;
    }
    if (action === 'reselect') {
      closeDetail();
      const route = task.kind === 'pdf' ? '/pdf#workbench' : '/convert#workbench';
      const focus = task.kind === 'pdf' ? '#pdfPickButton' : '#convertPickButton';
      window.StreamDockUI?.schedulePageAction?.(route, { focus });
      return;
    }
    if (action === 'capability') {
      closeDetail();
      if (task.kind === 'convert') window.StreamDockUI?.schedulePageAction?.('/convert#matrix', { scroll: '.convert-world-card' });
      else window.StreamDockUI?.navigateWithTransition?.('/platforms');
      return;
    }
  }

  function detailRow(label, value, useCode) {
    if (!value) return '';
    const tag = useCode ? 'code' : 'strong';
    return `<div class="task-detail-row"><span>${escapeHtml(label)}</span><${tag}>${escapeHtml(value)}</${tag}></div>`;
  }

  function additionalDetailRows(task) {
    const payload = task.payload || {};
    const result = task.result || {};
    const rows = [];
    const add = (label, value, useCode = false) => {
      if (value === undefined || value === null || value === '') return;
      rows.push(detailRow(label, typeof value === 'object' ? JSON.stringify(value, null, 2) : String(value), useCode));
    };
    add('源链接', payload.link || result.sourceUrl, true);
    add('最终链接', result.finalUrl, true);
    add('封面链接', result.coverUrl, true);
    add('媒体类型', result.mediaKind || result.contentType || payload.contentType);
    add('处理策略', result.captureStrategy || result.capture_strategy || result.resolveMethod || result.resolve_method);
    add('返回码', result.returncode);
    add('标准输出', result.stdout, true);
    add('错误输出', result.stderr, true);
    return rows.join('');
  }

  function mediaAssetsSection(task) {
    if (task.kind !== 'media') return '';
    const result = task.result || {};
    const assets = result.assets || {};
    const subtitles = Array.isArray(assets.subtitles) ? assets.subtitles : [];
    const subtitleDetails = Array.isArray(assets.subtitleDetails) ? assets.subtitleDetails : [];
    const subtitleTracks = Array.isArray(result.subtitleTracks) ? result.subtitleTracks : [];
    const images = Array.isArray(assets.images) ? assets.images : [];
    const coverFile = assets.cover || '';
    const coverUrl = result.coverUrl || '';
    const subtitleCount = Number(result.subtitleCount || subtitleTracks.length || subtitles.length || 0);
    if (!result.title && !result.author && !coverUrl && !coverFile && subtitleCount <= 0 && !images.length) return '';
    const isImages = result.mediaKind === 'images' || images.length > 0;
    const imageGallery = images.length
      ? `<div class="media-image-gallery">${images.map((path, index) => `<figure><img src="${escapeHtml(mediaLocalAssetSrc(task.id, path))}" alt="图片 ${index + 1}" loading="lazy"><figcaption>第 ${index + 1} 张</figcaption></figure>`).join('')}</div>`
      : '';
    const subtitleTrackLabel = subtitleTracks
      .slice(0, 4)
      .map((track) => [track.language, track.label || track.name || track.source].filter(Boolean).join(' · '))
      .filter(Boolean)
      .join('\n');
    const subtitleDetailLabel = subtitleDetails
      .map((item) => [item.source, item.quality, item.path].filter(Boolean).join(' · '))
      .filter(Boolean)
      .join('\n');
    return `<section class="task-detail-section media-assets-preview">
      <h3>${isImages ? '图文图片集' : '视频信息与资产'}</h3>
      ${imageGallery}
      <div class="media-asset-layout">
        <div class="media-asset-cover">${coverFile || coverUrl ? `<img src="${escapeHtml(coverFile ? mediaLocalAssetSrc(task.id, coverFile) : mediaCoverSrc(coverUrl))}" alt="视频封面" loading="lazy">` : '<span>暂无封面</span>'}</div>
        <div class="task-detail-grid">
          ${detailRow('标题', result.title || task.title || '')}
          ${detailRow('作者', result.author || '')}
          ${detailRow('源封面', coverUrl ? '可预览' : '')}
          ${detailRow('封面', coverFile ? '已保存' : (coverUrl ? '可预览，未保存' : '未发现'))}
          ${detailRow(isImages ? '图片状态' : '视频状态', result.outputPath ? (isImages ? `${images.length || result.imageCount || 0} 张已保存，ZIP 已生成` : '已下载，可立即打开') : '')}
          ${detailRow('字幕处理', subtitleJobLabel(task))}
          ${detailRow('字幕轨', subtitleCount > 0 ? `${subtitleCount} 条` : '未发现')}
          ${detailRow('字幕信息', subtitleTrackLabel, true)}
          ${detailRow('字幕来源', subtitleDetailLabel, true)}
          ${detailRow('封面文件', coverFile, true)}
          ${subtitles.length ? detailRow('字幕文件', subtitles.join('\\n'), true) : ''}
        </div>
      </div>
    </section>`;
  }

  function subtitleProgressSection(task) {
    // A failed download may carry an unavailable subtitleJob too. Never tell
    // the user that its video is ready merely because that job is present.
    if (task.kind !== 'media' || task.status !== 'completed' || !task.result?.outputPath) return '';
    const job = subtitleJob(task);
    const label = subtitleJobLabel(task);
    if (!label || ['not_requested', 'skipped'].includes(String(job.status || ''))) return '';
    const active = subtitleJobActive(task);
    return `<section class="task-detail-section subtitle-job-section is-${escapeHtml(job.status || 'unknown')}">
      <h3>字幕处理（独立后台任务）</h3>
      <div class="subtitle-job-summary">
        <div><strong>${escapeHtml(label)}</strong><span>视频文件已经完成，不需要等待字幕识别即可打开。</span></div>
        <em>${active ? '后台处理中' : escapeHtml(job.status === 'completed' ? '已完成' : '视频不受影响')}</em>
      </div>
      ${active ? '<div class="task-progress-track indeterminate"><i></i></div>' : ''}
      ${job.error ? `<div class="subtitle-job-note">${escapeHtml(job.error)}</div>` : ''}
    </section>`;
  }

  function taskProgressSection(task) {
    if (!['pending', 'running'].includes(task.status)) return '';
    const numeric = Number(task.progress);
    const hasProgress = Number.isFinite(numeric);
    const width = hasProgress ? Math.max(2, Math.min(100, numeric)) : 0;
    const label = hasProgress ? `${Math.round(width)}%` : '正在处理';
    return `<section class="task-detail-section">
      <h3>处理进度</h3>
      <div class="task-detail-progress">
        <div class="task-progress-track ${hasProgress ? '' : 'indeterminate'}"><i style="${hasProgress ? `width:${width}%` : ''}"></i></div>
        <span>${escapeHtml(label)} · ${escapeHtml(compactActivity(task) || stageLabel(task))}</span>
      </div>
    </section>`;
  }

  async function postPath(endpoint, path) {
    const form = new FormData();
    form.append('path', path);
    const response = await fetch(endpoint, { method: 'POST', body: form });
    const data = await response.json();
    if (!response.ok || !data.success) throw new Error(data.error || '操作失败');
    return data;
  }

  function bindAction(button, handler) {
    if (!button) return;
    button.addEventListener('click', async (event) => {
      event.stopPropagation();
      const original = button.textContent;
      button.disabled = true;
      try {
        await handler();
      } catch (error) {
        window.StreamDockUI?.showToast?.(error.message || '操作失败');
      } finally {
        button.disabled = false;
        button.textContent = original;
      }
    });
  }

  function closeDetail() {
    if (!detailLayer) return;
    detailLayer.hidden = true;
    document.body.style.overflow = '';
    currentDetailTaskId = '';
    detailReturnFocus?.focus?.();
    detailReturnFocus = null;
  }

  function showDetail(task) {
    if (!detailLayer || !detailTitle || !detailContent || !detailFooter) return;
    const shouldMoveFocus = detailLayer.hidden;
    const shouldPreserveScroll = !detailLayer.hidden && currentDetailTaskId === task.id;
    const previousContentScrollTop = detailContent.scrollTop;
    const previousLogs = detailContent.querySelector('.task-detail-logs');
    const previousLogsScrollTop = previousLogs?.scrollTop || 0;
    const payload = task.payload || {};
    const result = task.result || {};
    const subtitleFiles = Array.isArray(result.assets?.subtitles) ? result.assets.subtitles : [];
    const editableSubtitleFiles = subtitleFiles.filter((path) => /\.(srt|vtt|txt)$/i.test(String(path || '')));
    const outputPath = result.outputPath || '';
    const mediaKind = result.mediaKind || result.validation?.kind || '';
    const stage = stageLabel(task);
    const latestLog = compactActivity(task) || stage;
    const errorInfo = errorPresentation(task.error, task.guidance || task.errorInfo);

    detailTitle.textContent = taskDisplayTitle(task);
    detailContent.innerHTML = `
      <div class="task-detail-stage is-${escapeHtml(task.status || 'pending')}">
        <i class="task-detail-stage-mark" aria-hidden="true"></i>
        <div><strong>${escapeHtml(stage)}</strong><span>${escapeHtml(latestLog)}${elapsedLabel(task) ? ` · 已耗时 ${escapeHtml(elapsedLabel(task))}` : ''}</span></div>
      </div>
      ${taskProgressSection(task)}
      ${task.outcome === 'partial' && ['failed', 'unavailable', 'interrupted'].includes(subtitleJob(task).status)
        ? '<p>主文件无需重新下载。请检查字幕引擎，或在下方更换识别策略后仅重试字幕。</p>' : ''}
      ${task.error ? `<section class="task-detail-section"><div class="task-detail-error"><strong>${escapeHtml(errorInfo.title)}</strong>${escapeHtml(errorInfo.hint)}<p>${escapeHtml(task.guidance?.impact || '')}</p>
        ${task.guidance?.possibleCauses?.length ? '<p>可能原因：' + escapeHtml(task.guidance.possibleCauses.join('；')) + '</p>' : ''}
        <ol>${(task.guidance?.steps || []).filter(step => step !== errorInfo.hint).map(step => '<li>' + escapeHtml(step) + '</li>').join('')}</ol>
        ${task.guidance?.diagnostic ? '<details><summary>技术详情</summary>' + escapeHtml(task.guidance.diagnostic) + '</details>' : ''}<button class="task-error-action" type="button" data-failure-action="${escapeHtml(errorInfo.action || 'logs')}">${escapeHtml(errorInfo.actionLabel || '查看运行记录')}</button></div></section>` : ''}
      <section class="task-detail-section">
        <h3>基本信息</h3>
        <div class="task-detail-grid">
          ${detailRow('任务类型', task.kind === 'media' ? '视频解析' : task.kind === 'pdf' ? 'PDF 智能解析' : '文件转换')}
          ${detailRow('输入内容', sourceLabel(task), true)}
          ${detailRow('标题', result.title || task.title || '')}
          ${detailRow('输出格式', payload.outputType ? String(payload.outputType).toUpperCase() : (payload.target ? String(payload.target).toUpperCase() : ''))}
          ${detailRow('平台', result.platform || payload.platform || '')}
          ${detailRow('作者', result.author || '')}
          ${detailRow('清晰度', payload.videoQuality || '')}
          ${detailRow('交付范围', result.scopeWarning || '')}
          ${detailRow('创建时间', dateLabel(task.createdAt))}
          ${detailRow('更新时间', dateLabel(task.updatedAt))}
          ${detailRow('任务编号', task.id, true)}
        </div>
      </section>
      ${outputPath || payload.outputPath ? `<section class="task-detail-section"><h3>输出</h3><div class="task-detail-grid">${detailRow(outputPath ? '输出文件' : '保存目录', outputPath || payload.outputPath, true)}</div></section>` : ''}
      ${mediaAssetsSection(task)}
      ${subtitleProgressSection(task)}
      ${additionalDetailRows(task) ? `<section class="task-detail-section"><h3>完整上下文</h3><div class="task-detail-grid">${additionalDetailRows(task)}</div></section>` : ''}
      ${result.validation?.valid ? `<section class="task-detail-section"><h3>校验结果</h3><div class="task-detail-grid">
        ${detailRow('状态', '校验通过')}
        ${detailRow('文件大小', result.validation.sizeLabel || '')}
        ${detailRow('分辨率', result.validation.width && result.validation.height ? `${result.validation.width}×${result.validation.height}` : '')}
        ${detailRow('视频编码', result.validation.videoCodec || '')}
        ${detailRow('音频编码', result.validation.audioCodec || '')}
        ${detailRow('总码率', result.validation.bitrate ? `${Math.round(result.validation.bitrate / 1000)} kbps` : '')}
        ${detailRow('音画时长差', result.validation.audioVideoDeltaSeconds != null ? `${result.validation.audioVideoDeltaSeconds} 秒` : '')}
        ${detailRow('质量评分', result.validation.qualityScore != null ? `${result.validation.qualityScore} · ${result.validation.qualityLevel || ''}` : '')}
        ${detailRow('实际格式', result.validation.format || result.validation.detectedFormat || '')}
      </div>${(result.validation.warnings || []).length ? `<div class="task-detail-error">${escapeHtml(result.validation.warnings.join('\n'))}</div>` : ''}<div id="deepQualityResult"></div></section>` : ''}
      ${conversionComparisonSection(task)}
      <section class="task-detail-section">
        <h3>运行记录</h3>
        <pre class="task-detail-logs">${escapeHtml((task.logs || []).filter(Boolean).join('\n') || '暂无运行记录')}</pre>
      </section>
    `;

    detailFooter.innerHTML = `
      ${task.outcome === 'partial' && result.coverFailed && !subtitleJobActive(task) ? '<button class="task-detail-action" data-cover-retry>仅补存封面</button>' : ''}
      ${outputPath ? '<button class="task-detail-action primary" type="button" data-open-file>打开文件</button><button class="task-detail-action" type="button" data-open-directory>打开目录</button><button class="task-detail-action" type="button" data-copy-output>复制路径</button>' : ''}
      ${task.kind === 'convert' && task.status === 'completed' && outputPath ? `<a class="task-detail-action primary" href="/api/convert/tasks/${encodeURIComponent(task.id)}/download">下载结果</a><button class="task-detail-action danger" type="button" data-cleanup-convert-result>清理结果</button>` : ''}
      ${task.error ? '<button class="task-detail-action" type="button" data-copy-error>复制诊断</button>' : ''}
      ${task.kind === 'media' && ['failed', 'cancelled', 'skipped'].includes(task.status) ? '<button class="task-detail-action primary" type="button" data-retry-task>重新识别并执行</button>' : ''}
      ${task.kind === 'convert' && task.status === 'failed' ? '<button class="task-detail-action primary" type="button" data-retry-convert>重新执行</button><button class="task-detail-action" type="button" data-reselect-file>重新选择文件</button>' : ''}
      ${task.kind === 'media' && ['pending', 'running'].includes(task.status) ? '<button class="task-detail-action" type="button" data-cancel-detail>取消任务</button>' : ''}
      ${task.kind === 'media' && task.status === 'completed' && outputPath && mediaKind === 'video' ? '<button class="task-detail-action" type="button" data-deep-quality>深度视频质量检测</button>' : ''}
      ${task.kind === 'media' && task.status === 'completed' && outputPath && mediaKind === 'video' && !subtitleJobActive(task) ? '<select class="task-detail-action" data-subtitle-strategy aria-label="字幕生成策略"><option value="native-asr-ocr">ASR 优先，OCR 兜底</option><option value="native-asr">仅语音识别</option><option value="ocr">仅画面 OCR</option></select><select class="task-detail-action" data-subtitle-language aria-label="语音语言"><option value="zh">中文</option><option value="en">英文</option><option value="">自动识别</option></select><button class="task-detail-action" type="button" data-regenerate-subtitle>仅生成或重试字幕</button>' : ''}
      ${editableSubtitleFiles.length ? `<select class="task-detail-action" data-subtitle-track aria-label="选择要编辑的字幕轨">${editableSubtitleFiles.map((path, index) => `<option value="${escapeHtml(path)}">${index + 1}. ${escapeHtml(fileLabel(path))}</option>`).join('')}</select><button class="task-detail-action primary" type="button" data-edit-subtitle>编辑所选字幕</button>` : ''}
      ${subtitleFiles.length && !editableSubtitleFiles.length ? '<span class="task-detail-note">ASS/SSA 暂不直接编辑，请先转换为 SRT 以避免样式静默丢失。</span>' : ''}
      ${['completed', 'failed', 'skipped', 'cancelled'].includes(task.status) && !subtitleJobActive(task) ? '<button class="task-detail-action danger" type="button" data-delete-detail>删除记录</button>' : ''}
    `;

    detailContent.querySelectorAll('[data-failure-action]').forEach((button) => {
      button.addEventListener('click', () => runFailureAction(task, button.dataset.failureAction));
    });

    bindAction(detailFooter.querySelector('[data-open-file]'), async () => {
      await postPath('/api/open-output-file', outputPath);
    });
    bindAction(detailFooter.querySelector('[data-open-directory]'), async () => {
      await postPath('/api/open-output-path', outputPath);
    });
    bindAction(detailFooter.querySelector('[data-copy-output]'), async () => {
      await navigator.clipboard?.writeText(outputPath);
      window.StreamDockUI?.showToast?.('路径已复制');
    });
    bindAction(detailFooter.querySelector('[data-cleanup-convert-result]'), async () => {
      if (!window.confirm('确定清理该任务的转换结果吗？清理后不能下载或打开此文件。')) return;
      const response = await fetch(`/api/convert/tasks/${encodeURIComponent(task.id)}/result`, { method: 'DELETE' });
      const data = await response.json();
      if (!response.ok || !data.success) throw new Error(data.detail || data.error || '清理结果失败');
      closeDetail();
      window.StreamDockUI?.showToast?.('已清理转换结果，任务记录仍保留');
      await refresh();
    });
    bindAction(detailFooter.querySelector('[data-copy-error]'), async () => {
      await navigator.clipboard?.writeText(task.guidance?.diagnostic || '未取得诊断编号');
      window.StreamDockUI?.showToast?.('错误信息已复制');
    });
    bindAction(detailFooter.querySelector('[data-edit-subtitle]'), () => {
      const selectedPath = detailFooter.querySelector('[data-subtitle-track]')?.value || editableSubtitleFiles[0];
      const query = new URLSearchParams({ taskId: task.id, path: selectedPath, media: outputPath });
      window.location.href = `/subtitles?${query.toString()}`;
    });
    bindAction(detailFooter.querySelector('[data-cover-retry]'), async () => {
      const response = await fetch(`/api/media/tasks/${encodeURIComponent(task.id)}/cover/retry`, { method: 'POST' });
      const body = await response.json();
      if (!body.success) throw new Error(body.error || '未能补存封面');
      closeDetail();
      await refresh();
      window.StreamDockUI?.showToast?.('封面已保存，主文件未修改');
    });
    bindAction(detailFooter.querySelector('[data-regenerate-subtitle]'), async () => {
      const strategy = detailFooter.querySelector('[data-subtitle-strategy]')?.value || 'native-asr-ocr';
      const language = detailFooter.querySelector('[data-subtitle-language]')?.value || null;
      const response = await fetch(`/api/media/tasks/${encodeURIComponent(task.id)}/subtitles/regenerate`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ strategy, language }),
      });
      const data = await response.json();
      if (!response.ok || !data.success) throw new Error(data.error || '字幕任务提交失败');
      window.StreamDockUI?.showToast?.('字幕生成任务已提交，不会重新下载视频');
      await refresh();
    });
    bindAction(detailFooter.querySelector('[data-retry-task]'), async () => {
      const response = await fetch(`/api/tasks/${encodeURIComponent(task.id)}/retry`, { method: 'POST' });
      const data = await response.json();
      if (!response.ok || !data.success) throw new Error(data.error || '重新执行失败');
      closeDetail();
      window.StreamDockUI?.showToast?.('已重新识别并加入任务队列');
      document.querySelector('[data-use-tab="downloading"]')?.click();
      await refresh();
    });
    bindAction(detailFooter.querySelector('[data-reselect-file]'), async () => {
      closeDetail();
      document.querySelector('[data-convert-nav="workbench"]')?.click();
      window.setTimeout(() => document.getElementById('convertPickButton')?.focus(), 120);
    });
    bindAction(detailFooter.querySelector('[data-retry-convert]'), async () => {
      const response = await fetch(`/api/tasks/${encodeURIComponent(task.id)}/retry`, { method: 'POST' });
      const data = await response.json();
      if (!response.ok || !data.success) throw new Error(data.error || data.detail || '重新执行失败');
      closeDetail();
      window.StreamDockUI?.showToast?.('转换已重新执行完成');
      await refresh();
    });
    bindAction(detailFooter.querySelector('[data-cancel-detail]'), async () => {
      await cancelTask(task.id);
      closeDetail();
      await refresh();
    });
    bindAction(detailFooter.querySelector('[data-delete-detail]'), async () => {
      await deleteTaskRecord(task.id);
      closeDetail();
      await refresh();
    });
    bindAction(detailFooter.querySelector('[data-deep-quality]'), async () => {
      const form = new FormData(); form.append('path', outputPath);
      const response = await fetch('/api/media/quality/deep', { method: 'POST', body: form }); const data = await response.json();
      if (!response.ok || !data.success) throw new Error(data.error || '深度检测失败');
      const report = data.report; const target = detailContent.querySelector('#deepQualityResult');
      if (target) target.innerHTML = `<div class="task-detail-grid">${detailRow('深度评分', report.deepQualityScore)}${detailRow('黑屏区间', String((report.blackIntervals || []).length))}${detailRow('长静音区间', String((report.silenceIntervals || []).length))}${detailRow('冻结画面', String((report.freezeIntervals || []).length))}</div>${(report.warnings || []).length ? `<div class="task-detail-error">${escapeHtml(report.warnings.join('\n'))}</div>` : '<p>未发现明显黑屏、长静音或画面冻结。</p>'}`;
    });

    currentDetailTaskId = task.id;
    detailLayer.hidden = false;
    if (shouldPreserveScroll) {
      detailContent.scrollTop = previousContentScrollTop;
      const logs = detailContent.querySelector('.task-detail-logs');
      if (logs) logs.scrollTop = previousLogsScrollTop;
    } else {
      detailContent.scrollTop = 0;
    }
    document.body.style.overflow = 'hidden';
    if (shouldMoveFocus) {
      detailReturnFocus = document.activeElement;
      detailLayer.querySelector('.task-detail-close')?.focus();
    }
  }

  async function cancelTask(taskId) {
    const response = await fetch(`/api/tasks/${encodeURIComponent(taskId)}`, { method: 'DELETE' });
    const data = await response.json();
    if (!response.ok || !data.success) throw new Error(data.error || '取消失败');
    window.StreamDockUI?.showToast?.('已取消任务');
  }

  async function deleteTaskRecord(taskId) {
    const response = await fetch(`/api/tasks/${encodeURIComponent(taskId)}`, { method: 'DELETE' });
    const data = await response.json();
    if (!response.ok || !data.success) throw new Error(data.error || '删除失败');
    window.StreamDockUI?.showToast?.('任务记录已删除');
  }

  function showMediaBatches(container, rows) {
    if (!container) return;
    const ids = new Set(rows.filter(row => !row.payload?.retryOf).map(row => row.payload?.batchId).filter(Boolean));
    Array.from(ids).reverse().forEach(id => {
      const text = batchSummary('media', id);
      if (!text) return;
      const header = document.createElement('div');
      header.className = 'task-card task-batch-summary';
      header.textContent = '批次 ' + id.slice(0, 8) + ' · ' + text;
      container.prepend(header);
    });
  }

  function render(container, emptyEl, tasks) {
    if (!container || !emptyEl) return;
    container.innerHTML = '';
    emptyEl.hidden = tasks.length > 0;
    tasks.forEach((task) => {
      const result = task.result || {};
      const coverUrl = result.coverUrl || '';
      const stage = stageLabel(task);
      const errorInfo = errorPresentation(task.error, task.guidance || task.errorInfo);
      const card = document.createElement('article');
      card.className = `task-card task-card-${task.status || 'pending'}`;
      card.tabIndex = 0;
      card.dataset.taskId = task.id || '';
      card.setAttribute('role', 'button');
      card.setAttribute('aria-label', `查看任务详情：${taskDisplayTitle(task)}`);
      card.innerHTML = `
        <div class="thumb task-thumb">${coverUrl ? `<img class="task-thumb-img" src="${escapeHtml(mediaCoverSrc(coverUrl))}" alt="视频封面" loading="lazy">` : ''}</div>
        <div class="task-body">
          <div class="task-title">${escapeHtml(taskDisplayTitle(task))}</div>
          <div class="task-meta">${escapeHtml(taskMeta(task) || '等待任务信息')}</div>
          <div class="task-progress-meta">${escapeHtml(compactActivity(task) || stage)}${elapsedLabel(task) ? ` · 耗时 ${escapeHtml(elapsedLabel(task))}` : ''}</div>
          ${task.status === 'running' ? `<div class="task-progress-track ${Number.isFinite(task.progress) ? '' : 'indeterminate'}"><i style="${Number.isFinite(task.progress) ? `width:${Math.max(2, Math.min(100, task.progress))}%` : ''}"></i></div>` : ''}
          ${result.outputPath ? `<code class="task-path">${escapeHtml(result.outputPath)}</code>` : ''}
          ${validationSummary(task) ? `<div class="task-validation-summary">${escapeHtml(validationSummary(task))}</div>` : ''}
          ${task.error ? `<div class="task-error">${escapeHtml(errorInfo.title)} · ${escapeHtml(errorInfo.hint)}</div>` : ''}
        </div>
        <div class="task-actions">
          <span class="task-status status-${escapeHtml(task.status || 'pending')}">${escapeHtml(stage)}</span>
          <button type="button" data-task-detail>查看详情</button>
          ${task.kind === 'media' && result.outputPath ? '<button type="button" data-open-directory-card>打开目录</button>' : ''}
          ${task.kind === 'media' && ['failed', 'cancelled', 'skipped'].includes(task.status) ? '<button type="button" data-retry-card>重新执行</button>' : ''}
          ${task.kind === 'media' && ['pending', 'running'].includes(task.status) ? '<button type="button" data-cancel-task>取消</button>' : ''}
          ${['completed', 'failed', 'skipped', 'cancelled'].includes(task.status) && !subtitleJobActive(task) ? '<button type="button" data-delete-task-record>删除记录</button>' : ''}
        </div>
      `;
      const open = () => showDetail(task);
      card.addEventListener('click', open);
      card.addEventListener('keydown', (event) => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          open();
        }
      });
      card.querySelector('[data-task-detail]')?.addEventListener('click', (event) => {
        event.stopPropagation();
        open();
      });
      bindAction(card.querySelector('[data-cancel-task]'), async () => {
        await cancelTask(task.id);
        await refresh();
      });
      bindAction(card.querySelector('[data-open-directory-card]'), async () => {
        await postPath('/api/open-output-path', result.outputPath);
      });
      bindAction(card.querySelector('[data-delete-task-record]'), async () => {
        await deleteTaskRecord(task.id);
        await refresh();
      });
      bindAction(card.querySelector('[data-retry-card]'), async () => {
        const response = await fetch(`/api/tasks/${encodeURIComponent(task.id)}/retry`, { method: 'POST' });
        const data = await response.json();
        if (!response.ok || !data.success) throw new Error(data.error || '重新执行失败');
        window.StreamDockUI?.showToast?.('已重新加入任务队列');
        await refresh();
      });
      container.appendChild(card);
    });
  }

  async function fetchTasks(kind) {
    const response = await fetch(`/api/tasks${kind ? `?kind=${encodeURIComponent(kind)}` : ''}`);
    const data = await response.json();
    if (!response.ok || !data.success) return [];
    batchStats[kind] = data.batches || {};
    if (kind === 'media' && data.mediaQueue) {
      mediaQueuePaused = Boolean(data.mediaQueue.paused);
      if (pauseMediaTasks) pauseMediaTasks.disabled = mediaQueuePaused;
      if (resumeMediaTasks) resumeMediaTasks.disabled = !mediaQueuePaused;
    }
    return data.tasks || [];
  }

  async function performRefresh() {
    try {
      let detailTask = null;
      if (convertList) {
        latestConvertTasks = await fetchTasks('convert');
        renderConvertTasks();
        detailTask = latestConvertTasks.find((task) => task.id === currentDetailTaskId) || detailTask;
      }
      if (downloadingTasks || completedTasks) {
        latestMediaTasks = await fetchTasks('media');
        render(downloadingTasks, downloadingEmpty, latestMediaTasks.filter((task) => ['pending', 'running'].includes(task.status)));
        showMediaBatches(downloadingTasks, latestMediaTasks.filter(task => ['pending', 'running'].includes(task.status)));
        const finished = latestMediaTasks.filter((task) => ['completed', 'failed', 'skipped', 'cancelled'].includes(task.status));
        renderMediaFinished();
        detailTask = latestMediaTasks.find((task) => task.id === currentDetailTaskId) || detailTask;
        const activeTracked = latestMediaTasks.find((task) => ['pending', 'running'].includes(task.status) && window.StreamDockResult?.isTracked?.(task.id));
        if (activeTracked) {
          window.StreamDockResult?.rememberTask?.(activeTracked);
          window.StreamDockResult?.setStatus?.('running', compactActivity(activeTracked));
          window.StreamDockResult?.setProgress?.(Number.isFinite(activeTracked.progress) ? activeTracked.progress : undefined, true);
        }
        const latest = finished[0];
        const latestPresentationKey = latest
          ? `${latest.id}:${latest.status}:${String(latest.result?.subtitleJob?.status || '')}`
          : '';
        if (latest && window.StreamDockResult?.isTracked?.(latest.id) && latestPresentationKey !== lastPresentedMediaTaskKey && ['completed', 'failed'].includes(latest.status)) {
          lastPresentedMediaTaskKey = latestPresentationKey;
          window.StreamDockResult?.rememberTask?.(latest);
          const latestResult = latest.result || {};
          if (latest.status === 'completed') {
            const subtitleActive = subtitleJobActive(latest);
            window.StreamDockResult?.setStatus?.('success', subtitleActive
              ? `${latestResult.platform || '未知平台'} · 视频已保存，字幕正在后台识别`
              : `${latestResult.platform || '未知平台'} · 已保存到本地`);
            window.StreamDockResult?.showResult?.({
              path: latestResult.outputPath || '',
              platform: latestResult.platform || '',
              validation: latestResult.validation || null,
              coverUrl: latestResult.coverUrl || '',
              title: latestResult.title || '',
              subtitleCount: latestResult.subtitleCount || 0,
              subtitleJob: latestResult.subtitleJob || null,
              scopeWarning: latestResult.scopeWarning || '',
            });
          } else {
            window.StreamDockResult?.setStatus?.('error', latest.error || '解析失败');
            window.StreamDockResult?.showResult?.({ path: latestResult.outputPath || '', platform: latestResult.platform || '', error: latest.error || '解析失败' });
          }
          if (!subtitleJobActive(latest)) window.StreamDockResult?.completeTask?.(latest.id);
        }
      }
      if (currentDetailTaskId && detailTask) showDetail(detailTask);
    } catch (_error) {
      // 本地服务临时不可用时保持现有 UI，不打断用户输入。
    }
  }

  async function refresh() {
    if (refreshPromise) return refreshPromise;
    refreshPromise = performRefresh();
    try { return await refreshPromise; }
    finally { refreshPromise = null; }
  }

  function scheduleRefresh() {
    window.clearTimeout(timer);
    timer = window.setTimeout(async () => {
      await refresh();
      scheduleRefresh();
    }, POLL_MS);
  }

  function start() {
    refresh();
    scheduleRefresh();
  }

  async function openConvertTasks(taskId) {
    window.StreamDockConvertTabs?.activate?.('tasks');
    if (window.location.pathname === '/convert') {
      window.history.replaceState(null, '', '#tasks');
    }
    if (convertTaskStatusFilter) convertTaskStatusFilter.value = 'all';
    if (convertTaskSearch && taskId) convertTaskSearch.value = '';
    await refresh();
    const target = taskId ? document.querySelector(`[data-task-id="${cssEscape(taskId)}"]`) : convertList;
    target?.scrollIntoView({ behavior: 'smooth', block: 'center' });
    if (target && taskId) {
      target.classList.add('task-card-highlight');
      window.setTimeout(() => target.classList.remove('task-card-highlight'), 1800);
    }
  }

  detailLayer?.querySelectorAll('[data-task-detail-close]').forEach((button) => button.addEventListener('click', closeDetail));
  document.addEventListener('keydown', (event) => {
    if (!detailLayer || detailLayer.hidden) return;
    if (event.key === 'Escape') { closeDetail(); return; }
    if (event.key !== 'Tab') return;
    const focusable = Array.from(detailLayer.querySelectorAll('button:not([disabled]),a[href],select:not([disabled]),input:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])'))
      .filter((item) => item.getClientRects().length > 0);
    if (!focusable.length) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
  });

  async function taskAction(endpoint, method, successMessage) {
    const response = await fetch(endpoint, { method });
    const data = await response.json();
    if (!response.ok || !data.success) throw new Error(data.error || '操作失败');
    window.StreamDockUI?.showToast?.(successMessage);
    await refresh();
  }

  bindAction(pauseMediaTasks, () => taskAction('/api/tasks/media/pause', 'POST', '等待队列已暂停'));
  bindAction(resumeMediaTasks, () => taskAction('/api/tasks/media/resume', 'POST', '等待队列已继续'));
  bindAction(document.getElementById('clearMediaFinished'), () => taskAction('/api/task-actions/clear-finished?kind=media', 'DELETE', '解析历史记录已清除'));
  bindAction(document.getElementById('clearConvertFinished'), () => taskAction('/api/task-actions/clear-finished?kind=convert', 'DELETE', '转换历史记录已清除'));
  [mediaTaskSearch, mediaTaskStatusFilter, convertTaskSearch, convertTaskStatusFilter].forEach((control) => {
    const rerenderFilteredTasks = () => {
      if (control === mediaTaskSearch || control === mediaTaskStatusFilter) {
        renderMediaFinished();
      } else {
        renderConvertTasks();
      }
    };
    control?.addEventListener('input', rerenderFilteredTasks);
    control?.addEventListener('change', rerenderFilteredTasks);
    control?.addEventListener('search', rerenderFilteredTasks);
  });

  window.StreamDockTaskCenter = { refreshNow: refresh, start, openConvertTasks };
  if (convertList || downloadingTasks || completedTasks) start();
})();
