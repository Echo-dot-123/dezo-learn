// 标记 JS 可用（用于渐进增强样式），并处理手机端目录折叠。
document.documentElement.classList.add('js');

document.addEventListener('DOMContentLoaded', function () {
  var toc = document.querySelector('.toc');
  if (!toc) return;
  var toggle = toc.querySelector('.toc-toggle');
  if (!toggle) return;
  toggle.addEventListener('click', function () {
    var open = toc.classList.toggle('is-open');
    toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
  });
  toc.querySelectorAll('.toc-list a').forEach(function (link) {
    link.addEventListener('click', function () {
      toc.classList.remove('is-open');
      toggle.setAttribute('aria-expanded', 'false');
    });
  });
});

// 窄屏顶部导航：“菜单”按钮展开/收起（没有 JS 时导航始终展开）
document.addEventListener('DOMContentLoaded', function () {
  var toggle = document.querySelector('.nav-toggle');
  var nav = document.getElementById('site-nav');
  if (!toggle || !nav) return;
  function setOpen(open) {
    nav.classList.toggle('is-open', open);
    toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    toggle.textContent = open ? '收起' : '菜单';
  }
  toggle.addEventListener('click', function () { setOpen(!nav.classList.contains('is-open')); });
  document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape' && nav.classList.contains('is-open')) { setOpen(false); toggle.focus(); }
  });
});

// 带 data-confirm 的表单在提交前确认（不使用内联脚本，满足严格的内容安全策略）
document.addEventListener('submit', function (event) {
  var message = event.target && event.target.getAttribute && event.target.getAttribute('data-confirm');
  if (message && !window.confirm(message)) event.preventDefault();
});

// 页脚访问统计：页面打开期间每分钟发一次心跳（保持“在线”），并刷新页脚数字；页面在后台时暂停
document.addEventListener('DOMContentLoaded', function () {
  var box = document.getElementById('site-stats');
  if (!box || !window.fetch) return;
  var url = box.getAttribute('data-ping-url'), timer = null, busy = false;
  function format(n) { return String(n).replace(/\B(?=(\d{3})+(?!\d))/g, ','); }
  function ping() {
    if (busy || document.hidden) return;
    busy = true;
    fetch(url, { method: 'POST', credentials: 'same-origin', cache: 'no-store' })
      .then(function (r) { return r.ok && r.status !== 204 ? r.json() : null; })
      .then(function (data) {
        if (!data) return;
        ['total_visits', 'today', 'online'].forEach(function (key) {
          var el = box.querySelector('[data-stat="' + key + '"]');
          if (el && typeof data[key] === 'number') el.textContent = format(data[key]);
        });
      })
      .catch(function () {})
      .then(function () { busy = false; });
  }
  function start() { if (!timer) timer = setInterval(ping, 60000); }
  function stop() { if (timer) { clearInterval(timer); timer = null; } }
  document.addEventListener('visibilitychange', function () {
    if (document.hidden) stop(); else { ping(); start(); }
  });
  start();
});

// 文章里的图片：点击放大预览（大图查看）。支持 ← → 切换、Esc / 点空白处 / ✕ 关闭、点图片切换“适应屏幕 / 原始大小”。
document.addEventListener('DOMContentLoaded', function () {
  var images = Array.prototype.slice.call(document.querySelectorAll('.article .prose img'));
  if (!images.length) return;
  var box = null, stage, big, caption, btnClose, btnPrev, btnNext, current = -1, opener = null;

  function build() {
    box = document.createElement('div');
    box.className = 'lightbox';
    box.hidden = true;
    box.setAttribute('role', 'dialog');
    box.setAttribute('aria-modal', 'true');
    box.setAttribute('aria-label', '图片预览');
    box.innerHTML = '<button type="button" class="lb-btn lb-close" aria-label="关闭预览">\u2715</button>' +
      '<button type="button" class="lb-btn lb-prev" aria-label="上一张">\u2039</button>' +
      '<button type="button" class="lb-btn lb-next" aria-label="下一张">\u203a</button>' +
      '<div class="lb-stage"><img class="lb-img" alt=""></div><p class="lb-caption" aria-live="polite"></p>';
    document.body.appendChild(box);
    stage = box.querySelector('.lb-stage');
    big = box.querySelector('.lb-img');
    caption = box.querySelector('.lb-caption');
    btnClose = box.querySelector('.lb-close');
    btnPrev = box.querySelector('.lb-prev');
    btnNext = box.querySelector('.lb-next');
    btnClose.addEventListener('click', close);
    btnPrev.addEventListener('click', function () { show(current - 1); });
    btnNext.addEventListener('click', function () { show(current + 1); });
    big.addEventListener('click', function (event) { event.stopPropagation(); box.classList.toggle('is-zoomed'); });
    box.addEventListener('click', function (event) { if (event.target === box || event.target === stage) close(); });
    // 监听整个页面：点大图等操作会让焦点落到 body 上，只监听预览框的话 Esc / Tab 会失效
    document.addEventListener('keydown', function (event) {
      if (box.hidden) return;
      if (event.key === 'Escape') { event.preventDefault(); close(); }
      else if (event.key === 'ArrowLeft') { event.preventDefault(); show(current - 1); }
      else if (event.key === 'ArrowRight') { event.preventDefault(); show(current + 1); }
      else if (event.key === 'Tab') {                       // 焦点只在预览框内循环
        var items = [btnClose, btnPrev, btnNext].filter(function (b) { return !b.hidden; });
        var first = items[0], last = items[items.length - 1];
        if (items.indexOf(document.activeElement) === -1) { event.preventDefault(); (event.shiftKey ? last : first).focus(); }
        else if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
      }
    });
  }

  function show(index) {
    if (index < 0 || index >= images.length) return;
    current = index;
    var source = images[index];
    box.classList.remove('is-zoomed');
    big.src = source.currentSrc || source.src;
    big.alt = source.alt || '';
    var label = (source.alt || '').trim();
    caption.textContent = (label ? label + '　' : '') + (images.length > 1 ? (index + 1) + ' / ' + images.length : '');
    btnPrev.hidden = index === 0;
    btnNext.hidden = index === images.length - 1;
  }

  function open(index) {
    if (!box) build();
    opener = images[index];
    show(index);
    box.hidden = false;
    document.documentElement.classList.add('lb-open');
    btnClose.focus();
  }

  function close() {
    if (!box || box.hidden) return;
    box.hidden = true;
    big.removeAttribute('src');
    document.documentElement.classList.remove('lb-open');
    if (opener) opener.focus();
  }

  images.forEach(function (img, index) {
    img.setAttribute('tabindex', '0');
    img.setAttribute('role', 'button');
    img.setAttribute('aria-label', '查看大图' + (img.alt ? '：' + img.alt : ''));
    img.addEventListener('click', function () { open(index); });
    img.addEventListener('keydown', function (event) {
      if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); open(index); }
    });
  });
});
