(function () {
  const resultBox = document.getElementById('convertResultBox');
  const jumpTasksButton = document.getElementById('convertJumpTasks');
  function escapeHtml(value) {
    return String(value || '').replace(/[&<>"]/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[ch]));
  }
  function resultRows(rows) {
    return (rows || []).map((row) => `
      <div class="convert-result-row ${row.success ? 'success' : 'error'}">
        <strong>${escapeHtml(row.filename)}</strong>
        <span>${escapeHtml((row.source || '').toUpperCase())} → ${escapeHtml((row.target || '').toUpperCase())}</span>
        ${row.outputPath ? `<code>${escapeHtml(row.outputPath)}</code>${row.validation?.valid ? `<span>校验通过${row.validation.sizeLabel ? ` · ${escapeHtml(row.validation.sizeLabel)}` : ''}</span>` : ''}${row.taskId ? `<a class="convert-download-link" href="/api/convert/tasks/${encodeURIComponent(row.taskId)}/download">下载结果</a>` : ''}` : `<span>${escapeHtml([row.error || '转换失败', ...(row.errorInfo?.steps || [])].join(' '))}</span>`}
      </div>
    `).join('');
  }
  window.StreamDockConvertResult = {
    showTaskJump(taskId) {
      if (!jumpTasksButton) return;
      jumpTasksButton.hidden = false;
      jumpTasksButton.dataset.taskId = taskId || '';
    },
    hideTaskJump() {
      if (!jumpTasksButton) return;
      jumpTasksButton.hidden = true;
      jumpTasksButton.dataset.taskId = '';
    },
    processing(label = '正在转换文件') {
      if (!resultBox) return;
      this.hideTaskJump();
      resultBox.innerHTML = `<strong>${escapeHtml(label)}</strong><span>正在执行本地转换与输出校验，请保持页面打开。</span><div class="convert-inline-progress"><i></i></div>`;
    },
    waiting() {
      if (!resultBox) return;
      this.hideTaskJump();
      resultBox.innerHTML = '<strong>等待转换任务</strong><span>选择文件后，这里会显示输出文件或专业工具建议。</span>';
    },
    success(data) {
      if (!resultBox) return;
      const path = typeof data === 'string' ? data : data?.outputPath;
      const validation = typeof data === 'object' ? data?.validation : null;
      const taskId = typeof data === 'object' ? data?.task?.id : '';
      const download = taskId ? `<a class="convert-download-link" href="/api/convert/tasks/${encodeURIComponent(taskId)}/download">下载到本机</a>` : '';
      resultBox.innerHTML = `<strong>转换完成${validation?.valid ? ' · 校验通过' : ''}</strong><span>输出文件：${escapeHtml(path)}</span>${validation?.sizeLabel ? `<span>文件大小：${escapeHtml(validation.sizeLabel)}</span>` : ''}${download}`;
    },
    batch(data) {
      if (!resultBox) return;
      const successful = (data.results || []).filter((row) => row.success && row.taskId).map((row) => `taskId=${encodeURIComponent(row.taskId)}`);
      const batchDownload = successful.length ? `<a class="convert-download-link" href="/api/convert/tasks/download?${successful.join('&')}">打包下载全部成功结果</a>` : '';
      resultBox.innerHTML = `
        <strong>批量转换完成</strong>
        <span>${escapeHtml(data.successCount)} 个成功，${escapeHtml(data.failedCount)} 个失败，共 ${escapeHtml(data.total)} 个文件。</span>
        ${batchDownload}
        <div class="convert-result-list">${resultRows(data.results || [])}</div>
      `;
    },
    error(message, vendors) {
      if (!resultBox) return;
      const vendorText = Array.isArray(vendors) && vendors.length ? `<span>推荐工具：${vendors.map(escapeHtml).join(' / ')}</span>` : '';
      resultBox.innerHTML = `<strong>转换未完成</strong><span>${escapeHtml(message)}</span>${vendorText}`;
    },
  };

  jumpTasksButton?.addEventListener('click', () => {
    const taskId = jumpTasksButton.dataset.taskId || '';
    if (window.StreamDockTaskCenter?.openConvertTasks) {
      window.StreamDockTaskCenter.openConvertTasks(taskId);
      return;
    }
    window.StreamDockConvertTabs?.activate?.('tasks');
    document.getElementById('convertTaskList')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  });
})();
