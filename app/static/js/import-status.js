// 轮询导入任务状态；状态变化后刷新页面显示结果。
(function () {
  'use strict';
  var panel = document.getElementById('job-panel');
  if (!panel || !panel.dataset.pollUrl || !window.fetch) return;
  var current = panel.dataset.status;
  var failures = 0;

  function poll() {
    fetch(panel.dataset.pollUrl, {
      credentials: 'same-origin',
      headers: { 'X-Requested-With': 'fetch', 'Accept': 'application/json' }
    }).then(function (response) {
      if (response.status === 401) { window.location.reload(); return null; }
      return response.json();
    }).then(function (data) {
      if (!data) return;
      failures = 0;
      if (data.status !== current) { window.location.reload(); return; }
      setTimeout(poll, 2000);
    }).catch(function () {
      failures += 1;
      var note = document.getElementById('busy-note');
      if (note) note.textContent = '暂时无法获取最新状态，正在重试…';
      setTimeout(poll, Math.min(10000, 2000 * (failures + 1)));
    });
  }
  setTimeout(poll, 2000);
})();
