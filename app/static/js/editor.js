// 后台编辑器：实时预览（服务端渲染与清理）、图片上传与插入、未保存提示。
(function () {
  'use strict';
  var editor = document.getElementById('editor');
  var textarea = document.getElementById('body_markdown');
  if (!editor || !textarea) return;

  var csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content || '';
  var previewUrl = editor.dataset.previewUrl;
  var surface = document.getElementById('preview-surface');
  var tabEdit = document.getElementById('tab-edit');
  var tabPreview = document.getElementById('tab-preview');
  var paneEdit = document.getElementById('pane-edit');
  var panePreview = document.getElementById('pane-preview');
  var form = document.getElementById('article-form');
  var dirtyNote = document.getElementById('dirty-note');
  var dirty = false;
  var timer = null;
  var requestId = 0;

  function markDirty() {
    dirty = true;
    if (dirtyNote) dirtyNote.hidden = false;
  }
  form.addEventListener('input', markDirty);
  form.addEventListener('submit', function () { dirty = false; });
  window.addEventListener('beforeunload', function (event) {
    if (dirty) { event.preventDefault(); event.returnValue = ''; }
  });

  function renderPreview() {
    var mine = ++requestId;
    surface.setAttribute('aria-busy', 'true');
    fetch(previewUrl, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf, 'X-Requested-With': 'fetch', 'Accept': 'application/json' },
      body: JSON.stringify({ markdown: textarea.value })
    }).then(function (response) {
      return response.json().then(function (data) { return { ok: response.ok, data: data }; });
    }).then(function (result) {
      if (mine !== requestId) return;
      if (result.ok && result.data.ok) {
        // 该 HTML 已由服务端白名单清理。
        surface.innerHTML = result.data.html || '<p class="muted">正文为空。</p>';
      } else {
        surface.textContent = '预览失败：' + ((result.data && result.data.error) || '请稍后重试');
      }
    }).catch(function () {
      if (mine === requestId) surface.textContent = '预览失败：网络异常，请稍后重试。';
    }).then(function () {
      if (mine === requestId) surface.removeAttribute('aria-busy');
    });
  }

  function selectTab(name) {
    var preview = name === 'preview';
    tabEdit.setAttribute('aria-selected', preview ? 'false' : 'true');
    tabPreview.setAttribute('aria-selected', preview ? 'true' : 'false');
    tabEdit.classList.toggle('is-active', !preview);
    tabPreview.classList.toggle('is-active', preview);
    paneEdit.hidden = preview;
    panePreview.hidden = !preview;
    if (preview) renderPreview();
  }
  tabEdit.addEventListener('click', function () { selectTab('edit'); });
  tabPreview.addEventListener('click', function () { selectTab('preview'); });

  // 宽屏下并排显示并实时刷新；窄屏下用标签切换。
  var wide = window.matchMedia('(min-width: 1000px)');
  function layout() {
    editor.classList.toggle('is-split', wide.matches);
    if (wide.matches) {
      paneEdit.hidden = false;
      panePreview.hidden = false;
      renderPreview();
    } else {
      selectTab(tabPreview.getAttribute('aria-selected') === 'true' ? 'preview' : 'edit');
    }
  }
  if (wide.addEventListener) wide.addEventListener('change', layout); else wide.addListener(layout);
  textarea.addEventListener('input', function () {
    if (!wide.matches) return;
    clearTimeout(timer);
    timer = setTimeout(renderPreview, 450);
  });
  layout();

  function insertAtCursor(text) {
    var start = textarea.selectionStart;
    var end = textarea.selectionEnd;
    var before = textarea.value.slice(0, start);
    var after = textarea.value.slice(end);
    var prefix = before && !before.endsWith('\n') ? '\n\n' : '';
    textarea.value = before + prefix + text + '\n\n' + after;
    var pos = (before + prefix + text + '\n\n').length;
    textarea.focus();
    textarea.setSelectionRange(pos, pos);
    markDirty();
    if (wide.matches) renderPreview();
  }

  // ---- 在正文里直接粘贴 / 拖入图片：在光标处上传并插入，无需先保存到本地 ----
  var imageUrl = editor.dataset.imageUrl || '';
  var pasteStatus = document.getElementById('paste-status');
  var MAX_PASTE_MB = 10;
  var uploadCounter = 0;

  function say(text) { if (pasteStatus) pasteStatus.textContent = text; }

  var IMAGE_EXT = /\.(png|jpe?g|webp|gif|bmp)$/i;
  function isImageFile(file) {
    return !!file && (/^image\//.test(file.type) || (!file.type && IMAGE_EXT.test(file.name || '')));
  }

  // 剪贴板里的图片有两种形态：截图/网页里“复制图片”是图片数据；资源管理器里复制图片文件是文件（类型可能为空）。
  // 优先看 files（两种形态都会出现在这里），没有再看 items。
  function imageFilesFrom(dt) {
    var out = [], seen = {};
    function add(file) {
      if (!isImageFile(file)) return;
      var key = (file.name || '') + ':' + file.size + ':' + file.type;
      if (!seen[key]) { seen[key] = true; out.push(file); }
    }
    var files = dt.files || [];
    for (var i = 0; i < files.length; i++) add(files[i]);
    if (!out.length && dt.items) {
      for (var j = 0; j < dt.items.length; j++) {
        if (dt.items[j].kind === 'file') add(dt.items[j].getAsFile());
      }
    }
    return out;
  }

  function pasteName(file) {
    var d = new Date();
    var pad = function (n) { return (n < 10 ? '0' : '') + n; };
    var ext = ((file.type || '').split('/')[1] || (file.name || '').split('.').pop() || 'png').replace('jpeg', 'jpg').replace(/[^a-z0-9]/g, '');
    if (file.name && !/^image\.(png|jpe?g|webp|gif)$/i.test(file.name)) return file.name;  // 拖入的文件保留原文件名
    return '粘贴图片-' + d.getFullYear() + pad(d.getMonth() + 1) + pad(d.getDate()) + '-' + pad(d.getHours()) + pad(d.getMinutes()) + pad(d.getSeconds()) + '.' + ext;
  }

  // 先在光标处放一个占位符，上传完成后精确替换它，期间继续输入也不会错位
  function insertPlaceholder(token) {
    var start = textarea.selectionStart, end = textarea.selectionEnd;
    var before = textarea.value.slice(0, start), after = textarea.value.slice(end);
    // 图片独占一段：前后补到恰好一个空行，不叠加已有的换行
    var prefix = !before || before.endsWith('\n\n') ? '' : (before.endsWith('\n') ? '\n' : '\n\n');
    var suffix = !after ? '\n\n' : (after.startsWith('\n\n') ? '' : (after.startsWith('\n') ? '\n' : '\n\n'));
    textarea.value = before + prefix + token + suffix + after;
    var pos = (before + prefix + token + suffix).length;
    textarea.setSelectionRange(pos, pos);
    markDirty();
  }

  function replaceToken(token, replacement) {
    var index = textarea.value.indexOf(token);
    if (index < 0) return false;  // 占位符已被用户删掉：不再插入
    var cursor = textarea.selectionStart, cursorEnd = textarea.selectionEnd;
    textarea.value = textarea.value.slice(0, index) + replacement + textarea.value.slice(index + token.length);
    var delta = replacement.length - token.length;
    textarea.setSelectionRange(cursor > index ? cursor + delta : cursor, cursorEnd > index ? cursorEnd + delta : cursorEnd);
    return true;
  }

  function uploadPasted(file) {
    var id = ++uploadCounter;
    var token = '![上传中 ' + id + '…]()';
    var name = pasteName(file);
    insertPlaceholder(token);
    say('正在上传「' + name + '」…');
    var data = new FormData();
    data.append('csrf_token', csrf);
    data.append('image', file, name);
    fetch(imageUrl, { method: 'POST', credentials: 'same-origin', body: data,
                      headers: { 'X-CSRFToken': csrf, 'X-Requested-With': 'fetch', 'Accept': 'application/json' } })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
      .then(function (res) {
        if (res.ok && res.d.ok) {
          replaceToken(token, res.d.markdown);
          say('图片已插入。别忘了保存。');
          appendToGallery(res.d);
        } else {
          replaceToken(token, '');
          say('图片上传失败：' + ((res.d && res.d.error) || '请重试'));
        }
        markDirty();
        if (wide.matches) renderPreview();
      })
      .catch(function () {
        replaceToken(token, '');
        say('图片上传失败：网络异常，请重试。');
      });
  }

  function appendToGallery(d) {
    var galleryList = document.getElementById('image-list');
    if (!galleryList) return;
    var empty = document.getElementById('image-empty');
    if (empty) empty.remove();
    var li = document.createElement('li');
    li.className = 'image-item';
    li.dataset.markdown = d.markdown;
    var img = document.createElement('img');
    img.src = d.url; img.alt = ''; img.loading = 'lazy';
    var meta = document.createElement('div'); meta.className = 'image-meta';
    var nm = document.createElement('span'); nm.className = 'image-name'; nm.textContent = d.name;
    var btn = document.createElement('button'); btn.type = 'button'; btn.className = 'link-button insert-image'; btn.textContent = '插入正文';
    meta.appendChild(nm); meta.appendChild(btn); li.appendChild(img); li.appendChild(meta);
    galleryList.appendChild(li);
  }

  function handleImages(files) {
    if (!imageUrl) { say('新文章请先点“保存”，保存之后就可以粘贴或拖入图片。'); return; }
    files.forEach(function (file) {
      if (file.size > MAX_PASTE_MB * 1024 * 1024) { say('图片「' + (file.name || '剪贴板图片') + '」超过 ' + MAX_PASTE_MB + ' MB，已跳过。'); return; }
      uploadPasted(file);
    });
  }

  textarea.addEventListener('paste', function (event) {
    var cd = event.clipboardData;
    if (!cd) return;
    var files = imageFilesFrom(cd);
    if (!files.length) return;          // 普通文字粘贴保持浏览器默认行为
    event.preventDefault();
    handleImages(files);
  });
  textarea.addEventListener('dragover', function (event) {
    if (event.dataTransfer && Array.prototype.indexOf.call(event.dataTransfer.types || [], 'Files') >= 0) event.preventDefault();
  });
  textarea.addEventListener('drop', function (event) {
    var dt = event.dataTransfer;
    if (!dt || !dt.files || !dt.files.length) return;
    var files = imageFilesFrom(dt);
    if (!files.length) return;
    event.preventDefault();
    textarea.focus();
    handleImages(files);
  });

  // ---- Markdown 格式工具栏、快捷键、列表回车续写 ----
  // 通过 execCommand('insertText') 修改正文，浏览器的撤销（Ctrl+Z）可以回退；不支持时退回 setRangeText。
  function replaceRange(start, end, text, selStart, selEnd) {
    textarea.focus();
    textarea.setSelectionRange(start, end);
    var done = false;
    try { done = document.execCommand('insertText', false, text); } catch (e) { done = false; }
    if (!done) {
      textarea.setRangeText(text, start, end, 'end');
      textarea.dispatchEvent(new Event('input', { bubbles: true }));
    }
    textarea.setSelectionRange(selStart, selEnd);
  }

  function selection() {
    var start = textarea.selectionStart, end = textarea.selectionEnd;
    return { start: start, end: end, text: textarea.value.slice(start, end) };
  }

  function wrapInline(before, after, placeholder) {
    var s = selection(), v = textarea.value;
    var bl = before.length, al = after.length;
    var hasOuter = v.slice(s.start - bl, s.start) === before && v.slice(s.end, s.end + al) === after;
    if (before === '*' && hasOuter && (v.charAt(s.start - 2) === '*' || v.charAt(s.end + 1) === '*')) hasOuter = false;  // 属于 **加粗**，不是斜体
    if (hasOuter) {                                   // 已被包住 → 取消
      replaceRange(s.start - bl, s.end + al, s.text, s.start - bl, s.end - bl);
    } else if (s.text.length > bl + al && s.text.indexOf(before) === 0 && s.text.slice(-al) === after && !(before === '*' && s.text.indexOf('**') === 0)) {
      var inner = s.text.slice(bl, s.text.length - al);
      replaceRange(s.start, s.end, inner, s.start, s.start + inner.length);
    } else if (!s.text) {
      replaceRange(s.start, s.end, before + placeholder + after, s.start + bl, s.start + bl + placeholder.length);
    } else {
      replaceRange(s.start, s.end, before + s.text + after, s.start + bl, s.start + bl + s.text.length);
    }
  }

  function lineRange() {
    var s = selection(), v = textarea.value;
    var start = v.lastIndexOf('\n', s.start - 1) + 1;
    var nl = v.indexOf('\n', s.end > s.start && v.charAt(s.end - 1) === '\n' ? s.end - 1 : s.end);
    var end = nl < 0 ? v.length : nl;
    return { start: start, end: end, text: v.slice(start, end) };
  }

  function prefixLines(kind) {
    var r = lineRange(), lines = r.text.split('\n');
    var out;
    if (kind === 'heading') {
      out = lines.map(function (line) {
        var m = line.match(/^(#{1,6})\s+(.*)$/);
        if (!m) return '## ' + line;
        var level = m[1].length;
        return level >= 4 ? m[2] : '#'.repeat(level + 1) + ' ' + m[2];   // ## → ### → #### → 无
      });
    } else {
      var re = { quote: /^>\s?/, ul: /^[-*+]\s(?!\[[ xX]\]\s)/, task: /^[-*+]\s\[[ xX]\]\s/, ol: /^\d+\.\s/ }[kind];
      var allOn = lines.every(function (l) { return l.trim() === '' || re.test(l); });
      var n = 0;
      out = lines.map(function (line) {
        if (allOn) return line.replace(re, '');
        if (line.trim() === '') return line;
        var bare = line.replace(/^(>\s?|[-*+]\s\[[ xX]\]\s|[-*+]\s|\d+\.\s)/, '');
        n += 1;
        return { quote: '> ', ul: '- ', task: '- [ ] ', ol: n + '. ' }[kind] + bare;
      });
    }
    var text = out.join('\n');
    replaceRange(r.start, r.end, text, r.start, r.start + text.length);
  }

  function insertBlock(text, selectFrom, selectLen) {
    // 块级内容独占一段：与前后文字之间恰好留一个空行（已有换行的不重复补）
    var s = selection(), v = textarea.value;
    var before = v.slice(0, s.start), after = v.slice(s.end);
    var lead = !before || before.endsWith('\n\n') ? '' : (before.endsWith('\n') ? '\n' : '\n\n');
    var tail = after.startsWith('\n\n') ? '' : (after.startsWith('\n') ? '\n' : '\n\n');
    replaceRange(s.start, s.end, lead + text + tail, s.start + lead.length + selectFrom, s.start + lead.length + selectFrom + selectLen);
  }

  function codeBlock() {
    var s = selection();
    if (!s.text) { insertBlock('```\n代码\n```', 4, 2); return; }
    var body = s.text.replace(/^\n+|\n+$/g, '');
    insertBlock('```\n' + body + '\n```', 4, body.length);
  }

  function link() {
    var s = selection();
    if (/^https?:\/\/\S+$/.test(s.text)) {
      replaceRange(s.start, s.end, '[链接文字](' + s.text + ')', s.start + 1, s.start + 5);
    } else if (s.text) {
      replaceRange(s.start, s.end, '[' + s.text + '](https://)', s.start + s.text.length + 3, s.start + s.text.length + 11);
    } else {
      replaceRange(s.start, s.end, '[链接文字](https://)', s.start + 1, s.start + 5);
    }
  }

  // 荧光笔 / 彩色文字：选中文字再点；已经包着同类标记时，换颜色或再点一次取消
  function wrapColored(openRe, openNew, close, placeholder) {
    var s = selection(), v = textarea.value;
    var left = v.slice(Math.max(0, s.start - 12), s.start);
    var m = left.match(openRe);
    if (m && v.slice(s.end, s.end + close.length) === close) {
      var os = s.start - m[0].length;
      if (m[0] === openNew) {
        replaceRange(os, s.end + close.length, s.text, os, os + s.text.length);
      } else {
        replaceRange(os, s.start, openNew, os + openNew.length, os + openNew.length + s.text.length);
      }
      return;
    }
    if (!s.text) {
      replaceRange(s.start, s.end, openNew + placeholder + close, s.start + openNew.length, s.start + openNew.length + placeholder.length);
    } else {
      replaceRange(s.start, s.end, openNew + s.text + close, s.start + openNew.length, s.start + openNew.length + s.text.length);
    }
  }
  var HL_RE = /==(?:[黄绿蓝红粉紫橙灰]色?[:：])?$/, TC_RE = /\{(?:[红绿蓝橙紫灰]色?[:：])$/;
  function highlight(color) {
    wrapColored(HL_RE, !color || color === '黄' ? '==' : '==' + color + ':', '==', '重点文字');
  }
  function textColor(color) { wrapColored(TC_RE, '{' + color + ':', '}', '文字'); }

  // 提示框：独占一段，选中的文字会成为框里的内容
  function callout(kind) {
    var s = selection();
    var head = '::: ' + kind + '\n';
    if (!s.text) { insertBlock(head + '内容\n:::', head.length, 2); return; }
    var body = s.text.replace(/^\n+|\n+$/g, '');
    insertBlock(head + body + '\n:::', head.length, body.length);
  }

  // 句子缩进：行首的全角空格（U+3000）个数 = 缩进的字数，每一级 2 个（一个汉字宽的 2 倍），最多 6 级。
  // 代码块里、列表项里改用 2 个半角空格（保持代码和嵌套列表正确）；标题、表格、引用、代码围栏所在行不处理。
  var IND = '\u3000', IND_MAX = 12;
  function indentLines(direction) {
    var v = textarea.value, r = lineRange(), s = selection();
    var before = v.slice(0, r.start).split('\n');
    before.pop();                                           // 去掉“当前行之前的半行”
    var inFence = false;
    before.forEach(function (l) { if (/^ {0,3}(```|~~~)/.test(l)) inFence = !inFence; });
    var lines = r.text.split('\n'), deltas = [];
    var out = lines.map(function (line) {
      var fenceLine = /^ {0,3}(```|~~~)/.test(line);
      if (fenceLine) { inFence = !inFence; deltas.push(0); return line; }
      if (line.trim() === '' && direction > 0) { deltas.push(0); return line; }
      var next = line;
      if (inFence || /^\s*([-*+]|\d+[.)])\s/.test(line)) {
        next = direction > 0 ? '  ' + line : line.replace(/^ {1,2}/, '');
      } else if (!/^\s*(#{1,6}\s|\||>|-{3,}\s*$|\*{3,}\s*$)/.test(line)) {
        var n = line.length - line.replace(new RegExp('^' + IND + '+'), '').length;
        if (direction > 0) next = n >= IND_MAX ? line : IND + IND + line;
        else next = n ? line.slice(Math.min(2, n)) : line;
      }
      deltas.push(next.length - line.length);
      return next;
    });
    var text = out.join('\n'), total = deltas.reduce(function (a, b) { return a + b; }, 0);
    if (text === r.text) return;
    var newStart = Math.max(r.start, s.start + deltas[0]);
    replaceRange(r.start, r.end, text, newStart, Math.max(newStart, s.end + total));
  }

  var TABLE = '| 列1 | 列2 | 列3 |\n| --- | --- | --- |\n| 内容 | 内容 | 内容 |\n| 内容 | 内容 | 内容 |';
  var actions = {
    bold: function () { wrapInline('**', '**', '加粗文字'); },
    italic: function () { wrapInline('*', '*', '斜体文字'); },
    strike: function () { wrapInline('~~', '~~', '删除的文字'); },
    code: function () { wrapInline('`', '`', '代码'); },
    mark: function () { highlight(''); },
    codeblock: codeBlock,
    link: link,
    heading: function () { prefixLines('heading'); },
    quote: function () { prefixLines('quote'); },
    ul: function () { prefixLines('ul'); },
    ol: function () { prefixLines('ol'); },
    task: function () { prefixLines('task'); },
    table: function () { insertBlock(TABLE, 2, 2); },
    indent: function () { indentLines(1); },
    outdent: function () { indentLines(-1); },
    hr: function () { insertBlock('---', 3, 0); },
    br: function () { var e = selection().end; replaceRange(e, e, '<br>', e + 4, e + 4); },
    image: function () {
      if (!imageUrl) { say('新文章请先点“保存”，保存之后就可以上传图片。'); return; }
      document.getElementById('md-image-input').click();
    }
  };

  var bar = document.getElementById('md-toolbar');
  if (bar) {
    bar.addEventListener('mousedown', function (event) {   // 点按钮时不要让文本框失去选区
      if (event.target.closest('button')) event.preventDefault();
    });
    bar.addEventListener('click', function (event) {
      var button = event.target.closest('button[data-md]');
      if (!button || !actions[button.dataset.md]) return;
      actions[button.dataset.md]();
      textarea.focus();
    });
    // 下拉：荧光笔颜色 / 文字颜色 / 提示框。选完立即应用并复位，文本框保持焦点与选区
    var pickers = { 'md-hl': highlight, 'md-color': textColor, 'md-callout': callout };
    bar.addEventListener('change', function (event) {
      var select = event.target.closest('select');
      if (!select || !pickers[select.id]) return;
      var value = select.value;
      select.selectedIndex = 0;
      if (value) { pickers[select.id](value); textarea.focus(); }
    });
    var imageInput = document.getElementById('md-image-input');
    if (imageInput) imageInput.addEventListener('change', function () {
      handleImages(Array.prototype.slice.call(imageInput.files));
      imageInput.value = '';
    });
  }

  // Tab / Shift+Tab 调整缩进；为了不把键盘用户“困”在文本框里，按 Esc 之后的下一次 Tab 照常切换焦点
  var tabEscapes = false;
  textarea.addEventListener('blur', function () { tabEscapes = false; });
  textarea.addEventListener('keydown', function (event) {
    if (event.key === 'Escape') { tabEscapes = true; return; }
    if (event.key === 'Tab' && !event.ctrlKey && !event.metaKey && !event.altKey && !event.isComposing) {
      if (tabEscapes) { tabEscapes = false; return; }
      event.preventDefault();
      indentLines(event.shiftKey ? -1 : 1);
      return;
    }
    tabEscapes = false;
    var mod = event.ctrlKey || event.metaKey;
    if (mod && !event.shiftKey && !event.altKey) {
      var key = event.key.toLowerCase();
      var map = { b: 'bold', i: 'italic', k: 'link' };
      if (map[key]) { event.preventDefault(); actions[map[key]](); return; }
    }
    // 列表里按回车：自动续写下一项；空项再按回车结束列表。输入法候选确认时的回车不处理。
    if (event.key !== 'Enter' || event.shiftKey || event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.isComposing || event.keyCode === 229) return;
    var s = selection();
    if (s.start !== s.end) return;
    var v = textarea.value;
    var ls = v.lastIndexOf('\n', s.start - 1) + 1;
    var le = v.indexOf('\n', s.start); le = le < 0 ? v.length : le;
    if (s.start !== le) return;                       // 只在行尾续写
    var current = v.slice(ls, le);
    var ind = current.match(new RegExp('^' + IND + '+(?=\\S)'));
    if (ind && !/^\s*([-*+]|\d+\.)\s/.test(current)) {   // 缩进过的句子：回车后新的一行沿用同样的缩进，方便连续写同一层
      event.preventDefault();
      replaceRange(s.start, s.end, '\n' + ind[0], s.start + 1 + ind[0].length, s.start + 1 + ind[0].length);
      return;
    }
    var m = current.match(/^(\s*)([-*+]|(\d+)\.)(\s\[[ xX]\])?\s(.*)$/);
    if (!m) return;
    event.preventDefault();
    if (!m[5].trim()) {                               // 空项：去掉标记，结束列表
      replaceRange(ls, le, '', ls, ls);
      return;
    }
    var marker = m[3] ? (parseInt(m[3], 10) + 1) + '.' : m[2];
    var next = '\n' + m[1] + marker + (m[4] ? ' [ ]' : '') + ' ';
    replaceRange(s.start, s.end, next, s.start + next.length, s.start + next.length);
  });

  var list = document.getElementById('image-list');
  if (list) {
    list.addEventListener('click', function (event) {
      var button = event.target.closest('.insert-image');
      if (!button) return;
      var item = button.closest('.image-item');
      insertAtCursor(item.dataset.markdown);
    });
  }

  var imageForm = document.getElementById('image-form');
  if (imageForm && window.fetch && window.FormData) {
    var status = document.getElementById('image-status');
    imageForm.addEventListener('submit', function (event) {
      event.preventDefault();
      var fileInput = document.getElementById('image-file');
      if (!fileInput.files.length) return;
      status.textContent = '正在上传…';
      fetch(imageForm.action, {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'X-CSRFToken': csrf, 'X-Requested-With': 'fetch', 'Accept': 'application/json' },
        body: new FormData(imageForm)
      }).then(function (response) {
        return response.json().then(function (data) { return { ok: response.ok, data: data }; });
      }).then(function (result) {
        if (!result.ok || !result.data.ok) {
          status.textContent = '上传失败：' + ((result.data && result.data.error) || '请重试');
          return;
        }
        status.textContent = '上传成功，已插入正文。别忘了保存。';
        insertAtCursor(result.data.markdown);
        var empty = document.getElementById('image-empty');
        if (empty) empty.remove();
        var li = document.createElement('li');
        li.className = 'image-item';
        li.dataset.markdown = result.data.markdown;
        var img = document.createElement('img');
        img.src = result.data.url; img.alt = ''; img.loading = 'lazy';
        var meta = document.createElement('div');
        meta.className = 'image-meta';
        var name = document.createElement('span');
        name.className = 'image-name'; name.textContent = result.data.name;
        var btn = document.createElement('button');
        btn.type = 'button'; btn.className = 'link-button insert-image'; btn.textContent = '插入正文';
        meta.appendChild(name); meta.appendChild(btn);
        li.appendChild(img); li.appendChild(meta);
        list.appendChild(li);
        fileInput.value = '';
      }).catch(function () {
        status.textContent = '上传失败：网络异常，请重试。';
      });
    });
  }
})();


// 标签输入框：点“已有标签”按钮把它加到输入框里（已存在则不重复），不用手敲
(function () {
  var input = document.getElementById('tags');
  if (!input) return;
  document.addEventListener('click', function (event) {
    var button = event.target.closest && event.target.closest('.tag-pick');
    if (!button) return;
    var name = button.getAttribute('data-tag');
    var parts = input.value.split(/[,，、;；]+/).map(function (t) { return t.trim(); }).filter(Boolean);
    if (!parts.some(function (t) { return t.toLowerCase() === name.toLowerCase(); })) parts.push(name);
    input.value = parts.join(', ');
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.focus();
  });
})();
