(function () {
  const linkInput = document.getElementById('link');
  const outputType = document.getElementById('outputType');
  const qualityPreset = document.getElementById('qualityPreset');
  const qualityHint = document.getElementById('qualityHint');
  const bilibiliCookie = document.getElementById('bilibiliCookie');
  const logs = window.StreamDockLogs;
  const audioOutputTypes = new Set(['m4a', 'mp3', 'wav', 'flac', 'aac', 'ogg', 'opus']);

  let lastProbeLink = '';
  let lastProbePlatform = '';
  let lastProbeResult = null;
  let lastProbeCookieKey = '';
  let probeSequence = 0;
  let activeProbeController = null;

  function isVideoOutputType(value) {
    return !audioOutputTypes.has(String(value || '').trim().toLowerCase());
  }

  function setQualityHint(message) {
    if (!qualityHint) {
      return;
    }
    qualityHint.textContent = message || '自动选择当前可达最高画质。';
  }

  function resetQualityOptions(message = '最佳画质（自动）') {
    if (!qualityPreset) {
      return;
    }
    qualityPreset.innerHTML = '';
    const option = document.createElement('option');
    option.value = '';
    option.textContent = message;
    qualityPreset.appendChild(option);
    qualityPreset.disabled = true;
  }

  function friendlyResolution(stream) {
    const width = Number(stream?.width || 0);
    // Resolution tiers must not turn a 1080×1920 portrait video into "2K".
    const height = width > 0 && Number(stream?.height) > 0
      ? Math.min(width, Number(stream.height)) : Number(stream?.height || 0);
    if (height >= 2160) return '4K';
    if (height >= 1440) return '2K';
    if (height >= 1080) return '1080P';
    if (height >= 720) return '720P';
    if (height >= 480) return '480P';
    return height ? `${height}P` : '清晰度未知';
  }

  const strategyLabels = {
    best_quality: '最高画质',
    best_compatibility: '兼容优先',
    smallest_size: '小体积',
  };

  function renderQualityOptions(recommendations, preferredStrategy = 'best_quality') {
    if (!qualityPreset) {
      return;
    }
    qualityPreset.innerHTML = '';
    Object.entries(strategyLabels).forEach(([strategy, label]) => {
      const stream = recommendations?.[strategy]?.stream;
      if (!stream?.streamId && !stream?.qualityLabel) return;
      const option = document.createElement('option');
      option.value = strategy;
      option.dataset.qualityLabel = stream.qualityLabel || '';
      option.dataset.streamId = stream.streamId || '';
      option.textContent = [label, friendlyResolution(stream), stream.codec?.toUpperCase()].filter(Boolean).join(' · ');
      option.selected = strategy === preferredStrategy;
      qualityPreset.appendChild(option);
    });
    qualityPreset.disabled = qualityPreset.options.length === 0;
  }

  function selectedQualityLabel() {
    const selected = qualityPreset?.selectedOptions?.[0]?.dataset;
    return selected?.streamId || selected?.qualityLabel || '';
  }

  function selectManualStream(stream) {
    if (!qualityPreset || (!stream?.streamId && !stream?.qualityLabel)) return;
    qualityPreset.querySelectorAll('option[data-manual="true"]').forEach((item) => item.remove());
    const option = document.createElement('option');
    option.value = 'manual';
    option.dataset.manual = 'true';
    option.dataset.qualityLabel = stream.qualityLabel;
    option.dataset.streamId = stream.streamId || '';
    option.textContent = `手动选择 · ${friendlyResolution(stream)} · ${(stream.codec || '编码未知').toUpperCase()}`;
    qualityPreset.appendChild(option);
    option.selected = true;
  }

  function formatProbeHint(summary) {
    if (!summary) {
      return '自动选择当前可达最高画质。';
    }
    return [summary.sourceHint, summary.accessHint, summary.deliveryHint].filter(Boolean).join(' · ');
  }

  async function probeQualityOptions(link, { silent = false } = {}) {
    if (!qualityPreset || !outputType) {
      return null;
    }
    const normalizedLink = String(link || '').trim();
    // The form may pass an extracted URL while the textarea holds share text.
    // Detect edits against the original input, not against that URL.
    const inputSnapshot = String(linkInput?.value || '').trim();
    const currentCookieKey = String(bilibiliCookie?.value || '').trim();
    if (!normalizedLink || !isVideoOutputType(outputType.value)) {
      probeSequence += 1;
      activeProbeController?.abort();
      activeProbeController = null;
      lastProbeLink = '';
      lastProbePlatform = '';
      lastProbeResult = null;
      lastProbeCookieKey = '';
      resetQualityOptions(isVideoOutputType(outputType.value) ? '最佳画质（自动）' : '音频输出无需选择');
      setQualityHint(isVideoOutputType(outputType.value) ? '自动选择当前可达最高画质。' : '当前为音频导出，无需选择清晰度。');
      return null;
    }

    if (
      lastProbeLink === normalizedLink
      && lastProbeCookieKey === currentCookieKey
      && qualityPreset.options.length > 0
      && !qualityPreset.disabled
    ) {
      return lastProbeResult || { platform: lastProbePlatform, preferredVideoQuality: qualityPreset.value };
    }

    if (!silent) {
      logs?.renderLogs(['正在识别可用清晰度...']);
    }

    const sequence = ++probeSequence;
    activeProbeController?.abort();
    const controller = new AbortController();
    activeProbeController = controller;
    const timeoutId = window.setTimeout(() => controller.abort(), 120000);
    let response;
    let data;
    try {
      response = await fetch('/api/media/probe', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        signal: controller.signal,
        body: JSON.stringify({
          link: normalizedLink,
          bilibiliCookie: currentCookieKey || null,
        }),
      });
      try {
        data = await response.json();
      } catch (error) {
        if (error?.name === 'AbortError') throw error;
        throw new Error(response.status === 504 ? '网关等待超时，请稍后重新解析。' :
          '解析服务未返回有效数据（HTTP ' + response.status + '），请检查服务或网关状态。');
      }
    } catch (error) {
      if (error?.name === 'AbortError' && sequence !== probeSequence) return null;
      if (error?.name === 'AbortError') throw new Error('清晰度识别超时，请稍后重试');
      throw error;
    } finally {
      window.clearTimeout(timeoutId);
    }
    if (sequence !== probeSequence || inputSnapshot !== String(linkInput?.value || '').trim() || currentCookieKey !== String(bilibiliCookie?.value || '').trim()) return null;

    if (!response.ok || !data.success) {
      resetQualityOptions('清晰度识别失败');
      setQualityHint('当前未识别到可用清晰度信息。');
      if (!silent) {
        logs?.renderLogs([(data.error || data.detail) ? `probe error:\n${data.error || data.detail}` : 'probe error:\nUnknown error']);
      }
      const failure = new Error(data.error || data.detail || '清晰度识别失败');
      failure.errorInfo = data.errorInfo;
      failure.traceId = data.traceId;
      throw failure;
    }

    let preferredStrategy = 'best_quality';
    try {
      const settings = JSON.parse(window.localStorage.getItem('streamdock.settings.v1') || '{}');
      const strategy = settings.qualityMode === 'best' ? 'best_quality' : (settings.qualityMode || 'best_quality');
      if (strategyLabels[strategy]) preferredStrategy = strategy;
    } catch (_error) {}
    renderQualityOptions(data.recommendations || {}, preferredStrategy);
    setQualityHint(formatProbeHint(data.probeSummary));
    lastProbeLink = normalizedLink;
    lastProbePlatform = data.platform || '';
    lastProbeResult = data;
    lastProbeCookieKey = currentCookieKey;
    if (!silent) {
      logs?.renderLogs([
        `已识别 ${data.platform || 'unknown'}，已整理为 ${qualityPreset.options.length} 种画质策略`,
        formatProbeHint(data.probeSummary),
      ]);
    }
    return data;
  }

  function invalidateProbeCache() {
    lastProbeLink = '';
    lastProbePlatform = '';
    lastProbeResult = null;
    lastProbeCookieKey = '';
  }

  outputType?.addEventListener('change', async () => {
    if (!isVideoOutputType(outputType.value)) {
      resetQualityOptions('音频输出无需选择');
      setQualityHint('当前为音频导出，无需选择清晰度。');
      return;
    }
    resetQualityOptions('最佳画质（自动）');
    setQualityHint('自动选择当前可达最高画质。');
    if (linkInput?.value.trim()) {
      try {
        await probeQualityOptions(linkInput.value, { silent: true });
      } catch (_error) {
      }
    }
  });

  linkInput?.addEventListener('change', async () => {
    invalidateProbeCache();
    if (!isVideoOutputType(outputType?.value)) {
      resetQualityOptions('音频输出无需选择');
      setQualityHint('当前为音频导出，无需选择清晰度。');
      return;
    }
    try {
      await probeQualityOptions(linkInput.value, { silent: true });
    } catch (_error) {
    }
  });

  bilibiliCookie?.addEventListener('change', async () => {
    invalidateProbeCache();
    if (!isVideoOutputType(outputType?.value) || !linkInput?.value.trim()) {
      return;
    }
    try {
      await probeQualityOptions(linkInput.value, { silent: true });
    } catch (_error) {
    }
  });

  if (qualityPreset) {
    if (isVideoOutputType(outputType?.value)) {
      resetQualityOptions('最佳画质（自动）');
      setQualityHint('自动选择当前可达最高画质。');
    } else {
      resetQualityOptions('音频输出无需选择');
      setQualityHint('当前为音频导出，无需选择清晰度。');
    }
  }

  window.StreamDockQuality = {
    isVideoOutputType,
    probeQualityOptions,
    resetQualityOptions,
    setQualityHint,
    invalidateProbeCache,
    selectedQualityLabel,
    selectManualStream,
    friendlyResolution,
    qualityPreset,
  };
})();
