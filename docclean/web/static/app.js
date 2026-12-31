(function () {
  'use strict';

  var $ = function (id) { return document.getElementById(id); };
  var TAB_LIST = ['compare', 'meta', 'keywords', 'findings', 'artifacts'];
  var JOB_STATUS = {
    queued: '排队中', running: '运行中', completed: '已完成',
    canceled: '已取消', failed: '失败', interrupted: '已中断'
  };

  var state = {
    settings: null,
    jobs: [],
    draft: null,
    approved: new Set(),
    jobId: null,
    job: null,
    record: null,
    recordIdx: null,
    activeTab: 'compare',
    savedMarkdown: '',
    dirty: false,
    metaDirty: false,
    keywordDirty: false,
    previewSeq: 0,
    previewTimer: null,
    caretTimer: null,
    previewAnchors: [],
    pageCount: 0,
    rawLoadSeq: 0,
    scrollSyncBusy: false,
    scrollSyncTimer: null,
    recordLoadSeq: 0,
    uploadBusy: false,
    creating: false,
    actionBusy: false,
    settingsBusy: false,
    canceling: false,
    jobsBusy: false,
    pollBusy: false,
    toastTimer: null,
    view: 'upload',
    returnView: 'upload'
  };

  function esc(value) {
    var map = {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'};
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (ch) { return map[ch]; });
  }

  function fmtTime(value) {
    if (!value) return '—';
    var d = new Date(value);
    if (isNaN(d.getTime())) return String(value);
    return d.toLocaleString('zh-CN', {hour12: false});
  }

  function fmtBytes(n) {
    var value = Number(n) || 0;
    if (value < 1024) return value + ' B';
    if (value < 1024 * 1024) return (value / 1024).toFixed(1) + ' KB';
    if (value < 1024 * 1024 * 1024) return (value / 1024 / 1024).toFixed(1) + ' MB';
    return (value / 1024 / 1024 / 1024).toFixed(2) + ' GB';
  }

  function listText(value) {
    if (Array.isArray(value)) {
      return value.map(function (x) {
        if (typeof x === 'string') return x;
        if (x && (x.message || x.text)) return x.message || x.text;
        try { return JSON.stringify(x); } catch (e) { return String(x); }
      }).join('；');
    }
    if (value == null) return '';
    if (typeof value === 'string') return value;
    try { return JSON.stringify(value); } catch (e) { return String(value); }
  }

  function setAlert(message) {
    var box = $('globalAlert');
    if (!message) { box.hidden = true; box.textContent = ''; return; }
    box.hidden = false;
    box.textContent = message;
  }

  function showToast(message, isError) {
    var box = $('toast');
    box.textContent = message;
    box.className = isError ? 'toast error' : 'toast';
    box.hidden = false;
    window.clearTimeout(state.toastTimer);
    state.toastTimer = window.setTimeout(function () { box.hidden = true; }, isError ? 7000 : 3600);
  }

  function reportError(err) {
    var message = err && err.message ? err.message : String(err);
    setAlert(message);
    showToast(message, true);
  }

  function isTerminal(status) {
    return status === 'completed' || status === 'canceled' || status === 'failed' || status === 'interrupted';
  }

  function jobBadgeClass(status) {
    if (status === 'completed') return 'pass';
    if (status === 'failed' || status === 'interrupted') return 'fail';
    if (status === 'canceled') return 'review';
    if (status === 'queued' || status === 'running') return 'run';
    return 'muted';
  }

  function recordBadgeClass(status) {
    if (status === '通过' || status === '已完成') return 'pass';
    if (status === '需人工复核') return 'review';
    if (status === '未通过' || status === '失败') return 'fail';
    if (status === '处理中' || status === '排队中') return 'run';
    return 'muted';
  }

  function categoryName(key) {
    var cats = (state.settings && state.settings.categories) || [];
    for (var i = 0; i < cats.length; i++) {
      if (cats[i].key === key) return cats[i].name;
    }
    return key || '自动识别';
  }

  function securityLabel(value) {
    var labels = (state.settings && state.settings.security_labels) || {};
    return String(value == null ? '' : value) + ' ' + (labels[String(value)] || '');
  }

  async function api(url, options) {
    options = options || {};
    var init = {
      method: options.method || 'GET',
      headers: Object.assign({'Accept': 'application/json'}, options.headers || {}),
      credentials: 'same-origin'
    };
    if (options.body instanceof FormData) {
      init.body = options.body;
    } else if (options.body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(options.body);
    }
    var response;
    try {
      response = await fetch(url, init);
    } catch (err) {
      throw new Error('无法连接本机 Web 服务：' + (err && err.message ? err.message : err));
    }
    var text = await response.text();
    var data = null;
    if (text) {
      try { data = JSON.parse(text); } catch (err) { data = {detail: text.slice(0, 500)}; }
    }
    if (!response.ok) {
      var detail = data && data.detail;
      if (Array.isArray(detail)) {
        detail = detail.map(function (item) { return item.msg || JSON.stringify(item); }).join('；');
      } else if (detail && typeof detail === 'object') {
        detail = JSON.stringify(detail);
      }
      throw new Error(detail || ('请求失败（HTTP ' + response.status + '）'));
    }
    return data;
  }

  function hasDirty() {
    return Boolean(state.record && (state.dirty || state.metaDirty || state.keywordDirty));
  }

  function confirmDiscard() {
    if (!hasDirty()) return true;
    return window.confirm('当前记录有未保存的修改，继续会丢弃这些修改。确定继续吗？');
  }

  function blockIfOtherDirty(exempt) {
    if (!state.record) return false;
    var names = [];
    if (exempt !== 'md' && state.dirty) names.push('清洗后 Markdown');
    if (exempt !== 'meta' && state.metaDirty) names.push('元数据');
    if (exempt !== 'keywords' && state.keywordDirty) names.push('关键词');
    if (names.length) {
      showToast('请先保存或撤销“' + names.join('”“') + '”中的未保存修改。', true);
      return true;
    }
    return false;
  }

  function syncButtons() {
    var hasRecord = Boolean(state.record);
    var busy = state.actionBusy;
    $('saveMarkdownBtn').disabled = !hasRecord || !state.dirty || busy;
    $('revertMarkdownBtn').disabled = !hasRecord || !state.dirty || busy;
    $('saveMetaBtn').disabled = !hasRecord || !state.metaDirty || busy;
    $('saveKeywordsBtn').disabled = !hasRecord || !state.keywordDirty || busy;
    $('recheckBtn').disabled = !hasRecord || busy;
    $('downloadRecordBtn').disabled = !hasRecord || busy;
    var selected = false;
    var checks = document.querySelectorAll('#findingsBody .finding-check:not(:disabled)');
    for (var i = 0; i < checks.length; i++) { if (checks[i].checked) { selected = true; break; } }
    $('confirmFindingsBtn').disabled = !hasRecord || busy || !selected;
    $('createJobBtn').disabled = state.uploadBusy || state.creating || !state.draft;
    $('cancelJobBtn').disabled = state.canceling || busy || !state.job || !(state.job.status === 'queued' || state.job.status === 'running');
    $('saveSettingsBtn').disabled = state.settingsBusy;
    $('testLLMBtn').disabled = state.settingsBusy;
    $('refreshJobs').disabled = state.jobsBusy;
  }

  // ------------------------------------------------------------------ views
  function setView(name) {
    state.view = name;
    $('uploadView').hidden = name !== 'upload';
    $('jobView').hidden = name !== 'job';
    $('settingsView').hidden = name !== 'settings';
    window.scrollTo(0, 0);
  }

  function openSettingsView() {
    if (state.view !== 'settings') state.returnView = state.view;
    setView('settings');
    $('settingsStatus').textContent = '正在读取设置…';
    reloadSettings(true).then(function () {
      $('settingsStatus').textContent = '设置已载入。修改后请点“保存设置”。';
    }).catch(reportError);
  }

  function setActiveTab(tab) {
    if (TAB_LIST.indexOf(tab) < 0) tab = 'compare';
    state.activeTab = tab;
    var buttons = document.querySelectorAll('.tab-btn');
    for (var i = 0; i < buttons.length; i++) {
      var active = buttons[i].getAttribute('data-tab') === tab;
      buttons[i].classList.toggle('active', active);
      buttons[i].setAttribute('aria-selected', active ? 'true' : 'false');
    }
    for (var j = 0; j < TAB_LIST.length; j++) {
      $('tab-' + TAB_LIST[j]).hidden = TAB_LIST[j] !== tab;
    }
  }

  // --------------------------------------------------------------- settings
  function populateUploadChoices(preserve) {
    var s = state.settings || {};
    var cats = s.categories || [];
    var cs = $('categorySelect');
    var ss = $('securitySelect');
    var oldCat = cs.value;
    var oldSec = ss.value;
    var foundCat = false;
    var foundSec = false;
    var i;

    cs.textContent = '';
    var auto = document.createElement('option');
    auto.value = '';
    auto.textContent = '自动识别类别';
    cs.appendChild(auto);
    for (i = 0; i < cats.length; i++) {
      var opt = document.createElement('option');
      opt.value = cats[i].key;
      opt.textContent = cats[i].name + ' · ' + cats[i].code;
      if (preserve && cats[i].key === oldCat) foundCat = true;
      cs.appendChild(opt);
    }
    var defaultCat = s.defaults && s.defaults.category ? s.defaults.category : '';
    cs.value = preserve && foundCat ? oldCat : defaultCat;

    ss.textContent = '';
    var labels = s.security_labels || {};
    for (i = 1; i <= 4; i++) {
      var o = document.createElement('option');
      o.value = String(i);
      o.textContent = i + ' ' + (labels[String(i)] || '');
      ss.appendChild(o);
      if (preserve && String(i) === oldSec) foundSec = true;
    }
    ss.value = preserve && foundSec ? oldSec : String((s.defaults && s.defaults.security) || 1);
  }

  function fillSettingsForm(payload) {
    var llm = payload.llm || {};
    var mineru = payload.mineru || {};
    $('set_llm_provider').value = llm.provider || 'deepseek';
    $('set_llm_base_url').value = llm.base_url || '';
    $('set_llm_model').value = llm.model || '';
    $('set_security').value = String((payload.defaults && payload.defaults.security) || 1);
    var service = mineru.service || 'official';
    if (service === 'local') service = 'local_http';
    $('set_mineru_service').value = service;
    $('set_mineru_local_url').value = mineru.local_base_url || '';
    $('set_llm_status').textContent = (llm.name || '') + ' · ' + (llm.message || '');
    $('set_mineru_status').textContent = mineru.message || '';
    var app = payload.app || {};
    var upload = payload.upload || {};
    var privacy = payload.privacy || {};
    $('set_privacy').textContent = '本机数据目录：' + (app.data_root || '—') + '；上传总上限：' + (upload.max_mb || '—') + ' MB。' + (privacy.secret_by_env || '');
    syncProviderPlaceholder();
  }

  function syncProviderPlaceholder() {
    var provider = $('set_llm_provider').value;
    $('set_llm_base_url').placeholder = provider === 'local_qwen' ? 'http://127.0.0.1:18000/v1' : 'https://api.deepseek.com';
    $('set_llm_model').placeholder = provider === 'local_qwen' ? 'Qwen3.8-27B' : 'deepseek-flash';
  }

  function selectProviderProfile() {
    var provider = $('set_llm_provider').value;
    var profiles = (state.settings && state.settings.llm && state.settings.llm.profiles) || {};
    var profile = profiles[provider] || {};
    $('set_llm_base_url').value = profile.base_url || '';
    $('set_llm_model').value = profile.model || '';
    $('settingsStatus').textContent = '已切换提供方，尚未保存。';
    syncProviderPlaceholder();
  }

  function absorbSettings(payload, fillForm) {
    state.settings = payload;
    if (fillForm) fillSettingsForm(payload);
    populateUploadChoices(true);
    updateModeNotes();
    renderApprovalBox();
    syncButtons();
  }

  async function reloadSettings(fillForm) {
    var payload = await api('/api/settings');
    absorbSettings(payload, fillForm);
    return payload;
  }

  async function saveSettings(event) {
    if (event) event.preventDefault();
    if (state.settingsBusy) return;
    var form = $('settingsForm');
    if (form.reportValidity && !form.reportValidity()) return;
    state.settingsBusy = true;
    syncButtons();
    $('settingsStatus').className = 'status-line';
    $('settingsStatus').textContent = '正在保存设置…';
    var body = {
      llm_provider: $('set_llm_provider').value,
      llm_base_url: $('set_llm_base_url').value.trim(),
      llm_model: $('set_llm_model').value.trim(),
      security: Number($('set_security').value),
      mineru_service: $('set_mineru_service').value,
      mineru_local_base_url: $('set_mineru_local_url').value.trim()
    };
    try {
      var payload = await api('/api/settings', {method: 'PUT', body: body});
      state.settingsBusy = false;
      absorbSettings(payload, true);
      $('settingsStatus').className = 'status-line msg-ok';
      $('settingsStatus').textContent = '设置已保存。';
      showToast('设置已保存。');
    } catch (err) {
      $('settingsStatus').className = 'status-line msg-fail';
      $('settingsStatus').textContent = err.message;
      reportError(err);
    } finally {
      state.settingsBusy = false;
      syncButtons();
    }
  }

  async function testLLM() {
    if (state.settingsBusy) return;
    state.settingsBusy = true;
    syncButtons();
    $('settingsStatus').className = 'status-line';
    $('settingsStatus').textContent = '正在测试已保存的模型配置；若刚修改了表单，请先保存。';
    try {
      var answer = await api('/api/settings/test-llm', {method: 'POST'});
      var ok = Boolean(answer && answer.ok);
      $('settingsStatus').className = ok ? 'status-line msg-ok' : 'status-line msg-fail';
      $('settingsStatus').textContent = (ok ? '连接成功：' : '连接失败：') + ((answer && answer.message) || '');
      showToast(ok ? '模型连接测试成功。' : '模型连接测试失败，请查看状态说明。', !ok);
    } catch (err) {
      $('settingsStatus').className = 'status-line msg-fail';
      $('settingsStatus').textContent = err.message;
      showToast(err.message, true);
    } finally {
      state.settingsBusy = false;
      syncButtons();
    }
  }

  function updateModeNotes() {
    var offline = $('offlineCheck').checked;
    $('modelCheck').disabled = offline;
    $('mineruCheck').disabled = offline;
    var s = state.settings || {};
    var notes = [];
    if (offline) {
      notes.push('完全离线：本任务不调用任何远程辅助模型或 MinerU 服务。PDF 走本机 MinerU CLI（若未安装会报错）；Word/TXT 使用本地解析器，关键词由本地规则生成。');
    } else {
      notes.push('未完全离线：只有下方勾选的辅助模型 / MinerU 才会被调用；未勾选则对应环节使用本地规则或内置解析');
    }
    if (s.llm) notes.push('辅助模型：' + (s.llm.name || s.llm.provider || '') + '；' + (s.llm.message || ''));
    if (s.mineru) notes.push('MinerU：' + (s.mineru.service === 'local_http' ? '本地 / 内网 HTTP' : '官方 mineru.net') + '；' + (s.mineru.message || ''));
    notes.push('敏感性 guard 与密级是硬门禁：命中或非公开的文件不会自动发送。只在“逐文件远程批准”中勾选后，辅助模型才可接收该文件的截选片段；非公开文件仍不发送 MinerU 云端。');
    var box = $('modeNotes');
    box.textContent = '';
    notes.forEach(function (text) { var div = document.createElement('div'); div.textContent = text; box.appendChild(div); });
  }

  // ---------------------------------------------------------------- uploads
  function renderApprovalBox() {
    var box = $('approvalBox');
    var list = $('approvalList');
    list.textContent = '';
    if (!state.draft || !Array.isArray(state.draft.items)) { box.hidden = true; return; }
    var sec = Number($('securitySelect').value || 1);
    var needs = [];
    state.draft.items.forEach(function (item) {
      var hints = Array.isArray(item.sensitivity_hints) ? item.sensitivity_hints : [];
      if (sec > 1 || hints.length) needs.push(item);
    });
    var allowed = new Set(needs.map(function (it) { return it.original_name; }));
    Array.from(state.approved).forEach(function (name) { if (!allowed.has(name)) state.approved.delete(name); });
    if (!needs.length) { box.hidden = true; return; }
    box.hidden = false;
    needs.forEach(function (item) {
      var label = document.createElement('label');
      var cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.dataset.name = item.original_name;
      cb.checked = state.approved.has(item.original_name);
      cb.addEventListener('change', function () {
        if (cb.checked) state.approved.add(item.original_name); else state.approved.delete(item.original_name);
      });
      var span = document.createElement('span');
      var bits = [];
      if (sec > 1) bits.push('密级 ' + securityLabel(sec));
      var hints = Array.isArray(item.sensitivity_hints) ? item.sensitivity_hints : [];
      if (hints.length) bits.push('敏感性预检：' + hints.join('；'));
      span.textContent = item.original_name + ' — ' + bits.join('；');
      label.appendChild(cb);
      label.appendChild(span);
      list.appendChild(label);
    });
  }

  function renderDraft(draft) {
    if (!draft) { $('draftCard').hidden = true; return; }
    $('draftCard').hidden = false;
    var items = Array.isArray(draft.items) ? draft.items : [];
    var errors = Array.isArray(draft.errors) ? draft.errors : [];
    $('draftMeta').textContent = '共 ' + items.length + ' 项' + (errors.length ? ' · 预检错误 ' + errors.length + ' 项' : '');
    var errorBox = $('draftErrors');
    errorBox.hidden = !errors.length;
    errorBox.textContent = errors.length ? listText(errors) : '';
    var tbody = $('draftItems');
    tbody.textContent = '';
    if (!items.length) {
      var tr0 = document.createElement('tr');
      var td0 = document.createElement('td');
      td0.colSpan = 7;
      td0.className = 'error-text';
      td0.textContent = '没有可处理的文档，请查看预检错误。';
      tr0.appendChild(td0);
      tbody.appendChild(tr0);
    }
    items.forEach(function (item, index) {
      var tr = document.createElement('tr');
      function cell(text, cls) {
        var td = document.createElement('td');
        if (cls) td.className = cls;
        td.textContent = text == null ? '' : String(text);
        return td;
      }
      var hints = Array.isArray(item.sensitivity_hints) ? item.sensitivity_hints : [];
      var warnings = item.warnings || [];
      var warningText = listText(warnings);
      if (item.duplicate_of !== undefined && item.duplicate_of !== null && item.duplicate_of !== '') {
        warningText += (warningText ? '；' : '') + '疑似重复项：' + item.duplicate_of;
      }
      var progressBits = [];
      if (item.pages !== undefined && item.pages !== null && item.pages !== '') progressBits.push(item.pages + ' 页');
      if (item.paragraphs !== undefined && item.paragraphs !== null && item.paragraphs !== '') progressBits.push(item.paragraphs + ' 段');
      var progressText = progressBits.join(' / ') || '—';
      var typeText = String(item.suffix || '').replace(/^\./, '').toUpperCase() || '—';
      tr.appendChild(cell(index + 1));
      tr.appendChild(cell(item.original_name || '未命名'));
      tr.appendChild(cell(typeText));
      tr.appendChild(cell(fmtBytes(item.size)));
      tr.appendChild(cell(progressText));
      tr.appendChild(cell(warningText || '—', warningText ? 'msg-warn' : ''));
      tr.appendChild(cell(hints.length ? hints.join('；') : '未命中', hints.length ? 'msg-warn' : 'msg-ok'));
      tbody.appendChild(tr);
    });
    renderApprovalBox();
    updateModeNotes();
    syncButtons();
  }

  async function uploadFiles(files) {
    if (state.uploadBusy || !files || !files.length) return;
    state.uploadBusy = true;
    $('dropZone').classList.add('uploading');
    $('uploadStatus').textContent = '正在上传 ' + files.length + ' 个文件并预检，请稍候…';
    setAlert('');
    syncButtons();
    try {
      if (!state.settings) await reloadSettings(true);
      var form = new FormData();
      files.forEach(function (file) { form.append('files', file, file.name); });
      var draft = await api('/api/uploads', {method: 'POST', body: form});
      state.draft = draft;
      state.approved = new Set();
      $('uploadStatus').textContent = '上传并预检完成：' + ((draft.items || []).length) + ' 个可处理项。请选择参数后开始处理。';
      renderDraft(draft);
    } catch (err) {
      $('uploadStatus').textContent = '上传失败：' + err.message;
      setAlert('上传失败：' + err.message);
      showToast('上传失败：' + err.message, true);
    } finally {
      state.uploadBusy = false;
      $('dropZone').classList.remove('uploading');
      $('dropZone').classList.remove('drag');
      syncButtons();
    }
  }

  function clearDraft(resetOptions) {
    state.draft = null;
    state.approved = new Set();
    $('draftCard').hidden = true;
    $('uploadStatus').textContent = '';
    if (resetOptions) {
      $('domainInput').value = '';
      $('offlineCheck').checked = true;
      $('modelCheck').checked = false;
      $('mineruCheck').checked = false;
      $('kbTreeCheck').checked = false;
      populateUploadChoices(false);
      updateModeNotes();
    }
    renderApprovalBox();
    syncButtons();
  }

  async function createJob() {
    if (state.creating || state.uploadBusy || !state.draft) return;
    state.creating = true;
    syncButtons();
    $('uploadStatus').textContent = '正在创建任务…';
    setAlert('');
    var offline = $('offlineCheck').checked;
    var sec = Number($('securitySelect').value || 1);
    var approved = [];
    state.approved.forEach(function (name) { approved.push(name); });
    var body = {
      draft_id: state.draft.id,
      category: $('categorySelect').value || '',
      security: sec,
      offline: offline,
      model_enabled: !offline && $('modelCheck').checked,
      mineru_enabled: !offline && $('mineruCheck').checked,
      remote_sensitive_approved: approved,
      kb_tree: $('kbTreeCheck').checked,
      domain: $('domainInput').value.trim()
    };
    try {
      var job = await api('/api/jobs', {method: 'POST', body: body});
      state.creating = false;
      clearDraft(true);
      state.jobId = job.id;
      state.job = null;
      resetRecordState();
      resetJobView(job.id);
      setView('job');
      await loadJobs(false);
      await pullJob(true);
      showToast('任务已创建，正在处理…');
    } catch (err) {
      $('uploadStatus').textContent = '创建任务失败：' + err.message;
      reportError(err);
    } finally {
      state.creating = false;
      syncButtons();
    }
  }

  // --------------------------------------------------------------- job list
  function renderJobsList() {
    var ul = $('jobsList');
    ul.textContent = '';
    $('jobsEmpty').hidden = state.jobs.length > 0;
    state.jobs.forEach(function (job) {
      var li = document.createElement('li');
      var button = document.createElement('button');
      button.type = 'button';
      button.className = 'job-card' + (state.jobId === job.id ? ' active' : '');
      button.title = job.id;
      var top = document.createElement('div');
      top.className = 'job-card-top';
      var stage = document.createElement('span');
      stage.className = 'job-stage';
      stage.textContent = job.stage || JOB_STATUS[job.status] || job.status || '任务';
      var badge = document.createElement('span');
      badge.className = 'badge ' + jobBadgeClass(job.status);
      badge.textContent = JOB_STATUS[job.status] || job.status || '';
      top.appendChild(stage);
      top.appendChild(badge);
      var small = document.createElement('small');
      small.textContent = fmtTime(job.created_at) + ' · ' + (job.total || 0) + ' 个文件';
      button.appendChild(top);
      button.appendChild(small);
      button.addEventListener('click', function () { openJob(job.id); });
      li.appendChild(button);
      ul.appendChild(li);
    });
  }

  async function loadJobs(manual) {
    if (state.jobsBusy) return;
    state.jobsBusy = true;
    syncButtons();
    try {
      var data = await api('/api/jobs');
      state.jobs = Array.isArray(data && data.jobs) ? data.jobs : [];
      renderJobsList();
      if (manual) showToast('任务列表已刷新。');
    } catch (err) {
      if (manual) reportError(err);
    } finally {
      state.jobsBusy = false;
      syncButtons();
    }
  }

  function updateLocalJob(job) {
    var found = false;
    state.jobs = state.jobs.map(function (old) {
      if (old.id === job.id) { found = true; return job; }
      return old;
    });
    if (!found) state.jobs.unshift(job);
    renderJobsList();
  }

  function resetRecordState() {
    state.record = null;
    state.recordIdx = null;
    state.activeTab = 'compare';
    state.dirty = false;
    state.metaDirty = false;
    state.keywordDirty = false;
    state.savedMarkdown = '';
    state.previewAnchors = [];
    window.clearTimeout(state.previewTimer);
    state.previewSeq += 1;
    $('recordArea').hidden = true;
    $('previewPane').textContent = '';
    $('editorGutter').textContent = '';
    $('markdownEditor').value = '';
    $('dirtyBadge').hidden = true;
    $('metaTableBody').textContent = '';
    $('keywordTable').textContent = '';
    $('findingsBody').textContent = '';
    $('findingSummary').textContent = '';
    $('artifactLinks').textContent = '';
    $('imageGallery').textContent = '';
  }

  function resetJobView(id) {
    $('jobTitle').textContent = '任务 ' + id;
    $('jobMeta').textContent = '';
    $('jobStatusBadge').className = 'badge muted';
    $('jobStatusBadge').textContent = '加载中…';
    $('jobStage').textContent = '正在加载任务…';
    $('jobError').hidden = true;
    $('jobError').textContent = '';
    $('progressBar').style.width = '0%';
    $('progressText').textContent = '0%';
    $('jobCounts').textContent = '';
    $('jobLogs').textContent = '';
    $('jobLogCount').textContent = '';
    $('recordsList').textContent = '加载中…';
    $('jobDownloadLink').hidden = true;
    $('cancelJobBtn').hidden = true;
  }

  async function openJob(id) {
    if (state.jobId === id && state.job) {
      if (state.view !== 'job') setView('job');
      return;
    }
    if (!confirmDiscard()) return;
    state.jobId = id;
    state.job = null;
    resetRecordState();
    resetJobView(id);
    setView('job');
    try {
      await pullJob(true);
    } catch (err) {
      reportError(err);
    }
  }

  async function pullJob(autoSelect) {
    var id = state.jobId;
    if (!id) return null;
    var job = await api('/api/jobs/' + encodeURIComponent(id));
    if (state.jobId !== id) return null;
    var previous = state.job;
    state.job = job;
    updateLocalJob(job);
    renderJob();
    if (autoSelect && isTerminal(job.status) && job.records && job.records.length) {
      var wasTerminal = previous && isTerminal(previous.status);
      if (wasTerminal) return job;
      if (state.recordIdx === null) {
        await loadRecord(0);
      } else if (state.record && !hasDirty() && previous && previous.status !== job.status) {
        await loadRecord(state.recordIdx, {reload: true, quiet: true});
      }
    }
    return job;
  }

  function renderJob() {
    var job = state.job;
    if (!job) return;
    $('jobTitle').textContent = '任务 ' + job.id;
    var o = job.options || {};
    var bits = ['创建 ' + fmtTime(job.created_at)];
    bits.push((job.total || 0) + ' 个文件');
    if (o.offline) bits.push('完全离线');
    bits.push('默认密级 ' + securityLabel(job.security || o.security || 1));
    if (o.domain) bits.push('领域：' + o.domain);
    if (o.provider) bits.push('辅助模型：' + (o.provider === 'local_qwen' ? '本地 / 内网千问' : 'DeepSeek'));
    $('jobMeta').textContent = bits.join(' · ');

    var status = job.status || '';
    $('jobStatusBadge').className = 'badge ' + jobBadgeClass(status);
    $('jobStatusBadge').textContent = JOB_STATUS[status] || status || '未知';
    var p = Number(job.progress) || 0;
    p = Math.max(0, Math.min(100, Math.round(p)));
    $('progressBar').style.width = p + '%';
    $('progressText').textContent = p + '%';
    var progressBox = $('progressBar').parentElement;
    if (progressBox) progressBox.setAttribute('aria-valuenow', String(p));
    var stage = job.stage || '';
    if (job.message && job.message !== stage) stage = stage ? (stage + ' · ' + job.message) : job.message;
    $('jobStage').textContent = stage || JOB_STATUS[status] || '';
    $('jobError').hidden = !job.error;
    $('jobError').textContent = job.error || '';
    $('cancelJobBtn').hidden = !(status === 'queued' || status === 'running');

    var c = job.counts || {};
    var cards = [
      ['文件总数', Number(c.total != null ? c.total : (job.total || 0)), ''],
      ['通过', Number(c['通过'] || 0), 'ok'],
      ['需人工复核', Number(c['需人工复核'] || 0), 'review'],
      ['未通过', Number(c['未通过'] || 0), 'fail'],
      ['处理失败', Number(c['failed'] || 0), 'fail']
    ];
    $('jobCounts').innerHTML = cards.map(function (card) {
      return '<div class="count-card ' + card[2] + '"><div class="num">' + esc(card[1]) + '</div><div class="lab">' + esc(card[0]) + '</div></div>';
    }).join('');

    var logs = Array.isArray(job.logs) ? job.logs : [];
    var pre = $('jobLogs');
    var nearBottom = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 36;
    pre.textContent = logs.length ? logs.map(function (log) {
      var at = String(log.at || '').replace('T', ' ').slice(0, 19);
      return '[' + at + '] ' + (log.text || '');
    }).join('\n') : '暂无日志';
    $('jobLogCount').textContent = '（' + logs.length + ' 条）';
    if (nearBottom) pre.scrollTop = pre.scrollHeight;

    var canDownload = status === 'completed';
    if (!canDownload && isTerminal(status)) {
      canDownload = Boolean(c['通过'] || c['需人工复核'] || c['未通过']);
    }
    $('jobDownloadLink').hidden = !canDownload;
    if (canDownload) $('jobDownloadLink').href = '/api/jobs/' + encodeURIComponent(job.id) + '/download';

    renderRecordsList();
    syncButtons();
  }

  function renderRecordsList() {
    var box = $('recordsList');
    box.textContent = '';
    var records = (state.job && Array.isArray(state.job.records)) ? state.job.records : [];
    if (!records.length) {
      var p = document.createElement('p');
      p.className = 'empty';
      p.textContent = state.job && (state.job.status === 'queued' || state.job.status === 'running') ? '等待任务开始…' : '没有可显示的文档记录。';
      box.appendChild(p);
      return;
    }
    records.forEach(function (rec, index) {
      var button = document.createElement('button');
      button.type = 'button';
      button.className = 'record-chip' + (state.recordIdx === index ? ' active' : '');
      button.dataset.index = String(index);
      var name = document.createElement('span');
      name.className = 'rc-name';
      name.textContent = (index + 1) + '. ' + (rec.original_name || rec.title || '记录 ' + (index + 1));
      var meta = document.createElement('span');
      meta.className = 'rc-meta';
      var statusText = rec.summary_status || rec.status || '处理中';
      var badge = document.createElement('span');
      badge.className = 'badge ' + recordBadgeClass(statusText);
      badge.textContent = statusText;
      meta.appendChild(badge);
      if (rec.category) {
        var cat = document.createElement('span');
        cat.textContent = categoryName(rec.category);
        meta.appendChild(cat);
      }
      var counts = rec.counts || {};
      var msgs = [];
      if (counts['未通过']) msgs.push('未通过 ' + counts['未通过']);
      if (counts['需人工复核']) msgs.push('复核 ' + counts['需人工复核']);
      if (msgs.length) {
        var countSpan = document.createElement('span');
        countSpan.textContent = msgs.join(' / ');
        meta.appendChild(countSpan);
      }
      if (rec.message) {
        var msg = document.createElement('span');
        msg.className = 'msg-warn';
        msg.textContent = rec.message;
        meta.appendChild(msg);
      }
      button.appendChild(name);
      button.appendChild(meta);
      box.appendChild(button);
    });
  }

  async function selectRecord(index) {
    if (state.recordIdx === index) return;
    if (!confirmDiscard()) return;
    await loadRecord(index);
  }

  function tick() {
    if (document.hidden || state.pollBusy) return;
    if (!state.jobId || !state.job) return;
    if (!(state.job.status === 'queued' || state.job.status === 'running')) return;
    state.pollBusy = true;
    pullJob(true).catch(function () {}).finally(function () { state.pollBusy = false; });
  }

  async function cancelCurrentJob() {
    if (!state.jobId || state.canceling) return;
    if (!window.confirm('确认取消当前任务？已完成的记录与成果会保留。')) return;
    state.canceling = true;
    syncButtons();
    try {
      await api('/api/jobs/' + encodeURIComponent(state.jobId) + '/cancel', {method: 'POST'});
      showToast('已提交取消；当前步骤结束后停止。');
      await pullJob(true);
    } catch (err) {
      reportError(err);
    } finally {
      state.canceling = false;
      syncButtons();
    }
  }

  // ---------------------------------------------------------------- records
  async function loadRecord(index, options) {
    options = options || {};
    if (!options.reload && state.recordIdx === index && state.record) return;
    var id = state.jobId;
    if (!id) return;
    var seq = ++state.recordLoadSeq;
    try {
      var rec = await api('/api/jobs/' + encodeURIComponent(id) + '/records/' + index);
      if (seq !== state.recordLoadSeq || state.jobId !== id) return;
      if (state.recordIdx !== index) state.activeTab = 'compare';
      state.record = rec;
      state.recordIdx = index;
      state.savedMarkdown = rec.cleaned_markdown || '';
      state.dirty = false;
      state.metaDirty = false;
      state.keywordDirty = false;
      $('recordArea').hidden = false;
      renderRecord();
      if (!options.quiet) $('recordArea').scrollIntoView({behavior: 'smooth', block: 'start'});
      renderRecordsList();
    } catch (err) {
      if (!options.quiet) reportError(err);
    }
  }

  function textWithLineNumbers(text) {
    var lines = String(text == null ? '' : text).replace(/\r\n/g, '\n').split('\n');
    return lines.map(function (line, i) {
      return '<span class="lineno">' + (i + 1) + '</span>' + esc(line);
    }).join('\n');
  }

  function updateGutter() {
    var value = $('markdownEditor').value;
    var n = value.split('\n').length;
    var parts = [];
    for (var i = 1; i <= n; i++) parts.push('<div>' + i + '</div>');
    $('editorGutter').innerHTML = parts.join('');
    $('editorGutter').scrollTop = $('markdownEditor').scrollTop;
  }

  function markEditorDirty() {
    state.dirty = $('markdownEditor').value !== state.savedMarkdown;
    $('dirtyBadge').hidden = !state.dirty;
    syncButtons();
  }

  function renderMetadata(rec) {
    var body = $('metaTableBody');
    body.textContent = '';
    var fields = (rec.metadata && Array.isArray(rec.metadata.fields)) ? rec.metadata.fields : [];
    if (!fields.length) {
      var tr = document.createElement('tr');
      var td = document.createElement('td');
      td.colSpan = 5;
      td.className = 'empty';
      td.textContent = '该记录没有可编辑的元数据块。';
      tr.appendChild(td);
      body.appendChild(tr);
      return;
    }
    fields.forEach(function (field) {
      var row = document.createElement('tr');
      var nameTd = document.createElement('td');
      nameTd.textContent = field.name || '';
      var valueTd = document.createElement('td');
      var input = document.createElement('input');
      input.type = 'text';
      input.value = field.value == null ? '' : field.value;
      input.maxLength = 500;
      input.dataset.field = field.name || '';
      input.setAttribute('aria-label', '元数据 ' + (field.name || ''));
      input.addEventListener('input', function () { state.metaDirty = true; syncButtons(); });
      valueTd.appendChild(input);
      var evidenceTd = document.createElement('td');
      evidenceTd.textContent = field.evidence || '—';
      if (field.evidence) evidenceTd.title = field.evidence;
      else evidenceTd.className = 'empty';
      var confTd = document.createElement('td');
      var conf = Number(field.confidence);
      confTd.textContent = isFinite(conf) ? conf.toFixed(2) : '—';
      var sourceTd = document.createElement('td');
      var source = field.source ? String(field.source) : '—';
      var marks = [];
      if (field.machine_translated) marks.push('机器翻译候选');
      if (field.needs_review) marks.push('待复核');
      if (marks.length) source += ' · ' + marks.join(' · ');
      sourceTd.textContent = source;
      if (field.needs_review) sourceTd.className = 'msg-warn';
      if (field.machine_translated) sourceTd.title = '机器翻译得到的候选值，需要人工审核；原文没有作为证据。';
      row.appendChild(nameTd);
      row.appendChild(valueTd);
      row.appendChild(evidenceTd);
      row.appendChild(confTd);
      row.appendChild(sourceTd);
      body.appendChild(row);
    });
  }

  function renderKeywords(rec) {
    var box = $('keywordTable');
    box.textContent = '';
    var keys = Array.isArray(rec.keyword_lines) ? rec.keyword_lines : [];
    if (!keys.length) {
      var p = document.createElement('p');
      p.className = 'empty';
      p.textContent = '当前清洗稿没有关键词行（**关键词**）。';
      box.appendChild(p);
      return;
    }
    keys.forEach(function (value, i) {
      var row = document.createElement('div');
      row.className = 'keyword-row';
      var num = document.createElement('span');
      num.className = 'kw-num';
      num.textContent = String(i + 1);
      var input = document.createElement('input');
      input.type = 'text';
      input.value = value || '';
      input.maxLength = 120;
      input.dataset.kwIndex = String(i);
      input.setAttribute('aria-label', '第 ' + (i + 1) + ' 个关键词');
      input.addEventListener('input', function () { state.keywordDirty = true; syncButtons(); });
      row.appendChild(num);
      row.appendChild(input);
      box.appendChild(row);
    });
  }

  function renderFindings(rec) {
    var body = $('findingsBody');
    body.textContent = '';
    var findings = Array.isArray(rec.findings) ? rec.findings : [];
    $('findingsEmpty').hidden = findings.length > 0;
    var summary = rec.summary || {};
    var counts = summary.counts || {};
    var parts = [];
    Object.keys(counts).forEach(function (key) { if (counts[key]) parts.push(key + ' ' + counts[key]); });
    $('findingSummary').textContent = '结论：' + (summary.status || '—') + (parts.length ? ' · ' + parts.join(' · ') : '') + ' · 共 ' + findings.length + ' 项发现';

    findings.forEach(function (f) {
      var tr = document.createElement('tr');
      var checkTd = document.createElement('td');
      if (f.manually_confirmed) {
        var mark = document.createElement('span');
        mark.className = 'confirmed-mark';
        mark.textContent = '✓ 已确认';
        mark.title = '已人工确认';
        checkTd.appendChild(mark);
      } else {
        var cb = document.createElement('input');
        cb.type = 'checkbox';
        cb.className = 'finding-check';
        cb.dataset.id = f.finding_id || '';
        cb.setAttribute('aria-label', '确认发现：' + (f.title || f.check_id || ''));
        cb.disabled = !f.finding_id;
        cb.addEventListener('change', syncButtons);
        checkTd.appendChild(cb);
      }
      tr.appendChild(checkTd);

      var levelTd = document.createElement('td');
      var badge = document.createElement('span');
      badge.className = 'badge ' + recordBadgeClass(f.level);
      badge.textContent = f.level || '';
      levelTd.appendChild(badge);
      tr.appendChild(levelTd);

      var locTd = document.createElement('td');
      var line = Number(f.line);
      if (isFinite(line) && line > 0) {
        var go = document.createElement('button');
        go.type = 'button';
        go.className = 'goto-line';
        go.dataset.line = String(line);
        go.textContent = '第 ' + line + ' 行';
        go.title = (f.file ? f.file + ' ' : '') + '· 点击定位到清洗后 Markdown';
        locTd.appendChild(go);
      } else locTd.textContent = '—';
      tr.appendChild(locTd);

      var itemTd = document.createElement('td');
      itemTd.textContent = f.title || f.check_id || '';
      if (f.check_id) itemTd.title = f.check_id;
      tr.appendChild(itemTd);

      var msgTd = document.createElement('td');
      msgTd.textContent = f.message || '';
      if (f.snippet) msgTd.title = '片段：' + f.snippet;
      tr.appendChild(msgTd);

      var adviceTd = document.createElement('td');
      adviceTd.textContent = f.advice || '—';
      tr.appendChild(adviceTd);

      body.appendChild(tr);
    });
    syncButtons();
  }

  function renderArtifacts(rec) {
    var links = $('artifactLinks');
    links.textContent = '';
    var artifacts = Array.isArray(rec.artifacts) ? rec.artifacts : [];
    var base = '/api/jobs/' + encodeURIComponent(state.jobId) + '/records/' + state.recordIdx;
    if (!artifacts.length) {
      var empty = document.createElement('span');
      empty.className = 'empty';
      empty.textContent = '没有过程资料。';
      links.appendChild(empty);
    }
    artifacts.forEach(function (item) {
      var a = document.createElement('a');
      a.className = 'artifact-link';
      a.href = base + '/artifacts/' + encodeURIComponent(item.name);
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      a.textContent = item.name + ' (' + fmtBytes(item.size) + ')';
      a.title = '打开过程资料（不会进入成果包）';
      links.appendChild(a);
    });
    var gallery = $('imageGallery');
    gallery.textContent = '';
    var images = Array.isArray(rec.images) ? rec.images : [];
    if (!images.length) {
      var p = document.createElement('p');
      p.className = 'empty';
      p.textContent = '该文档没有图片；成果文件夹仍保留空 images 目录。';
      gallery.appendChild(p);
      return;
    }
    images.forEach(function (im) {
      var rel = String(im.relative || '').replace(/\\/g, '/');
      var name = rel.split('/').pop() || '';
      var src = base + '/images/' + encodeURIComponent(name);
      var card = document.createElement('div');
      card.className = 'image-card';
      var a = document.createElement('a');
      a.href = src;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      a.title = '打开原图';
      var image = document.createElement('img');
      image.src = src;
      image.alt = im.caption || name || '图片';
      image.loading = 'lazy';
      a.appendChild(image);
      card.appendChild(a);
      var file = document.createElement('div');
      file.className = 'mono';
      file.textContent = name || '未命名图片';
      card.appendChild(file);
      if (im.caption) {
        var cap = document.createElement('div');
        cap.textContent = im.caption;
        card.appendChild(cap);
      }
      if (im.note) {
        var note = document.createElement('div');
        note.className = 'hint msg-warn';
        note.textContent = im.note;
        card.appendChild(note);
      }
      gallery.appendChild(card);
    });
  }

  function syncScroller(source, target) {
    var toggle = $('syncScroll');
    if (!toggle || !toggle.checked || !source || !target) return;
    if (state.scrollSyncBusy) return;
    var sourceMax = source.scrollHeight - source.clientHeight;
    var targetMax = target.scrollHeight - target.clientHeight;
    if (sourceMax <= 0 || targetMax <= 0) return;
    state.scrollSyncBusy = true;
    var ratio = Math.max(0, Math.min(1, source.scrollTop / sourceMax));
    target.scrollTop = ratio * targetMax;
    window.clearTimeout(state.scrollSyncTimer);
    state.scrollSyncTimer = window.setTimeout(function () {
      state.scrollSyncBusy = false;
    }, 110);
  }

  function updatePdfPageLabel() {
    var box = $('rawPdf');
    if (box.hidden || !state.pageCount) return;
    var max = box.scrollHeight - box.clientHeight;
    var current = 1;
    if (max > 0) {
      current = Math.round((box.scrollTop / max) * (state.pageCount - 1)) + 1;
      current = Math.max(1, Math.min(state.pageCount, current));
    }
    $('rawHeading').textContent = '原始 PDF（第 ' + current + ' / ' + state.pageCount + ' 页；与右侧预览大致联动）';
  }

  async function loadRawPdfPages(pdfBase, seq) {
    var box = $('rawPdf');
    box.innerHTML = '';
    var wait = document.createElement('div');
    wait.className = 'pdf-pages-empty';
    wait.textContent = '正在加载原始 PDF 页…';
    box.appendChild(wait);
    try {
      var meta = await api(pdfBase + '/pdf');
      if (seq !== state.rawLoadSeq) return;
      var count = Number(meta && meta.pages) || 0;
      if (count < 1) throw new Error('PDF 没有可显示的页面');
      var sizes = Array.isArray(meta && meta.sizes) ? meta.sizes : [];
      state.pageCount = count;
      var parts = [];
      for (var n = 1; n <= count; n++) {
        var size = sizes[n - 1];
        var ratio = (Array.isArray(size) && size.length === 2 && Number(size[0]) > 0 && Number(size[1]) > 0)
          ? ' style="aspect-ratio:' + Number(size[0]) + ' / ' + Number(size[1]) + '"' : '';
        parts.push(
          '<div class="pdf-page" data-page="' + n + '"' + ratio + '>' +
          '<img src="' + pdfBase + '/pages/' + n + '?width=1100" loading="lazy" decoding="async" ' +
          'alt="原始 PDF 第 ' + n + ' 页">' +
          '<span class="pdf-page-no">第 ' + n + ' 页</span></div>'
        );
      }
      box.innerHTML = parts.join('');
      box.scrollTop = 0;
      $('rawHeading').textContent = '原始 PDF（共 ' + count + ' 页；与右侧预览大致联动）';
      var images = box.querySelectorAll('img');
      for (var k = 0; k < images.length; k++) {
        images[k].addEventListener('error', function () {
          var page = this.closest ? this.closest('.pdf-page') : null;
          if (!page) return;
          page.innerHTML = '<div class="pdf-pages-empty">该页渲染失败，请使用上方“新窗口打开 PDF”。</div>';
        });
      }
    } catch (err) {
      if (seq !== state.rawLoadSeq) return;
      state.pageCount = 0;
      box.innerHTML = '';
      var failed = document.createElement('div');
      failed.className = 'pdf-pages-empty';
      failed.textContent = '原始 PDF 页图暂不可用：' + (err && err.message ? err.message : err) +
        '。请使用上方“新窗口打开 PDF”。';
      box.appendChild(failed);
      $('rawHeading').textContent = '原始 PDF（页图预览不可用）';
    }
  }

  function renderRecord() {
    var rec = state.record;
    if (!rec) { $('recordArea').hidden = true; return; }
    $('recordArea').hidden = false;
    var title = rec.title || rec.original_name || ('记录 ' + ((rec.index != null ? rec.index : state.recordIdx) + 1));
    $('recordTitle').textContent = title;
    var metaBits = [];
    if (rec.original_name) metaBits.push(rec.original_name);
    if (rec.category) metaBits.push('类别：' + categoryName(rec.category));
    metaBits.push('密级：' + securityLabel(rec.security || 1));
    if (rec.base_name) metaBits.push('成果名：' + rec.base_name);
    $('recordMeta').textContent = metaBits.join(' · ');
    var statusText = (rec.summary && rec.summary.status) || rec.status || '未质检';
    $('recordStatusBadge').className = 'badge ' + recordBadgeClass(statusText);
    $('recordStatusBadge').textContent = statusText;

    window.clearTimeout(state.previewTimer);
    var md = typeof rec.cleaned_markdown === 'string' ? rec.cleaned_markdown : '';
    state.savedMarkdown = md;
    state.dirty = false;
    state.metaDirty = false;
    state.keywordDirty = false;
    $('dirtyBadge').hidden = true;
    var editor = $('markdownEditor');
    editor.value = md;
    editor.scrollTop = 0;
    editor.setSelectionRange(0, 0);
    $('previewPane').scrollTop = 0;
    updateGutter();
    // 原始 PDF 由服务端按页渲染为图片：浏览器内置插件无法可靠地报告
    // 滚动位置，而页图容器可以和右侧预览做真实的两向滚动联动。
    var rawUrl = '/api/jobs/' + encodeURIComponent(state.jobId) + '/records/' + state.recordIdx + '/original';
    var rawPdf = $('rawPdf');
    var rawText = $('rawText');
    var isPdf = rec.suffix === '.pdf' || /\.pdf$/i.test(rec.original_name || '');
    state.rawLoadSeq += 1;
    var rawSeq = state.rawLoadSeq;
    state.pageCount = 0;
    rawPdf.innerHTML = '';
    rawPdf.scrollTop = 0;
    if (isPdf) {
      var pdfUrl = rawUrl + '?inline=1';
      rawText.hidden = true;
      rawPdf.hidden = false;
      $('rawHeading').textContent = '正在加载原始 PDF 页…';
      $('rawPdfLink').href = pdfUrl;
      $('rawPdfLink').hidden = false;
      loadRawPdfPages(rawUrl, rawSeq);
    } else {
      rawPdf.hidden = true;
      rawText.hidden = false;
      $('rawText').innerHTML = textWithLineNumbers(rec.raw_markdown || '');
      $('rawHeading').textContent = '原始解析文本（未清洗，只读）';
      $('rawPdfLink').hidden = true;
      $('rawPdfLink').removeAttribute('href');
    }

    renderMetadata(rec);
    renderKeywords(rec);
    renderFindings(rec);
    renderArtifacts(rec);
    setActiveTab(state.activeTab);
    syncButtons();
    refreshPreview();
  }

  // ------------------------------------------------------------- preview/edit
  function collectPreviewAnchors() {
    var pane = $('previewPane');
    var els = pane.querySelectorAll('a[name^="mdline-"]');
    if (!els.length) els = pane.querySelectorAll('[id^="mdline-"]');
    var items = [];
    for (var i = 0; i < els.length; i++) {
      var name = els[i].getAttribute('name') || els[i].id || '';
      var match = /^mdline-(\d+)$/.exec(name);
      if (match) items.push({line: Number(match[1]), el: els[i]});
    }
    items.sort(function (a, b) { return a.line - b.line; });
    state.previewAnchors = items;
  }

  function scrollPreviewToLine(line) {
    var arr = state.previewAnchors || [];
    var found = null;
    for (var i = 0; i < arr.length; i++) {
      if (arr[i].line <= line) found = arr[i]; else break;
    }
    if (!found) return;
    var pane = $('previewPane');
    var paneRect = pane.getBoundingClientRect();
    var anchorRect = found.el.getBoundingClientRect();
    var target = pane.scrollTop + (anchorRect.top - paneRect.top) - 16;
    pane.scrollTo({top: Math.max(0, target), behavior: 'smooth'});
  }

  function syncPreviewToCursor() {
    var editor = $('markdownEditor');
    if (!editor.value) return;
    var line = editor.value.slice(0, editor.selectionStart).split('\n').length;
    scrollPreviewToLine(line);
  }

  function schedulePreviewSync() {
    window.clearTimeout(state.caretTimer);
    state.caretTimer = window.setTimeout(syncPreviewToCursor, 70);
  }

  async function refreshPreview() {
    if (!state.record || state.recordIdx === null || !state.jobId) return;
    var seq = ++state.previewSeq;
    var text = $('markdownEditor').value;
    var jobId = state.jobId;
    var idx = state.recordIdx;
    try {
      var answer = await api('/api/jobs/' + encodeURIComponent(jobId) + '/records/' + idx + '/preview', {method: 'POST', body: {markdown: text}});
      if (seq !== state.previewSeq || jobId !== state.jobId || idx !== state.recordIdx) return;
      $('previewPane').innerHTML = (answer && answer.html) || '';
      collectPreviewAnchors();
      syncPreviewToCursor();
    } catch (err) {
      if (seq !== state.previewSeq) return;
      var pane = $('previewPane');
      pane.textContent = '';
      var p = document.createElement('p');
      p.className = 'error-text';
      p.textContent = '预览失败：' + err.message;
      pane.appendChild(p);
      state.previewAnchors = [];
    }
  }

  function schedulePreviewRefresh() {
    window.clearTimeout(state.previewTimer);
    state.previewTimer = window.setTimeout(function () { refreshPreview(); }, 350);
  }

  function gotoMarkdownLine(line) {
    if (!state.record) return;
    line = Number(line);
    if (!isFinite(line) || line < 1) return;
    setActiveTab('compare');
    var editor = $('markdownEditor');
    var lines = editor.value.split('\n');
    if (line > lines.length) line = lines.length;
    var start = 0;
    for (var i = 0; i < line - 1; i++) start += lines[i].length + 1;
    var end = start + lines[line - 1].length;
    editor.focus();
    editor.setSelectionRange(start, end);
    var lh = parseFloat(window.getComputedStyle(editor).lineHeight) || 21;
    editor.scrollTop = Math.max(0, (line - 1) * lh - 70);
    state.caretTimer = window.setTimeout(function () {
      $('editorGutter').scrollTop = editor.scrollTop;
      scrollPreviewToLine(line);
    }, 30);
  }

  async function applyRecordUpdate(rec, message) {
    state.record = rec;
    state.savedMarkdown = rec.cleaned_markdown || '';
    $('recordArea').hidden = false;
    renderRecord();
    await pullJob(false);
    showToast(message);
    setAlert('');
  }

  function withRecordAction(task) {
    return async function () {
      if (state.actionBusy || !state.record) return;
      state.actionBusy = true;
      syncButtons();
      try { await task(); }
      catch (err) { reportError(err); }
      finally { state.actionBusy = false; syncButtons(); }
    };
  }

  var saveMarkdown = withRecordAction(async function () {
    if (blockIfOtherDirty('md')) return;
    if (!state.dirty) { showToast('没有未保存的 Markdown 修改。'); return; }
    var editor = $('markdownEditor');
    var scrollTop = editor.scrollTop;
    var selection = editor.selectionStart;
    var rec = await api('/api/jobs/' + encodeURIComponent(state.jobId) + '/records/' + state.recordIdx + '/markdown', {
      method: 'PUT', body: {markdown: editor.value}
    });
    await applyRecordUpdate(rec, 'Markdown 已保存并重新质检。');
    $('markdownEditor').scrollTop = scrollTop;
    $('editorGutter').scrollTop = scrollTop;
    $('markdownEditor').setSelectionRange(selection, selection);
  });

  function revertMarkdown() {
    if (!state.record || !state.dirty || state.actionBusy) return;
    $('markdownEditor').value = state.savedMarkdown;
    updateGutter();
    $('markdownEditor').scrollTop = 0;
    markEditorDirty();
    window.clearTimeout(state.previewTimer);
    refreshPreview();
    showToast('已撤销尚未保存的 Markdown 修改。');
  }

  var saveMetadata = withRecordAction(async function () {
    if (blockIfOtherDirty('meta')) return;
    var values = {};
    var inputs = document.querySelectorAll('#metaTableBody input[data-field]');
    for (var i = 0; i < inputs.length; i++) {
      values[inputs[i].dataset.field] = inputs[i].value;
    }
    var rec = await api('/api/jobs/' + encodeURIComponent(state.jobId) + '/records/' + state.recordIdx + '/metadata', {
      method: 'PUT', body: {values: values}
    });
    await applyRecordUpdate(rec, '元数据已保存并重新质检。');
  });

  var saveKeywords = withRecordAction(async function () {
    if (blockIfOtherDirty('keywords')) return;
    var inputs = document.querySelectorAll('#keywordTable input[data-kw-index]');
    var keywords = [];
    for (var i = 0; i < inputs.length; i++) keywords.push(inputs[i].value.trim());
    var rec = await api('/api/jobs/' + encodeURIComponent(state.jobId) + '/records/' + state.recordIdx + '/keywords', {
      method: 'PUT', body: {keywords: keywords}
    });
    await applyRecordUpdate(rec, '关键词已保存并重新质检。清空的关键词行已删除。');
  });

  var confirmFindings = withRecordAction(async function () {
    if (blockIfOtherDirty(null)) return;
    var ids = [];
    var checks = document.querySelectorAll('#findingsBody .finding-check:not(:disabled)');
    for (var i = 0; i < checks.length; i++) if (checks[i].checked) ids.push(checks[i].dataset.id);
    if (!ids.length) { showToast('请先勾选要确认的发现项。', true); return; }
    var rec = await api('/api/jobs/' + encodeURIComponent(state.jobId) + '/records/' + state.recordIdx + '/confirm', {
      method: 'POST', body: {finding_ids: ids}
    });
    await applyRecordUpdate(rec, '已确认 ' + ids.length + ' 项，报告与状态已更新。');
  });

  var recheckRecord = withRecordAction(async function () {
    if (blockIfOtherDirty(null)) return;
    var rec = await api('/api/jobs/' + encodeURIComponent(state.jobId) + '/records/' + state.recordIdx + '/recheck', {method: 'POST'});
    await applyRecordUpdate(rec, '已重新质检并更新报告。');
  });

  function downloadRecord() {
    if (!state.jobId || state.recordIdx === null) return;
    var url = '/api/jobs/' + encodeURIComponent(state.jobId) + '/records/' + state.recordIdx + '/download';
    var a = document.createElement('a');
    a.href = url;
    a.download = '';
    document.body.appendChild(a);
    a.click();
    a.remove();
  }

  function downloadOriginal() {
    if (!state.jobId || state.recordIdx === null) return;
    var url = '/api/jobs/' + encodeURIComponent(state.jobId) + '/records/' + state.recordIdx + '/original';
    var a = document.createElement('a');
    a.href = url;
    a.download = '';
    document.body.appendChild(a);
    a.click();
    a.remove();
  }

  async function refreshHealth() {
    var badge = $('healthBadge');
    try {
      var h = await api('/api/health');
      badge.className = 'badge pass';
      badge.textContent = 'Web v' + (h.version || '') + ' · 服务正常';
      badge.title = '本机 Web 服务正常';
    } catch (err) {
      badge.className = 'badge fail';
      badge.textContent = '无法连接服务';
      badge.title = err.message;
      setAlert('无法连接本机 Web 服务：' + err.message);
    }
  }

  // ---------------------------------------------------------------- events
  function bindEvents() {
    $('homeBtn').addEventListener('click', function () { setView('upload'); });
    $('settingsBtn').addEventListener('click', openSettingsView);
    $('backFromSettings').addEventListener('click', function () { setView(state.returnView || 'upload'); });
    $('refreshJobs').addEventListener('click', function () { loadJobs(true); });

    var dropZone = $('dropZone');
    var fileInput = $('fileInput');
    dropZone.addEventListener('click', function (ev) {
      if (ev.target === fileInput || state.uploadBusy) return;
      fileInput.click();
    });
    dropZone.addEventListener('keydown', function (ev) {
      if (ev.target !== dropZone) return;
      if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); fileInput.click(); }
    });
    fileInput.addEventListener('change', function () {
      var files = Array.from(fileInput.files || []);
      fileInput.value = '';
      if (files.length) uploadFiles(files);
    });
    ['dragenter', 'dragover'].forEach(function (name) {
      dropZone.addEventListener(name, function (ev) {
        ev.preventDefault();
        if (!state.uploadBusy) dropZone.classList.add('drag');
      });
    });
    dropZone.addEventListener('dragleave', function (ev) {
      if (!dropZone.contains(ev.relatedTarget)) dropZone.classList.remove('drag');
    });
    dropZone.addEventListener('drop', function (ev) {
      ev.preventDefault();
      dropZone.classList.remove('drag');
      if (state.uploadBusy) return;
      var files = ev.dataTransfer && ev.dataTransfer.files ? Array.from(ev.dataTransfer.files) : [];
      if (files.length) uploadFiles(files);
    });

    $('offlineCheck').addEventListener('change', updateModeNotes);
    $('modelCheck').addEventListener('change', updateModeNotes);
    $('mineruCheck').addEventListener('change', updateModeNotes);
    $('securitySelect').addEventListener('change', function () { renderApprovalBox(); updateModeNotes(); });
    $('createJobBtn').addEventListener('click', createJob);
    $('cancelJobBtn').addEventListener('click', cancelCurrentJob);

    $('recordsList').addEventListener('click', function (ev) {
      var chip = ev.target.closest ? ev.target.closest('.record-chip') : null;
      if (!chip) return;
      selectRecord(Number(chip.dataset.index));
    });

    var tabs = document.querySelectorAll('.tab-btn');
    for (var i = 0; i < tabs.length; i++) {
      tabs[i].addEventListener('click', function () { setActiveTab(this.getAttribute('data-tab')); });
    }

    var editor = $('markdownEditor');
    editor.addEventListener('input', function () {
      updateGutter();
      markEditorDirty();
      schedulePreviewRefresh();
    });
    editor.addEventListener('scroll', function () { $('editorGutter').scrollTop = editor.scrollTop; });
    editor.addEventListener('click', schedulePreviewSync);
    editor.addEventListener('keyup', function (ev) {
      if (ev.key === 'Tab') return;
      schedulePreviewSync();
    });
    editor.addEventListener('keydown', function (ev) {
      if (ev.key !== 'Tab' || ev.shiftKey || ev.ctrlKey || ev.altKey) return;
      ev.preventDefault();
      var start = editor.selectionStart;
      var end = editor.selectionEnd;
      editor.setRangeText('    ', start, end, 'end');
      editor.dispatchEvent(new Event('input', {bubbles: true}));
    });
    $('saveMarkdownBtn').addEventListener('click', saveMarkdown);
    $('revertMarkdownBtn').addEventListener('click', revertMarkdown);

    // 原始 PDF 页图与清洗预览按滚动比例双向联动；用户可保留关闭偏好。
    try {
      if (window.localStorage.getItem('docclean.syncScroll') === '0') {
        $('syncScroll').checked = false;
      }
    } catch (ignore) {}
    $('syncScroll').addEventListener('change', function () {
      try {
        window.localStorage.setItem('docclean.syncScroll', this.checked ? '1' : '0');
      } catch (ignore) {}
    });
    $('rawPdf').addEventListener('scroll', function () {
      syncScroller(this, $('previewPane'));
      updatePdfPageLabel();
    });
    $('rawText').addEventListener('scroll', function () {
      syncScroller(this, $('previewPane'));
    });
    $('previewPane').addEventListener('scroll', function () {
      var raw = $('rawPdf').hidden ? $('rawText') : $('rawPdf');
      syncScroller(this, raw);
      if (!$('rawPdf').hidden) updatePdfPageLabel();
    });

    $('metaTableBody').addEventListener('input', function () { state.metaDirty = true; syncButtons(); });
    $('saveMetaBtn').addEventListener('click', saveMetadata);
    $('keywordTable').addEventListener('input', function () { state.keywordDirty = true; syncButtons(); });
    $('saveKeywordsBtn').addEventListener('click', saveKeywords);

    $('findingsBody').addEventListener('click', function (ev) {
      var btn = ev.target.closest ? ev.target.closest('.goto-line') : null;
      if (btn) gotoMarkdownLine(Number(btn.dataset.line));
    });
    $('findingGotoHint').addEventListener('click', function () {
      if (state.record) gotoMarkdownLine(1);
    });
    $('confirmFindingsBtn').addEventListener('click', confirmFindings);
    $('recheckBtn').addEventListener('click', recheckRecord);
    $('downloadRecordBtn').addEventListener('click', downloadRecord);
    $('downloadOriginalBtn').addEventListener('click', downloadOriginal);

    $('set_llm_provider').addEventListener('change', selectProviderProfile);
    $('set_mineru_service').addEventListener('change', syncProviderPlaceholder);
    $('settingsForm').addEventListener('submit', saveSettings);
    $('testLLMBtn').addEventListener('click', testLLM);

    window.addEventListener('beforeunload', function (ev) {
      if (!hasDirty()) return;
      ev.preventDefault();
      ev.returnValue = '';
    });
  }

  async function init() {
    bindEvents();
    setActiveTab('compare');
    syncButtons();
    try {
      await reloadSettings(true);
    } catch (err) {
      reportError(err);
    }
    refreshHealth();
    await loadJobs(false);
    window.setInterval(tick, 1200);
  }

  init().catch(function (err) {
    var box = $('globalAlert');
    box.hidden = false;
    box.textContent = '页面初始化失败：' + (err && err.message ? err.message : err);
  });
})();
