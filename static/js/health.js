(function () {
  const lists = Array.from(document.querySelectorAll('[data-health-list]'));
  const buttons = Array.from(document.querySelectorAll('[data-health-refresh]'));
  if (!lists.length) return;

  function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch]));
  }

  function currentOutputPath() {
    return document.getElementById('settingsOutputPath')?.value
      || document.getElementById('convertDefaultOutputPath')?.value
      || document.getElementById('outputPath')?.value
      || document.getElementById('convertOutputPath')?.value
      || '~/Downloads/StreamDock';
  }

  function render(checks) {
    const html = (checks || []).map((item) => `
      <div class="system-health-item is-${escapeHtml(item.status || 'missing')}">
        <strong>${escapeHtml(item.name)} · ${item.required ? '必需' : '可选'}</strong>
        <span>${escapeHtml(item.detail)}${item.status === 'missing' ? ' · 若需要此功能，请在服务所在设备安装对应组件后重新检查。' : ''}</span>
      </div>
    `).join('');
    lists.forEach((list) => { list.innerHTML = html || '<div class="system-health-item"><span>暂无检查结果</span></div>'; });
  }

  async function refresh({ browser = false } = {}) {
    buttons.forEach((button) => { button.disabled = true; button.textContent = '检查中...'; });
    try {
      let state;
      if (browser) state = await (await fetch('/api/health/browser/refresh', { method: 'POST' })).json();
      const response = await fetch(`/api/health/ready?outputPath=${encodeURIComponent(currentOutputPath())}`);
      const data = await response.json();
      if (state?.success && data.checks) data.checks.push({
        name: '下载队列', required: false, status: state.mediaQueuePaused ? 'warning' : 'ok',
        detail: state.mediaQueuePaused ? '已暂停，请到下载中恢复队列。' : '队列未暂停'
      });
      render(data.checks);
      if (!response.ok && !data.checks) throw new Error(data.error || '环境检查失败');
    } catch (error) {
      render([{ name: '环境检查', status: 'error', detail: error.message || '本地服务暂时不可用' }]);
    } finally {
      buttons.forEach((button) => { button.disabled = false; button.textContent = '重新检查'; });
    }
  }

  document.getElementById('checkNetwork')?.addEventListener('click', async (event) => {
    const button = event.currentTarget;
    const select = document.getElementById('healthPlatform');
    const result = document.getElementById('networkResult');
    select.disabled = button.disabled = true;
    result.textContent = '正在检查连接…';
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 15000);
    try {
      const response = await fetch('/api/health/network/' + encodeURIComponent(select.value),
        { method: 'POST', signal: controller.signal });
      const data = await response.json();
      result.textContent = data.detail || data.error || '未取得检查结果。';
    } catch {
      result.textContent = '未收到服务的检查结果，请确认服务是否在线。';
    } finally {
      clearTimeout(timer);
      select.disabled = button.disabled = false;
    }
  });
  document.getElementById('healthPlatform')?.addEventListener('change', () => {
    document.getElementById('networkResult').textContent = '尚未检查此平台。';
  });

  buttons.forEach((button) => button.addEventListener('click', () => refresh({ browser: true })));
  refresh();
})();
