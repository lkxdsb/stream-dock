(function () {
  'use strict';

  var navItems = Array.prototype.slice.call(document.querySelectorAll('[data-archive-nav]'));
  var panels = Array.prototype.slice.call(document.querySelectorAll('[data-archive-panel]'));
  var activePanelKey = 'streamdock.webArchive.activePanel.v1';

  function activatePanel(name, updateHistory) {
    var target = name === 'tasks' ? 'tasks' : 'workbench';
    navItems.forEach(function (item) {
      item.classList.toggle('active', item.getAttribute('data-archive-nav') === target);
    });
    panels.forEach(function (panel) {
      var active = panel.getAttribute('data-archive-panel') === target;
      panel.classList.toggle('active', active);
      panel.hidden = !active;
    });
    try { window.localStorage.setItem(activePanelKey, target); } catch (_) {}
    if (updateHistory !== false && window.location.hash !== '#' + target) window.history.pushState({ panel: target }, '', '#' + target);
  }

  navItems.forEach(function (item) {
    item.addEventListener('click', function () {
      activatePanel(item.getAttribute('data-archive-nav'));
    });
  });

  var initialPanel = 'workbench';
  var hashPanel = window.location.hash.replace('#', '');
  if (hashPanel === 'tasks' || hashPanel === 'workbench') {
    initialPanel = hashPanel;
  } else {
    try {
      var saved = window.localStorage.getItem(activePanelKey);
      if (saved === 'tasks') initialPanel = saved;
    } catch (_) {}
  }
  activatePanel(initialPanel, false);
  window.addEventListener('popstate', function () {
    activatePanel(window.location.hash.replace('#', '') || 'workbench', false);
  });

  var urlInput = document.getElementById('webArchiveUrl');
  var cookieInput = document.getElementById('webArchiveCookie');
  var advancedDetails = document.getElementById('webArchiveAdvanced');
  var cookieStoragePrefix = 'streamdock.webArchive.cookie.v2:';
  var cookieOrigin = '';

  function archiveOrigin(value) {
    try {
      var parsed = new URL((value || '').trim());
      return parsed.protocol === 'http:' || parsed.protocol === 'https:' ? parsed.origin : '';
    } catch (_) {
      return '';
    }
  }

  function syncCookieForUrl() {
    if (!cookieInput) return;
    var nextOrigin = archiveOrigin(urlInput ? urlInput.value : '');
    if (nextOrigin === cookieOrigin) return;
    cookieOrigin = nextOrigin;
    cookieInput.value = '';
    if (!cookieOrigin) return;
    try {
      var savedCookie = window.sessionStorage.getItem(cookieStoragePrefix + cookieOrigin);
      if (savedCookie) {
        cookieInput.value = savedCookie;
        if (advancedDetails) advancedDetails.open = true;
      }
    } catch (_) {}
  }

  // Cookies are scoped to one origin and one browser session. They are sent to
  // the local StreamDock service only when the user starts that origin's task.
  if (cookieInput) {
    try {
      window.localStorage.removeItem('streamdock.webArchive.cookie.v1');
    } catch (_) {}
    cookieInput.addEventListener('change', function () {
      try {
        var value = (cookieInput.value || '').trim();
        if (!cookieOrigin) return;
        var key = cookieStoragePrefix + cookieOrigin;
        if (value) window.sessionStorage.setItem(key, value);
        else window.sessionStorage.removeItem(key);
      } catch (_) {}
    });
  }
  if (urlInput) {
    urlInput.addEventListener('input', syncCookieForUrl);
    urlInput.addEventListener('change', syncCookieForUrl);
  }
  syncCookieForUrl();
  var outputPathInput = document.getElementById('webArchiveOutputPath');
  var selectDirBtn = document.getElementById('webArchiveSelectDir');
  var extractBtn = document.getElementById('webArchiveExtractBtn');
  var cancelBtn = document.getElementById('webArchiveCancelBtn');
  var statusEl = document.getElementById('webArchiveStatus');
  var resultArea = document.getElementById('webArchiveResult');
  var resultInfo = document.getElementById('webArchiveResultInfo');
  var openDirBtn = document.getElementById('webArchiveOpenDir');
  var openMdBtn = document.getElementById('webArchiveOpenMd');
  var taskList = document.getElementById('webArchiveTaskList');
  var taskEmpty = document.getElementById('webArchiveTaskEmpty');

  var pollTimer = null;
  var pollInFlight = false;
  var currentTaskId = null;

  function showToast(msg) {
    var toast = document.getElementById('toast');
    if (toast) {
      toast.textContent = msg;
      toast.className = 'toast show';
      setTimeout(function () { toast.className = 'toast'; }, 3000);
    }
  }

  function setStatus(msg) {
    if (statusEl) statusEl.textContent = msg;
  }

  function isValidUrl(str) {
    try {
      var u = new URL(str.trim());
      return u.protocol === 'http:' || u.protocol === 'https:';
    } catch (_) {
      return false;
    }
  }

  selectDirBtn && selectDirBtn.addEventListener('click', function () {
    fetch('/api/select-output-dir', { method: 'POST' })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (data.success && data.path) {
          outputPathInput.value = data.path;
        }
      })
      .catch(function () { showToast('选择目录失败'); });
  });

  extractBtn && extractBtn.addEventListener('click', function () {
    var url = (urlInput.value || '').trim();
    var outputPath = (outputPathInput.value || '').trim();

    if (!url) {
      showToast('请输入网页链接');
      urlInput.focus();
      return;
    }
    if (!isValidUrl(url)) {
      showToast('请输入有效的网页链接（需以 http:// 或 https:// 开头）');
      urlInput.focus();
      return;
    }
    if (!outputPath) {
      showToast('请选择输出目录');
      return;
    }

    extractBtn.disabled = true;
    cancelBtn.hidden = false;
    setStatus('正在提交提取任务...');

    var cookie = cookieInput ? (cookieInput.value || '').trim() : '';
    var payload = { url: url, outputPath: outputPath };
    if (cookie) payload.cookie = cookie;

    fetch('/api/web-archive/extract', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (data.success && data.task) {
          currentTaskId = data.task.id;
          setStatus('任务已提交，正在提取...');
          startPolling(data.task.id);
        } else {
          extractBtn.disabled = false;
          cancelBtn.hidden = true;
          setStatus(data.error || '提交失败');
          showToast(data.error || '提交失败');
        }
      })
      .catch(function () {
        extractBtn.disabled = false;
        cancelBtn.hidden = true;
        setStatus('网络错误，提交失败');
        showToast('网络错误，提交失败');
      });
  });

  cancelBtn && cancelBtn.addEventListener('click', function () {
    if (!currentTaskId) return;
    fetch('/api/tasks/' + currentTaskId, { method: 'DELETE' })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (!data.success) throw new Error(data.error || '取消失败');
        setStatus('取消请求已提交，正在等待任务停止...');
        cancelBtn.disabled = true;
        showToast('取消请求已接收');
        startPolling(currentTaskId);
      })
      .catch(function (error) { showToast(error.message || '取消失败'); });
  });

  function startPolling(taskId) {
    stopPolling();
    currentTaskId = taskId;
    pollTimer = setTimeout(function () { pollTask(taskId); }, pollInFlight ? 100 : 0);
  }

  function stopPolling() {
    if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  }

  function pollTask(taskId) {
    if (pollInFlight) {
      if (currentTaskId === taskId) {
        pollTimer = setTimeout(function () { pollTask(taskId); }, 100);
      }
      return;
    }
    pollInFlight = true;
    fetch('/api/tasks/' + taskId)
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (!data.success || !data.task) return;
        var task = data.task;
        updateTaskUI(task);
        if (task.status === 'completed') {
          stopPolling();
          extractBtn.disabled = false;
          cancelBtn.disabled = false;
          cancelBtn.hidden = true;
          setStatus('提取完成');
          showResult(task);
        } else if (task.status === 'failed' || task.status === 'cancelled') {
          stopPolling();
          extractBtn.disabled = false;
          cancelBtn.disabled = false;
          cancelBtn.hidden = true;
          setStatus(task.status === 'cancelled' ? '任务已取消' : [task.error || '任务失败', ...(task.guidance?.steps || [])].join(' '));
          showToast(task.status === 'cancelled' ? '任务已取消' : (task.error || '任务失败'));
        } else if (task.status === 'running') {
          setStatus(task.stage || '正在处理...');
        }
      })
      .catch(function () {})
      .finally(function () {
        pollInFlight = false;
        if (pollTimer && currentTaskId === taskId) {
          pollTimer = setTimeout(function () { pollTask(taskId); }, 2000);
        }
      });
  }

  function updateTaskUI(task) {
    var item = document.querySelector('[data-task-id="' + task.id + '"]');
    if (!item) {
      item = document.createElement('div');
      item.className = 'web-archive-task-item';
      item.setAttribute('data-task-id', task.id);
      taskList.appendChild(item);
      taskEmpty && (taskEmpty.hidden = true);
    }
    item.innerHTML =
      '<span class="task-title">' + escapeHtml(task.title) + '</span>' +
      '<span class="task-stage">' + escapeHtml(task.stage || '') + '</span>' +
      '<span class="task-status ' + task.status + '">' + statusLabel(task.status) + '</span>';
  }

  function statusLabel(s) {
    var map = {
      pending: '等待中',
      running: '处理中',
      completed: '已完成',
      failed: '失败',
      cancelled: '已取消',
      skipped: '已跳过',
    };
    return map[s] || s;
  }

  function showResult(task) {
    var result = task.result || {};
    resultArea.hidden = false;
    resultInfo.innerHTML =
      '<div><strong>页面标题:</strong> ' + escapeHtml(result.title || '-') + '</div>' +
      '<div><strong>原始链接:</strong> ' + escapeHtml(result.url || '-') + '</div>' +
      '<div><strong>提取模式:</strong> ' + escapeHtml(extractModeLabel(result.extractMode)) + '</div>' +
      '<div><strong>图片数量:</strong> ' + (result.imageCount || 0) + ' 张</div>' +
      '<div><strong>输出目录:</strong> ' + escapeHtml(result.outputDir || '-') + '</div>' +
      '<div><strong>Markdown 文件:</strong> ' + escapeHtml(result.markdownPath || '-') + '</div>';

    var hasDir = !!(result.outputDir && result.outputDir.trim());
    var hasMd = !!(result.markdownPath && result.markdownPath.trim());
    openDirBtn.disabled = !hasDir;
    openMdBtn.disabled = !hasMd;

    openDirBtn.onclick = function () {
      if (!result.outputDir) {
        showToast('输出目录未就绪，请稍后重试');
        return;
      }
      fetch('/api/open-output-path', {
        method: 'POST',
        headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
        body: 'path=' + encodeURIComponent(result.outputDir),
      }).then(function (r) { return r.json(); }).then(function (data) {
        if (!data.success) { showToast(data.error || '打开目录失败'); }
      }).catch(function () { showToast('打开目录失败'); });
    };

    openMdBtn.onclick = function () {
      if (!result.markdownPath) {
        showToast('Markdown 文件未就绪，请稍后重试');
        return;
      }
      fetch('/api/open-output-file', {
        method: 'POST',
        headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
        body: 'path=' + encodeURIComponent(result.markdownPath),
      }).then(function (r) { return r.json(); }).then(function (data) {
        if (!data.success) { showToast(data.error || '打开文件失败'); }
      }).catch(function () { showToast('打开文件失败'); });
    };
  }

  function escapeHtml(str) {
    var div = document.createElement('div');
    div.textContent = str || '';
    return div.innerHTML;
  }

  function extractModeLabel(mode) {
    var map = {
      crawl4ai: '智能抓取',
      requests: '直接获取',
      playwright: '浏览器渲染',
    };
    return map[mode] || (mode || '-');
  }

  function loadTaskList() {
    fetch('/api/tasks?kind=web_archive')
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (!data.success || !data.tasks || data.tasks.length === 0) {
          taskEmpty.hidden = false;
          return;
        }
        taskEmpty.hidden = true;
        taskList.innerHTML = '';
        data.tasks.forEach(function (task) {
          var item = document.createElement('div');
          item.className = 'web-archive-task-item';
          item.setAttribute('data-task-id', task.id);
          item.innerHTML =
            '<span class="task-title">' + escapeHtml(task.title) + '</span>' +
            '<span class="task-stage">' + escapeHtml(task.stage || '') + '</span>' +
            '<span class="task-status ' + task.status + '">' + statusLabel(task.status) + '</span>';
          taskList.appendChild(item);
          item.addEventListener('click', function () {
            currentTaskId = task.id;
            updateTaskUI(task);
            if (task.status === 'completed') {
              setStatus('提取完成');
              showResult(task);
            } else if (task.status === 'pending' || task.status === 'running') {
              extractBtn.disabled = true;
              cancelBtn.disabled = false;
              cancelBtn.hidden = false;
              setStatus(task.stage || '正在处理...');
              startPolling(task.id);
            }
          });
        });
        var activeTask = data.tasks.find(function (task) {
          return task.status === 'pending' || task.status === 'running';
        });
        if (activeTask) {
          extractBtn.disabled = true;
          cancelBtn.disabled = false;
          cancelBtn.hidden = false;
          setStatus(activeTask.stage || '正在恢复任务状态...');
          startPolling(activeTask.id);
        }
      })
      .catch(function () {});
  }

  loadTaskList();
})();
