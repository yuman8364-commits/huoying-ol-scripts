(() => {
  const D = window.HYOL_DEMO;
  const N = window.HYOL_NATIVE || { enabled: false };
  const params = new URLSearchParams(location.search);
  const nativeMode = Boolean(N?.enabled);
  // One-shot CLI previews must not inherit saved values or overwrite a user's task order.
  let previewing = nativeMode && params.get('acceptance')==='1';
  if (nativeMode) Object.assign(D.RUN_STATUS, {
    starting: { label: '启动中', title: '已收到开始，正在启动', tone: 'info' },
    checking: { label: '检查中', title: '正在检查并回木叶村', tone: 'info' },
    leaders: { label: '识别中', title: '正在核实队长标签', tone: 'info' },
  });
  const layout = document.querySelector('.workspace-layout');
  const navButtons = document.querySelectorAll('.nav-item[data-page]');
  const checkButton = document.querySelector('[data-action="check-window"]');
  const saveButton = document.querySelector('[data-action="save-settings"]');
  const main = document.getElementById('main-content');
  const dock = document.getElementById('run-dock');
  const dialog = document.getElementById('app-dialog');
  const dialogContent = document.getElementById('dialog-content');
  const scenarioSelect = document.getElementById('scenario-select');
  const state = {
    page: 'plan',
    config: D.freshConfig(),
    scenario: 'idle',
    snapshot: null,
    autoTimer: null,
    stopTimer: null,
    advancedOpen: false,
    detectedLeaders: '',
    accountFilter: 'all',
    logSearch: '',
    logLevel: 'all',
    logAccount: 'all',
    logTask: 'all',
    taskSettings: '',
    autoScroll: true,
    detailSelection: null,
    nativePending: false,
    nativeStartToken: 0,
    nativeRunId: '',
    logClearedId: 0,
    lastCheck: '',
    lastLeaders: '',
    closeNotice: '',
    settingsLoaded: !nativeMode,
    settingsSaving: false,
    onboarding: null,
    tour: null,
  };

  const ICONS = {
    plan: '<rect x="4" y="4" width="16" height="16" rx="3"/><path d="M8 9h8M8 13h5M8 17h3"/>',
    progress: '<path d="M5 19V9m7 10V5m7 14v-7"/><path d="M3 21h18"/>',
    logs: '<path d="M6 3h9l4 4v14H6z"/><path d="M14 3v5h5M9 12h6M9 16h6"/>',
    help: '<circle cx="12" cy="12" r="9"/><path d="M9.7 9a2.4 2.4 0 0 1 4.6 1c0 2-2.3 2.1-2.3 4M12 17h.01"/>',
    shield: '<path d="M12 3 5 6v5c0 4.6 2.8 8 7 10 4.2-2 7-5.4 7-10V6z"/><path d="m9 12 2 2 4-4"/>',
    play: '<path d="m9 6 9 6-9 6z"/>',
    stop: '<rect x="7" y="7" width="10" height="10" rx="1"/>',
    check: '<path d="m5 12 4 4L19 6"/>',
    alert: '<path d="M12 3 2.8 20h18.4z"/><path d="M12 9v5m0 3h.01"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6m0-10h.01"/>',
    users: '<circle cx="9" cy="8" r="3"/><path d="M3 20v-2a6 6 0 0 1 12 0v2M16 5a3 3 0 0 1 0 6m2 3a5 5 0 0 1 3 4v2"/>',
    user: '<circle cx="12" cy="8" r="3"/><path d="M5 21v-2a7 7 0 0 1 14 0v2"/>',
    team: '<circle cx="8" cy="9" r="3"/><circle cx="17" cy="8" r="2.5"/><path d="M2 20v-2a6 6 0 0 1 12 0v2m1-6a5 5 0 0 1 7 4v4"/>',
    arena: '<path d="m6 4 6 3 6-3v8c0 4-2.5 7-6 9-3.5-2-6-5-6-9z"/><path d="m9 14 3-6 3 6"/>',
    bond: '<path d="M9 15 6.5 17.5a3.5 3.5 0 0 1-5-5L6 8a3.5 3.5 0 0 1 5 0"/><path d="m15 9 2.5-2.5a3.5 3.5 0 0 1 5 5L18 16a3.5 3.5 0 0 1-5 0M8 12h8"/>',
    weekend: '<rect x="4" y="4" width="16" height="16" rx="3"/><path d="m4 15 5-5 4 4 3-3 4 4M8 3v3m8-3v3"/>',
    treasure: '<path d="M4 8h16v12H4zM3 4h18v4H3zM9 4v4m6-4v4M10 13h4v3h-4z"/>',
    refresh: '<path d="M20 7v5h-5M4 17v-5h5"/><path d="M6.1 8a7 7 0 0 1 11.8-1L20 12M4 12l2.1 5a7 7 0 0 0 11.8-1"/>',
    download: '<path d="M12 3v12m-4-4 4 4 4-4M4 20h16"/>',
    folder: '<path d="M3 6h7l2 2h9v11H3z"/>',
    trash: '<path d="M4 7h16M9 7V4h6v3m3 0-1 14H7L6 7m4 4v6m4-6v6"/>',
    close: '<path d="m6 6 12 12M18 6 6 18"/>',
    file: '<path d="M6 3h9l4 4v14H6zM14 3v5h5"/>',
    eye: '<path d="M2 12s3.5-6 10-6 10 6 10 6-3.5 6-10 6S2 12 2 12Z"/><circle cx="12" cy="12" r="2.5"/>',
    arrow: '<path d="M4 12h16m-5-5 5 5-5 5"/>',
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    settings: '<circle cx="12" cy="12" r="3"/><path d="M12 2v3m0 14v3M2 12h3m14 0h3M5 5l2 2m10 10 2 2M19 5l-2 2M7 17l-2 2"/>',
    code: '<path d="m8 7-5 5 5 5m8-10 5 5-5 5m-3-13-2 16"/>',
  };
  function icon(name, extra = '') {
    return `<svg class="icon ${extra}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name] || ICONS.info}</svg>`;
  }
  function esc(value) {
    const text = String(value ?? '');
    if (!/[&<>"']/.test(text)) return text;
    return text.replace(/[&<>"']/g, (char) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[char]);
  }
  function pad(value) { return String(value).padStart(2, '0'); }
  function nowText() {
    const now = new Date();
    return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())} ${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`;
  }
  function clockText() { return nowText().slice(11); }
  function statusBadge(status, override = '') {
    const meta = D.STATUS[status] || { label: '待核实', tone: 'warning' };
    return `<span class="status-badge tone-${meta.tone}">${esc(override || meta.label)}</span>`;
  }
  function runMeta(status) { return D.RUN_STATUS[status] || D.RUN_STATUS.idle; }
  function clearTimers() {
    clearInterval(state.autoTimer);
    clearTimeout(state.stopTimer);
    state.autoTimer = null;
    state.stopTimer = null;
  }
  function toast(message, tone = 'info') {
    const region = document.getElementById('toast-region');
    const item = document.createElement('div');
    item.className = `toast ${tone}`;
    item.innerHTML = `${icon(tone === 'warning' ? 'alert' : 'check')}<span>${esc(message)}</span>`;
    region.appendChild(item);
    while (region.children.length > 3) region.firstElementChild.remove();
    setTimeout(() => item.remove(), 3600);
  }

  // One traversal supplies both the global task priority and the account filter.
  function summarize() {
    const counts = { done: 0, running: 0, pending: 0, offline: 0, new: 0, skipped: 0 };
    const first = {};
    const categories = new Map();
    let offline;
    for (const account of state.snapshot?.accounts || []) {
      const statuses = new Set();
      for (const code of state.snapshot.taskCodes) {
        const status = account.tasks[code]?.status || 'new';
        counts[status] = (counts[status] || 0) + 1;
        first[status] ??= { account, code };
        statuses.add(status);
      }
      if (statuses.has('offline') || /掉线|离线|断开|中断|offline/i.test(account.health || '')) {
        offline ??= account;
        categories.set(account, 'offline');
      } else if (statuses.has('pending') || statuses.has('skipped')) categories.set(account, 'attention');
      else if (statuses.has('running')) categories.set(account, 'running');
      else if (!statuses.size || (statuses.size === 1 && statuses.has('done'))) categories.set(account, 'done');
      else categories.set(account, 'waiting');
    }
    if (state.snapshot) counts.attention = counts.pending + counts.offline + counts.skipped;
    return { counts, categories, offline, first, current: first.running || first.pending || first.offline };
  }

  const headings = {
    plan: ['工作台', '任务计划', '组织本轮账号与任务，确认执行清单后开始。'],
    progress: ['仅当前运行', '本轮进度', '查看已核实结果、待处理原因与证据；不显示历史累计。'],
    logs: ['运行诊断', '运行日志', '按账号、级别或事件检索；长日志完整换行保留。'],
  };
  const nativeActive = () => Boolean(state.nativePending || N.info?.busy || N.submitted);
  let lastPage, lastMain, lastDock, lastSequence;
  function render() {
    const active = document.activeElement;
    const focus = nativeMode && active?.id === 'log-search' && document.hasFocus();
    const selection = focus && [active.selectionStart, active.selectionEnd];
    const oldScroll = main.scrollTop;
    const summary = summarize();
    const locked = nativeMode && (!N.ready || nativeActive() || !state.settingsLoaded || state.settingsSaving);
    const plan = !state.snapshot || state.page === 'plan' || state.nativePending || state.snapshot.status === 'starting' ? D.planFor(state.config) : null;
    const logs = allLogs();
    renderHeader(summary.counts.attention, locked);
    renderMain(summary, plan, locked && (state.page === 'plan' || Boolean(state.tour)), logs);
    renderDock(summary.current, plan);
    renderActivityRail(logs);
    scenarioSelect.value = state.scenario;
    if (!nativeMode) return;
    const sequence = logs.reduce((max, row) => Math.max(max, row.id || 0), 0);
    main.scrollTop = state.page === 'logs' && state.autoScroll && sequence !== lastSequence ? main.scrollHeight : oldScroll;
    lastSequence = sequence;
    if (focus && document.hasFocus() && active.isConnected) {
      active.focus({ preventScroll: true });
      active.setSelectionRange(...selection);
    }
  }

  function renderHeader(count, locked) {
    if (lastPage !== state.page) {
      lastPage = state.page;
      const [eyebrow, title, description] = headings[state.page];
      document.getElementById('page-eyebrow').textContent = eyebrow;
      document.getElementById('page-title').textContent = title;
      document.getElementById('page-description').textContent = description;
      navButtons.forEach((button) => {
        const active = button.dataset.page === state.page;
        button.classList.toggle('is-active', active);
        if (active) button.setAttribute('aria-current', 'page');
        else button.removeAttribute('aria-current');
      });
    }
    checkButton.disabled = saveButton.disabled = nativeMode ? locked : ['running', 'stopping'].includes(state.snapshot?.status);
    importButton.disabled = exportButton.disabled = saveButton.disabled || Boolean(state.tour) || state.settingsSaving;
    const badge = document.getElementById('nav-attention');
    badge.hidden = !count;
    badge.textContent = count > 99 ? '99+' : String(count);
    badge.title = `${count} 个任务状态需要关注`;
  }

  function renderMain(summary, plan, locked, logs) {
    if (!state.tour && state.page === 'logs') {
      lastMain = null;
      return renderLogs(main, logs);
    }
    const html = state.tour ? renderTour() : state.page === 'plan' ? renderPlan(plan) : renderProgress(summary);
    if (lastMain?.html === html && lastMain.locked === locked) return;
    const scroll = state.page === 'plan' ? '.queue-scroll' : nativeMode && state.page === 'progress' && '.table-wrap';
    const axis = state.page === 'plan' ? 'scrollTop' : 'scrollLeft';
    const position = scroll && main.querySelector(scroll)?.[axis];
    main.innerHTML = html;
    if (state.page === 'progress' && !state.tour) main.querySelector('.progress-card tbody')?.replaceWith(accountBody);
    lastMain = { html, locked };
    if (locked) main.querySelectorAll('input,select,button').forEach(el => el.disabled = true);
    const target = scroll && main.querySelector(scroll);
    if (target) target[axis] = position || 0;
  }

  function renderDock(current, plan) {
    const snapshot = state.snapshot;
    const status = nativeMode && state.nativePending ? 'starting' : nativeMode && N.info?.busy && N.info.operation !== 'run'
      ? (N.info.operation === 'leaders' ? 'leaders' : 'checking') : snapshot?.status || 'idle';
    const meta = runMeta(status);
    let title = meta.title;
    let subtitle = !snapshot || state.scenario === 'idle'
      ? `${plan.title} · ${plan.taskCodes.length} 个执行环节`
      : `${snapshot.runId}${nativeMode ? '' : ' · 界面演示数据'}`;
    if (status === 'starting') subtitle = `${plan.title} · 正在交接游戏窗口并核对当前账号`;
    if (status === 'running') {
      if (current) subtitle = `${current.account.label} · ${D.taskLabel(current.code)} · ${current.account.identity}`;
      else if (nativeMode && N.info?.detail) subtitle = N.info.detail;
      if (snapshot.warning) title = '执行中 · 进度显示待刷新';
    }
    if (status === 'stopping') subtitle = '停止交接中，保留断点；不会开始新的任务动作。';
    if (status === 'stopped') subtitle = '未核实内容保留待处理；再次开始将创建新运行。';
    if (status === 'pending') subtitle = '请查看待核实账号与原因；未确认项目不计完成。';
    if (status === 'not_open') subtitle = '活动未开放，未执行且不计完成。';
    const active = nativeMode ? nativeActive() : ['running', 'stopping'].includes(status);
    let controls = active
      ? `${state.page !== 'progress' ? '<button class="button button-secondary" data-page="progress">查看进度</button>' : ''}<span class="key-hint"><kbd>F12</kbd> 紧急停止</span><button class="button button-danger button-large" data-action="stop" ${status === 'stopping' ? 'disabled' : ''}>${icon('stop')}${status === 'stopping' ? '正在停止…' : '停止本轮'}</button>`
      : `${state.page !== 'plan' ? '<button class="button button-secondary" data-page="plan">调整任务</button>' : ''}<button class="button button-primary button-large" data-action="start">${icon('play')}${['stopped', 'pending', 'complete', 'not_open'].includes(status) ? '开始新运行' : '开始本轮'}</button>`;
    if (!nativeMode && !active) controls = controls.replace('开始本轮','开始演示').replace('开始新运行','重新演示');
    if (nativeMode && !N.ready && !active) controls = '<button class="button button-primary button-large" disabled>连接运行层中…</button>';
    else if (nativeMode && !active && (!state.settingsLoaded || state.settingsSaving)) controls = '<button class="button button-primary button-large" disabled>'+ (state.settingsSaving ? '正在保存设置…' : '正在读取保存设置…')+'</button>';
    if(!active && (state.tour || state.onboarding?.required))controls='<button class="button button-primary button-large" data-action="onboarding">先查看六组设置</button>';
    const html = `<div class="dock-status"><span class="dock-status-icon tone-${meta.tone}">${icon(active ? 'clock' : status === 'complete' ? 'check' : status === 'idle' ? 'plan' : 'alert')}</span><div class="dock-copy"><strong>${esc(title)}</strong><span>${esc(subtitle)}</span></div></div><div class="dock-actions">${controls}</div>`;
    if (lastDock !== html) {
      dock.innerHTML = html;
      lastDock = html;
    }
  }

  function renderPlan(plan) {
    const section = state.config.section;
    return `<div class="workstation">${renderQueue()}<div class="plan-layout queue-settings"><div class="plan-editor">
      <div class="mode-switch plan-modes" role="tablist" aria-label="任务组织方式">
        ${modeCard('daily', 'user', '单人 / 多账号', '当前窗口或最多六个标签')}
        ${modeCard('team', 'team', '组队任务', '自动建队或衔接已有队伍')}
        ${modeCard('independent', 'arena', '独立任务', '拼图、修行录及其他独立任务')}
        ${modeCard('anniversary', 'weekend', '周年庆活动', '周年庆签到及本期相关内容')}
      </div>
      ${section === 'daily' ? renderDaily() : section === 'team' ? renderTeam() : section === 'anniversary' ? renderAnniversary() : renderIndependent()}
    </div>${renderSummary(plan)}</div></div>`;
  }

  function modeCard(code, iconName, title, description, daily = false) {
    const dailyMode = state.config.dailyMode === 'training_record' ? 'training_record' : 'manual';
    const active = (daily ? dailyMode : state.config.section) === code;
    const target = daily ? `data-daily-mode="${code}"` : `data-section="${code}" role="tab" aria-selected="${active}"`;
    return `<button class="mode-card ${active ? 'is-active' : ''}" ${target}><span class="mode-icon">${icon(iconName)}</span><span class="mode-copy"><strong>${title}</strong><span>${description}</span></span></button>`;
  }

  function phaseFlow(...steps) {
    const arrow = `<div class="phase-arrow">${icon('arrow')}</div>`;
    return `<div class="phase-flow">${steps.map(([title, description]) => `<div class="phase-card"><strong>${title}</strong><span>${description}</span></div>`).join(arrow)}</div>`;
  }

  function cardHeader(number, title, description, tools = '') {
    return `<div class="card-header"><div><h2>${number ? `<span class="section-number">${number}</span>` : ''}${title}</h2><p>${description}</p></div>${tools ? `<div class="card-tools">${tools}</div>` : ''}</div>`;
  }

  function renderDaily() {
    const config = state.config;
    const group=config.scope==='current'?'current':'solo';
    const training = config.dailyMode === 'training_record';
    const modes = `<section class="card">${cardHeader('01','单人任务方式','可自选日常，也可按修行录自动识别缺项。')}<div class="card-body"><div class="mode-switch" aria-label="单人任务方式">${modeCard('manual', 'plan', '自选日常', '勾选任务，自行安排执行顺序', true)}${modeCard('training_record', 'check', '按修行录补任务', '先领完奖励，再为每个账号安排日常', true)}</div></div></section>`;
    const selection = training ? `<section class="card training-mode-card">${cardHeader('03','修行录自动补任务','每个账号先领完奖励，重新识别当前缺项后安排日常。')}<div class="card-body">${phaseFlow(['1 · 领完可领奖励', '遍历各页，领取已达成的目标奖励'], ['2 · 重新识别并安排', '按本号最新目标与缺口定制日常'], ['3 · 逐项执行与更新', '连续完成可靠目标，仅在解锁边界复核'])}<div class="inline-note">${icon('info')}<span>领奖结果待核实会暂停本号排任务；计数不明、未开放或尚未支持的目标保留原因。进度页显示各账号的日常计划。</span></div>${commonControls()}</div></section>` : `<section class="card">${cardHeader('03', '选择单人任务', '可在下方调整执行顺序；在线福利默认最后领取。', taskTools(group))}<div class="card-body">${renderTaskGrid(group)}${renderSoloParameters()}</div></section>`;
    return modes + `<section class="card">${cardHeader('02', '账号范围', '标签仅代表窗口位置；账号身份在正式运行时重新核实。')}
      <div class="card-body"><div class="choice-grid">
        ${scopeChoice('current', '当前账号', '只操作当前游戏窗口', 'user')}
        ${scopeChoice('multi', '多个账号', '按当前配置顺序处理 1～6 个标签', 'users')}
      </div>${config.scope === 'multi' ? renderAccountCount() : '<div class="inline-note">' + icon('info') + '<span>单窗口任务未确认身份时显示“待核验”，不会显示为在线。</span></div>'}</div></section>
      ${selection}`;
  }

  function renderAnniversary() {
    return `<section class="card">${cardHeader('01', '周年庆活动', '本期内容按游戏中的限时入口执行；未检测到时自动略过。')}<div class="card-body"><div class="phase-flow">${D.ANNIVERSARY_TASKS.map(task => `<div class="phase-card"><strong>${esc(task.label)}</strong><span>${esc(task.description)}</span></div>`).join('')}</div><div class="inline-note">${icon('clock')}<span>本期薪火签到活动截至 2026年11月25日。按游戏实际解锁进度继续领取，不固定停在第1天。</span></div></div></section>
      <section class="card">${cardHeader('02', '账号范围', '从第1个标签开始，逐个核实所选账号；只处理周年庆内容。')}<div class="card-body">${renderAccountCount()}<div class="fixed-rule" style="margin-top:14px">${icon('shield')}<div>已领取的奖励只复核；领取结果未知时保留原凭据，下次先核对。完成后回村，关闭最后托管。活动结束或入口不存在时静默略过。</div></div></div></section>`;
  }

  function scopeChoice(value, title, description, iconName) {
    const config = state.config;
    return `<div class="choice-card"><input id="scope-${value}" type="radio" name="scope" value="${value}" data-config="scope" ${config.scope === value ? 'checked' : ''}><label for="scope-${value}"><strong>${iconName === 'user' ? '当前窗口' : '多标签'} · ${title}</strong><small>${description}</small></label></div>`;
  }

  const accountSlots = [1, 2, 3, 4, 5, 6];
  const slotLabels = accountSlots.map(slot => [slot, `标签 ${slot}`]);
  const bondModes = [['battles', '固定场数'], ['kills', '击杀宝箱档位达标'], ['score', '积分降到指定值']];
  function options(choices, selected) {
    return choices.map(([value, label]) => `<option value="${value}" ${value === selected ? 'selected' : ''}>${label}</option>`).join('');
  }
  function selectField(key, label, choices, disabled = false) {
    return `<label class="field">${label ? `<span>${label}</span>` : ''}<select data-config="${key}" ${disabled ? 'disabled' : ''}>${options(choices, state.config[key])}</select></label>`;
  }
  function switchField(key, label, disabled = false, style = '') {
    return `<label class="switch-label" ${style}><input type="checkbox" data-config="${key}" ${state.config[key] && !disabled ? 'checked' : ''} ${disabled ? 'disabled' : ''}>${label}</label>`;
  }

  function renderAccountCount() {
    const count = Number(state.config.accountCount);
    return `<div class="account-count-row"><div><strong>本轮最多处理账号数</strong><small>从标签 1 开始，按现有配置顺序执行</small></div><div class="stepper"><button data-action="account-minus" aria-label="减少账号" ${count <= 1 ? 'disabled' : ''}>−</button><output aria-label="账号数量">${count} / 6</output><button data-action="account-plus" aria-label="增加账号" ${count >= 6 ? 'disabled' : ''}>+</button></div></div>
      <div class="account-slots">${accountSlots.map(slot => `<span class="account-slot ${slot <= count ? 'is-included' : ''}">标签 ${slot}${slot <= count ? ' · 纳入本轮' : ''}</span>`).join('')}</div>`;
  }

  function taskTools(group) {
    return `<button class="text-button" data-action="clear-tasks" data-task-group="${group}">清空</button><button class="text-button" data-action="default-tasks" data-task-group="${group}">恢复默认</button>`;
  }

  const catalogs = { current: D.CURRENT_TASKS, solo: D.SOLO_TASKS, team: D.TEAM_TASKS, pipeline: D.PIPELINE_TASKS };
  const selections = { solo: 'tasks', team: 'teamTasks', pipeline: 'pipelineTasks' };
  const keepsTeam = code => code === 'bond' || code === 'arena_3v3';
  const isSolo = code => D.SOLO_TASKS.some(task => task.code === code);
  const currentTasks = selected => ({
    tasks: selected.filter(isSolo),
    currentTeamTasks: selected.filter(code => D.CURRENT_TEAM_TASKS.some(task => task.code === code)),
  });
  const selectionFor = group => group === 'current' ? [...state.config.tasks, ...state.config.currentTeamTasks] : state.config[selections[group]];
  function setSelection(group, selected) {
    if (group !== 'current') state.config[selections[group]] = selected;
    else {
      Object.assign(state.config, currentTasks(selected));
      if (selected.some(keepsTeam)) state.config.finalManaged = false;
    }
  }
  function setOrder(group, order) {
    const orders = state.config.taskOrder ||= D.defaultOrders();
    if (group === 'current') {
      state.config.currentTaskOrder = order;
      orders.solo = order.filter(isSolo);
    } else orders[group] = order;
    persistTaskOrder();
  }

  function renderTaskGrid(group) {
    const tasks = catalogs[group], selected = selectionFor(group);
    const order = D.orderedCatalog(state.config, group, tasks).filter(code => selected.includes(code));
    return `<div class="task-grid">${tasks.map((task) => {
      const checked = selected.includes(task.code);
      return `<label class="task-card ${checked ? 'is-selected' : ''}"><input type="checkbox" data-task-group="${group}" data-task-code="${task.code}" ${checked ? 'checked' : ''}><span class="task-card-content"><span class="task-card-title">${task.label}${!task.default ? '<span class="mini-tag">默认不选</span>' : ''}</span><span class="task-card-description">${task.description}</span></span></label>`;
    }).join('')}</div><div class="task-order"><strong>执行顺序</strong><small>调整后用于下一次开始，当前运行按开始时的顺序执行。</small>${order.map((code,index) => `<div class="task-order-row"><span>${index+1}. ${esc(D.taskLabel(code))}</span><div><button type="button" class="text-button" data-action="task-up" data-task-group="${group}" data-task-code="${code}" aria-label="上移${esc(D.taskLabel(code))}" ${index===0?'disabled':''}>上移</button><button type="button" class="text-button" data-action="task-down" data-task-group="${group}" data-task-code="${code}" aria-label="下移${esc(D.taskLabel(code))}" ${index===order.length-1?'disabled':''}>下移</button></div></div>`).join('')}</div>`;
  }

  let orderLoad = null;
  let orderSave = Promise.resolve();
  let orderTimer = null;
  let pendingOrder = null;
  let orderRevision = 0;
  let settingsLoad = null;
  const withTimeout=(promise,ms,label)=>Promise.race([promise,new Promise((_,reject)=>setTimeout(()=>reject(new Error(label)),ms))]);
  const importButton = document.querySelector('[data-action="import-plan"]');
  const exportButton = document.querySelector('[data-action="export-plan"]');
  const planInput = document.getElementById('plan-file');

  function portableConfig(source) {
    // Only settings travel between machines. An imported confirmation must never
    // authorize a new round, purchases, or the continuation of an escort.
    const config = D.freshConfig();
    if (!source || typeof source !== 'object' || Array.isArray(source)) throw new Error('计划格式错误');
    const invalid = () => { throw new Error('计划字段无效，请重新导出。'); };
    const labels = {
      section: ['daily','team','independent','anniversary'], dailyMode: ['manual','training_record'],
      scope: ['current','multi'], teamMode: ['auto','pipeline'], formation: ['keep','main','fast'],
      arenaTargetMode: ['tickets','wins'], bondStopMode: ['endless','battles','wins'],
      bondTargetMode: ['battles','kills','score'], trainingArenaStopPolicy: ['auto','final_goal','tickets'],
      independent: ['arena','bond','weekend','treasure','puzzle','training_record'],
    };
    const catalog = {tasks:D.SOLO_TASKS, currentTeamTasks:D.CURRENT_TEAM_TASKS, teamTasks:D.TEAM_TASKS,
      pipelineTasks:D.PIPELINE_TASKS, currentTaskOrder:D.CURRENT_TASKS};
    const slots = v => Number.isInteger(v) && v > 0 && v <= 6;
    const unique = list => new Set(list).size === list.length;
    const ranges = {accountCount:[1,6], leader:[1,6], arenaWins:[1,10], bondCount:[1,99],
      bondKillTarget:[0,999], bondScoreTarget:[0,99999], escortRemaining:[0,2]};
    const within = (v, [low,high]) => Number.isInteger(v) && low<=v && v<=high;
    const slotLimits = {members:2, preformedTrio:3, pipelineLeaders:3};
    const goals = {battles:ranges.bondCount, kills:ranges.bondKillTarget, score:ranges.bondScoreTarget};
    if (!Object.keys(source).length) invalid();
    for (const [key,value] of Object.entries(source)) {
      if (key === 'taskOrder') {
        const orders = D.defaultOrders();
        if (!value || Object.keys(value).length !== Object.keys(orders).length) invalid();
        for (const [group, allowed] of Object.entries(orders)) {
          const list = value?.[group];
          if (!Array.isArray(list) || list.length !== allowed.length || !allowed.every(code=>list.includes(code))) invalid();
          orders[group] = list;
        }
        config.taskOrder = orders;
        continue;
      }
      if (!Object.prototype.hasOwnProperty.call(config,key) || typeof value !== typeof config[key]) invalid();
      if (labels[key] && !labels[key].includes(value)) invalid();
      if (typeof value === 'number' && !within(value,ranges[key])) invalid();
      if (Array.isArray(config[key])) {
        if (!Array.isArray(value) || value.length > 32) invalid();
        if (catalog[key] && (new Set(value).size !== value.length || value.some(code=>!catalog[key].some(t=>t.code===code)))) invalid();
        if (slotLimits[key]) {
          const chosen = key==='pipelineLeaders' ? value.filter(v=>v!==null && v!=='') : value;
          if (value.length > slotLimits[key] || !chosen.every(slots) || !unique(chosen)) invalid();
          if (key==='preformedTrio' && value.length!==3) invalid();
        }
        if (key==='preformedPairs' && (value.length>3 || value.some(pair=>!Array.isArray(pair) || pair.length!==2
            || !pair.every(slots)) || !unique(value.flat()))) invalid();
        if (key==='bondTeamGoals' && (value.length>3 || value.some(row=>!Array.isArray(row) || row.length!==3
            || !slots(row[0]) || !labels.bondTargetMode.includes(row[1]) || !within(row[2],goals[row[1]]))
            || !unique(value.map(row=>row[0])))) invalid();
      }
      config[key] = key==='pipelineLeaders' ? value.map(v=>v===''?null:v) : value;
    }
    config.tasks = config.tasks.filter(code=>code!=='grocery');
    config.groceryItems = [];
    config.newBondRound = config.escortPriorSettled = false;
    return config;
  }

  function exportPlan() {
    let content;
    try { content = JSON.stringify({version:1, config:portableConfig(state.config)}, null, 2); }
    catch (_) { toast('计划暂时无法导出，请核对标签是否重复、次数和目标值是否有效。','warning'); return; }
    const url = URL.createObjectURL(new Blob([content], {type:'application/json'}));
    const link = document.createElement('a');
    link.href = url;
    link.download = 'hyol-plan.json';
    link.click();
    setTimeout(()=>URL.revokeObjectURL(url), 1000);
  }

  planInput.addEventListener('change', async () => {
    const file = planInput.files[0];
    planInput.value = '';
    if (!file || importButton.disabled) return;
    try {
      if (file.size > 65536) throw new Error('计划文件过大，请选择客户端导出的 JSON。');
      const data = JSON.parse((await file.text()).replace(/^\uFEFF/,''));
      if (data?.version !== 1) throw new Error('不支持此计划文件版本。');
      let config = portableConfig(data.config);
      if (nativeMode) {
        await loadTaskOrder();
        const checked = await N.call('validate_plan',config);
        if (!checked.ok) throw new Error(checked.error || '计划校验失败');
        config = checked.config;
      }
      if (importButton.disabled || nativeActive()) return;
      state.config = config;
      state.page = 'plan';
      state.taskSettings = null;
      state.advancedOpen = false;
      render();
      main.scrollTop = 0;
      toast('已载入计划，请核对任务和账号范围。尚未保存或启动。');
    } catch (error) {
      toast(error instanceof SyntaxError ? '无法读取计划，请检查 JSON 文件。' : error.message,'warning');
    }
  });

  function loadSavedSettings() {
    if (!nativeMode || state.settingsLoaded) return Promise.resolve();
    if (!settingsLoad) settingsLoad=withTimeout(previewing ? Promise.resolve({ok:true}) : N.call('get_client_settings'),
        3000,'读取保存设置超时。').then(result=>{
      if (!result.ok) throw new Error(result.error || '保存设置暂未读取。');
      if (result.saved) state.config={...D.freshConfig(),...D.clone(result.config),newBondRound:false,escortPriorSettled:false};
      if (result.warning) toast(result.warning,'warning');
      return N.call('get_onboarding').then(guide=>{
        if(!guide?.ok)throw new Error(guide?.error||'新人引导记录未读取');
        state.onboarding=guide;
        if(guide.required)state.tour={index:Math.min(5,guide.steps.length)};
      });
    }).catch(error=>toast(error.message,'warning')).finally(()=>{state.settingsLoaded=true;render();});
    return settingsLoad;
  }
  function saveOffline(config) {
    const plan = portableConfig(config);
    try { localStorage.setItem('hyol-desktop-settings', JSON.stringify(plan)); }
    catch (_) { throw new Error('浏览器无法保存本地设置，请用“导出计划”保留这份配置。'); }
  }

  async function saveSettings() {
    if (state.settingsSaving || (nativeMode && (!N.ready || N.info?.busy || state.nativePending))) return;
    state.settingsSaving=true;render();
    try {
      await loadSavedSettings();await loadTaskOrder();await flushTaskOrder();
      const config=D.clone(state.config);
      if (nativeMode) {
        const result=await withTimeout(N.call('save_client_settings',config),5000,'保存设置超时，请重试。');
        if (!result.ok) throw new Error(result.error || '设置未保存。');
      } else {
        saveOffline(config);
      }
      toast('设置已保存，下次打开会自动恢复。');
    } catch (error) {toast(error.message || String(error),'warning');}
    finally {state.settingsSaving=false;render();}
  }
  function loadTaskOrder() {
    if (!nativeMode) return Promise.resolve();
    if (previewing) return orderLoad=loadSavedSettings();
    if (!orderLoad) {
      const revision=orderRevision;
      orderLoad=loadSavedSettings().then(()=>withTimeout(N.call('get_task_order'),3000,'读取任务顺序超时，请重试。')).then(result=>{
        if(result.ok && orderRevision===revision && (result.saved!==false || !state.config.taskOrder)) state.config.taskOrder=result.order;
        if(result.warning)toast(result.warning,'warning');
        render();
      }).catch(error=>{orderLoad=null;toast(error.message,'warning');throw error;});
    }
    return orderLoad;
  }
  function persistTaskOrder() {
    orderRevision++;
    if (!nativeMode || previewing)return;
    pendingOrder=D.clone(state.config.taskOrder||D.defaultOrders());
    clearTimeout(orderTimer);
    orderTimer=setTimeout(()=>flushTaskOrder().catch(error=>toast(error.message,'warning')),250);
  }
  function flushTaskOrder() {
    clearTimeout(orderTimer);
    if(pendingOrder){
      const order=pendingOrder;pendingOrder=null;
      orderSave=orderSave.catch(()=>{}).then(()=>withTimeout(N.call('save_task_order',order),3000,'保存顺序超时，本轮尚未开始。')).then(result=>{
        if(!result.ok)throw new Error('顺序未保存：'+result.error);
      });
    }
    return orderSave;
  }

  function queueGroup(group, label) {
    const source = catalogs[group], selected = selectionFor(group);
    const codes=D.orderedCatalog(state.config,group,source);
    return `<section class="queue-group"><h3>${label}</h3>${codes.map((code,index)=>{
      const task=source.find(row=>row.code===code),paused=code==='grocery',chosen=!paused&&selected.includes(code),locked=code==='arena_3v3';
      return `<div class="task-order-row queue-row ${chosen?'is-selected':''} ${state.taskSettings===code?'is-focused':''}" data-queue-group="${group}" data-queue-code="${code}"><span class="drag-grip" data-queue-drag draggable="${!locked}" aria-hidden="true">${locked?'▣':'⠿'}</span><label class="queue-select"><input type="checkbox" data-task-group="${group}" data-task-code="${code}" aria-label="选择${esc(task.label)}" ${paused?'disabled':''} ${chosen?'checked':''}><span class="queue-name"><strong>${esc(task.label)}</strong><small>${paused?'购买已暂缓':locked?'固定最后执行':chosen?'已加入本轮':'未选择'}</small></span></label><button class="queue-parameters" data-action="select-task" data-task-code="${code}" aria-label="设置${esc(task.label)}" aria-expanded="${state.taskSettings===code&&state.advancedOpen}">设置</button><div class="queue-arrows"><button class="text-button" data-action="task-up" data-task-group="${group}" data-task-code="${code}" aria-label="上移${esc(task.label)}" ${locked||index===0?'disabled':''}>↑</button><button class="text-button" data-action="task-down" data-task-group="${group}" data-task-code="${code}" aria-label="下移${esc(task.label)}" ${locked||index===codes.length-1||codes[index+1]==='arena_3v3'?'disabled':''}>↓</button></div></div>`;
    }).join('')}</section>`;
  }
  function renderQueue() {
    const { section, scope, teamMode, dailyMode } = state.config;
    let rows = '<p class="queue-hint">在右侧选择本次活动与账号范围。</p>';
    if (section === 'daily') {
      if (dailyMode === 'training_record') rows = '<section class="queue-group"><h3>修行录任务系列</h3><div class="queue-hint">先领取奖励，再连续完成当前账号的可靠目标；必要时核实新解锁目标，直到系列最终灰态。</div></section>';
      else rows = scope === 'current' ? queueGroup('current', '当前账号任务') : queueGroup('solo', '日常任务');
    } else if (section === 'team') {
      rows = teamMode === 'auto' ? queueGroup('team', '组队任务') : queueGroup('pipeline', '已有队伍任务') + queueGroup('solo', '解散后单人任务');
    }
    return `<aside class="task-queue"><div class="queue-heading"><span class="eyebrow">执行队列</span><h2>本轮任务</h2><p>点击名称勾选 · 点击设置查看参数</p></div><div class="queue-scroll">${rows}</div><div class="queue-footer">拖动左侧手柄或使用箭头排序<br>运行中固定顺序</div></aside>`;
  }
  function renderActivityRail(logs) {
    const rail=document.getElementById('activity-rail');if(!rail)return;
    rail.hidden=state.page==='logs'||Boolean(state.tour);
    layout?.classList.toggle('full-logs',state.page==='logs');
    if (rail.hidden) {if(rail.firstChild)rail.replaceChildren();return;}
    if (!rail.firstElementChild) rail.innerHTML=`<div class="activity-heading"><div><span class="eyebrow">运行现场</span><h2>实时日志</h2></div><button class="text-button" data-page="logs">展开</button></div><div class="activity-current"><strong id="live-detail"></strong><span id="live-elapsed" data-live-elapsed></span></div>`;
    document.getElementById('live-detail').textContent=N?.info?.detail||state.snapshot?.detail||'就绪，等待开始';
    renderLogs(rail, logs);
  }

  function taskExecutionDetails(codes) {
    const rules = {
      mail: ['邮件附件', '领取当前角色可领取的邮件附件。', '附件领取结果核实后回村；普通背包已满时保留未领取邮件并提示处理。'],
      escort: ['押镖', '读取本日剩余次数，优先免费SS；免费SS不足时按免费刷新和铜币规则执行。', '逐趟核对币种、金额、免费额度、剩余次数及回村；仅在活动开放时开始。'],
      ranking: ['排位赛', '单人挑战第一位对手，沿用原场和次数记录。', '本号剩余挑战次数归零并回村后结束；未知原场先对账。'],
      survival: ['生存演习', '单人执行可用生存轮次，保留已完成战斗及领奖记录。', '战斗、领奖、剩余轮次和回村分别核实；已领取奖励不重复领取。'],
      quiz: ['忍者测验', '单人执行，题目全部选择第一项；今日次数已用尽时只核实。', '答题或既有完成状态与回村核实后结束。'],
      welfare: ['在线福利', '领取本号当前已解锁、可领取的在线奖励。', '所有当前可领取奖励核实后回村，尚未解锁的时段奖励不提前领取。'],
      grocery: ['杂货屋', '购买功能已暂缓，本版不执行购买。', '商品选择和原购买记录保留，待后续完善实时金额识别后恢复。'],
      group_instance: ['组队副本 · 单人执行', '先识别速刷预设，没有则用主力，都未识别则保持当前阵容；阵容检查后只进入一次副本，单人提示由本号确认。', '逐场核实奖励次数减少，剩余奖励次数归零并回村后结束。'],
      strong_approach: ['强者降临 · 单人执行', '默认识别并使用主力预设，未识别则保持当前阵容；只操作本号，自动战斗后开启并核实二倍速。', '奖励次数归零，或连续确认体力不足后，核实本号结束原因并回村。'],
      wanted: ['通缉任务 · 单人执行', '无需提前组队；确认单人执行后运行本号通缉自动链。', '通缉任务列表连续确认为空并回村后结束；未决自动链继续观察。'],
    };
    return codes.filter(code=>rules[code]).map(code=>{const [title,method,finish]=rules[code];return `<section class="parameter-box task-execution-details" data-task-details="${code}"><h3>${title}</h3><dl class="task-rules"><div><dt>执行方式</dt><dd>${method}</dd></div><div><dt>结束条件</dt><dd>${finish}</dd></div></dl></section>`;}).join('');
  }

  function renderSoloParameters() {
    const config = state.config;
    const selectedCodes=D.selectedSoloTasks(config);
    const codes=D.CURRENT_TASKS.some(row=>row.code===state.taskSettings)?[state.taskSettings]:selectedCodes;
    const currentBond=config.scope==='current'&&codes.includes('bond')?renderBondGoals(true):'';
    const arena = codes.includes('arena') ? `<div class="parameter-box"><h3>竞技场结束条件</h3><p>按实际战令或所选胜场目标结束，奖励条件单独显示。</p>${arenaControls()}</div>` : '';
    const escort = codes.includes('escort') ? `<div class="parameter-box"><h3>押镖续做</h3><p>默认按完整三次执行；已交付过的次数可选择只做剩余次数，并单独核实本次结果。</p><div class="form-row">${selectField('escortRemaining', '执行范围', [[0, '完整三次（默认）'], [2, '仅剩余两次'], [1, '仅剩余一次']])}${config.escortRemaining ? switchField('escortPriorSettled', '确认此前已消耗的押镖均已交付结束') : ''}</div><p>续做仅限当前账号、只勾选押镖，并关闭最后托管；次数和免费额度仍需现场核实。</p></div>` : '';
    const fixed = [
      codes.includes('daruma') ? '达摩：连续确认奖励次数为 0 并回村后才记完成。' : '',
      codes.includes('weekend') ? '周末任务：拼图三个难度与达摩；未开放时跳过且不计完成。' : '',
      codes.includes('treasure') ? '挖宝：每号固定 5 分钟，只使用已有地图，到时暂停并回村。' : '',
    ].filter(Boolean);
    return `<details class="advanced-panel" data-advanced ${state.advancedOpen ? 'open' : ''}><summary><span>任务参数与收尾 <span class="advanced-summary">· ${codes.length===1?esc(D.taskLabel(codes[0])):`${codes.length}项任务`} · ${config.finalManaged ? '最后托管开启' : '最后托管关闭'}</span></span></summary><div class="advanced-content">
      ${taskExecutionDetails(codes)}${arena}${codes.includes('grocery')?groceryControls():''}${escort}${currentBond}${fixed.length ? `<div class="fixed-rule">${icon('info')}<div>${fixed.map((line) => `<div>${line}</div>`).join('')}</div></div>` : ''}
      ${commonControls()}
    </div></details>`;
  }

  function arenaControls() {
    const config = state.config;
    return `<div class="form-row"><div class="radio-group">
      ${radioOption('arenaTargetMode', 'tickets', '战令归零（默认）')}
      ${radioOption('arenaTargetMode', 'wins', '指定胜场（辅助）')}
    </div><label class="field field-inline"><span>目标胜场</span><input type="number" min="1" max="10" value="${config.arenaWins}" data-config="arenaWins" ${config.arenaTargetMode !== 'wins' ? 'disabled' : ''}></label></div>${arenaSkillControls()}`;
  }

  function arenaSkillControls() {
    return `${switchField('arenaSecondSkill', '竞技场开场使用第二技能（默认关闭）')}<p class="muted">自动战斗照常开启；第二技能开启后每场只发送一次。</p>`;
  }

  const groceryItems=[['practice_potion','修行药水'],['secret_pages','秘卷残页'],['myoboku_harvest','妙木山的收获'],['myoboku_training','妙木山的训练'],['myoboku_orb','妙木山的灵球'],['cultivation_ticket','修炼券'],['mantra_elixir','真言合剂']];
  function groceryControls() {
    return `<section class="parameter-box grocery-settings"><h3>杂货屋 · 已暂缓</h3><p>购买功能暂不启用，商品金额以游戏实时显示为准。</p><div class="task-grid grocery-item-grid">${groceryItems.map(([code,label])=>`<label class="task-card"><input type="checkbox" data-grocery-item="${code}" disabled ${(state.config.groceryItems||[]).includes(code)?'checked':''}><span><strong>${label}</strong><small>原选择保留 · 本版不购买</small></span></label>`).join('')}</div><p>原交易凭据保留，不自动重试未决购买。</p></section>`;
  }

  const tourSteps=[['accounts','账号范围'],['tasks','任务选择与顺序'],['parameters','任务参数'],['team','组队与独立任务'],['grocery','杂货屋购买设置'],['finish','收尾、保存与日志']];
  function openOnboarding() {
    if(nativeMode&&N.info?.busy){toast('当前任务结束后可查看新人引导。','warning');return;}
    closeDialog();state.page='plan';state.advancedOpen=true;
    state.tour={index:state.onboarding?.required?Math.min(5,state.onboarding.steps?.length||0):0};
    render();main.scrollTop=0;
  }
  function renderTour() {
    const step=state.tour.index,original=state.config;
    let body='';
    try {
      // Route the actual settings components without changing saved mode/scope.
      state.config={...original,section:'daily',dailyMode:'manual'};
      if(step===0)body=`<h3>先确认操作哪些账号</h3><div class="choice-grid">${scopeChoice('current','当前账号','只操作当前游戏窗口','user')}${scopeChoice('multi','多个账号','从标签1开始，最多六个标签','users')}</div>${state.config.scope==='multi'?renderAccountCount():'<p>当前账号模式只操作当前标签。选择多个账号后可设置标签数量。</p>'}<p>标签按游戏浏览器从左到右的位置识别。正式开始时核实账号；检查并回村本身不启动日常任务。</p>`;
      if(step===1)body=`<p>勾选加入本轮，上下箭头或拖拽调整顺序。组队副本、强者位于竞技场前，默认不选。</p>${queueGroup('current', '任务队列')}${taskTools('current')}`;
      if(step===2){
        state.advancedOpen=true;
        body=`<p>点击任务名称查看参数；查看不代表勾选执行。</p><div class="tour-task-tabs">${D.SOLO_TASKS.filter(t=>t.code!=='grocery').map(t=>`<button class="button button-secondary button-small" data-action="select-task" data-task-code="${t.code}">${t.label}</button>`).join('')}</div>${renderSoloParameters()}`;
      }
      if(step===3){state.config={...original,section:'team'};body=renderTeam();state.config={...original,section:'independent'};body+=renderIndependent();}
      if(step===4)body=groceryControls();
      if(step===5)body=commonControls()+`<h3>保存后再开始</h3><p>请核对阵容和最后托管开关。点击下方“保存并完成引导”只保存设置；任务由你随后点击开始。</p><p>运行中可点击停止或按 F12，等待操作结束后关闭。运行时间会在任务结束后停止增加。</p><h3>桌面中文日志</h3><p>完整记录自动保存到桌面“火影OL日志”，按日期和运行批次整理。运行日志页可直接打开目录或导出筛选结果。</p>`;
    } finally {state.config=original;}
    return `<section class="card onboarding-card"><div class="tour-heading"><span class="eyebrow">首次设置导览 · ${step+1} / 6</span><h2>${tourSteps[step][1]}</h2><p>先看完各组设置，再开始运行。不会自动选择任务或商品。</p><div class="tour-progress">${tourSteps.map((s,i)=>`<span class="${i<=step?'is-viewed':''}">${i+1}. ${s[1]}</span>`).join('')}</div></div><div class="card-body">${body}</div><div class="tour-actions"><button class="button button-secondary" data-action="tour-back" ${step===0||state.tour.busy?'disabled':''}>上一组</button><button class="button button-primary" data-action="tour-next" ${state.tour.busy?'disabled':''}>${state.tour.busy?'正在保存…':step===5?'保存并完成引导':'已查看，下一组'}</button></div></section>`;
  }
  async function advanceTour() {
    if(!state.tour||state.tour.busy)return;
    const step=state.tour.index;state.tour.busy=true;render();
    try {
      if(nativeMode){const row=await N.call('acknowledge_onboarding',tourSteps[step][0]);if(!row?.ok)throw new Error(row?.error||'引导进度未保存');state.onboarding=row;}
      if(step===5){
        if(nativeMode){const row=await N.call('complete_onboarding',D.clone(state.config));if(!row?.ok)throw new Error(row?.error||'设置未保存');state.onboarding=row;}
        else {saveOffline(state.config);state.onboarding={required:false,steps:tourSteps.map(s=>s[0])};}
        state.tour=null;toast('设置已保存，可以核对执行清单后开始。');
      } else state.tour={index:step+1};
    }catch(error){toast(error.message,'warning');if(state.tour)state.tour.busy=false;}
    render();main.scrollTop=0;
  }

  function radioOption(key, value, label) {
    return `<label class="radio-option"><input type="radio" name="${key}" value="${value}" data-config="${key}" ${state.config[key] === value ? 'checked' : ''}><span>${label}</span></label>`;
  }

  function commonControls() {
    const config = state.config;
    const current = config.section === 'daily' && config.scope === 'current' && config.dailyMode !== 'training_record';
    const activityPreset = current && config.currentTeamTasks.some(code => ['group_instance', 'strong_approach'].includes(code));
    const keepTeam = current && config.currentTeamTasks.some(keepsTeam);
    const locked=config.section==='team'&&config.teamMode==='pipeline'&&config.pipelineTasks.includes('arena_3v3');
    const training=config.dailyMode==='training_record'&&config.section==='daily'||config.section==='independent'&&config.independent==='training_record'||config.section==='daily'&&config.tasks.includes('training_record');
    const trainingControls=training?`<div class="parameter-box"><h3>修行录竞技场结束条件</h3>${selectField('trainingArenaStopPolicy', '', [['auto','按执行日自动选择（周日完成最终目标，其余日战令用完）'],['final_goal','完成任务系列最终目标'],['tickets','本号战令用完']])}<p>手动选择优先；其余修行录目标仍执行到最终灰态。</p></div>`:'';
    return `${trainingControls}${training?arenaSkillControls():''}<div class="parameter-box"><h3>阵容与最后收尾</h3><p>完成判定仍须包含任务、领奖与回村证据；托管不替代这些判定。</p>${activityPreset?'<p>组队副本依次选择速刷、主力；强者优先主力，未识别则保持当前。下方阵容选项用于其他任务。</p>':''}<div class="form-row">${selectField('formation', activityPreset ? '其他任务阵容' : '阵容', [['keep', '保持不变（默认）'], ['main', '主力阵容'], ['fast', '速刷阵容']], locked)}${switchField('finalManaged', keepTeam ? '当前账号组队活动结束保留队伍' : '最后进入托管（默认开启）', keepTeam)}</div></div>`;
  }

  function renderTeam() {
    const config = state.config;
    return `<section class="card">${cardHeader('01', '组队方式', '选择已有队伍或自动建队，再安排活动与收尾。')}
      <div class="card-body"><div class="team-mode-tabs"><button class="team-mode-tab ${config.teamMode === 'auto' ? 'is-active' : ''}" data-team-mode="auto">自动建队</button><button class="team-mode-tab ${config.teamMode === 'pipeline' ? 'is-active' : ''}" data-team-mode="pipeline">已有队伍 → 单人</button></div>
      ${config.teamMode === 'auto' ? renderLegacyTeam() : renderPipelineTeam()}</div></section>`;
  }

  function renderLegacyTeam() {
    const config = state.config;
    return `${phaseFlow(['先组建并核实队伍', '只关联已识别的队长与成员，不邀请未知角色'], ['再完成活动与收尾', '核实奖励、解散、回村及所选托管'])}
      <div class="form-row">${selectField('leader', '队长标签', slotLabels)}${switchField('friendShortcut', '按好友列表邀请两名队员')}</div>
      <div class="form-row" style="margin-top:15px"><div class="field"><span>队员标签（1 或 2 名，不能与队长重复）</span><div class="member-picker">${accountSlots.map((slot) => `<button class="member-chip" data-action="toggle-member" data-slot="${slot}" aria-pressed="${config.members.includes(slot)}" ${config.friendShortcut || config.leader === slot ? 'disabled' : ''}>标签 ${slot}</button>`).join('')}</div></div></div>
      ${config.friendShortcut ? `<div class="inline-note">${icon('info')}<span>好友快捷方式由画面确定两名队员，手动队员选择暂不生效；RunRequest 仍保留原控件值。</span></div>` : ''}
      <div class="divider"></div><div class="card-header" style="padding:0"><div><h2>组队活动</h2><p>默认选择副本、通缉与强者；其他活动按需展开选择。</p></div><div class="card-tools">${taskTools('team')}</div></div>
      <div style="margin-top:14px">${renderTaskGrid('team')}</div>
      <details class="advanced-panel" data-advanced ${state.advancedOpen ? 'open' : ''}><summary><span>阵容与收尾 <span class="advanced-summary">· 高级设置</span></span></summary><div class="advanced-content">${commonControls()}</div></details>`;
  }

  function renderPipelineTeam() {
    const config = state.config;
    const trio = config.pipelineTasks.includes('arena_3v3');
    return `${phaseFlow(['阶段 1 · 已核实队伍', trio ? '保留已有三人队；先做其他活动，3v3固定最后' : '已有队伍依次执行；二人队可继续羁绊'], ['阶段 2 · 解散后单人', trio ? '3v3退出后核实解散，再执行所选日常' : '组队任务结束并确认解散后，再执行所选日常'])}
      ${trio ? renderTrioFields() : ''}<div class="parameter-box"><div class="form-row">${switchField('pipelineAuto', '自动发现当前队伍')}<button class="button button-secondary button-small" data-action="detect-leaders">${icon('eye')}查看当前队长</button></div>
      <div class="form-row" style="margin-top:13px">${[0, 1, 2].map((index) => `<label class="field"><span>第 ${index + 1} 队队长${index > 0 ? '（可不选）' : ''}</span><select data-pipeline-leader="${index}" ${config.pipelineAuto ? 'disabled' : ''}>${index > 0 ? `<option value="" ${!config.pipelineLeaders[index] ? 'selected' : ''}>不选</option>` : ''}${options(slotLabels, config.pipelineLeaders[index])}</select></label>`).join('')}</div>
      <div class="inline-note">${icon('info')}<span>${state.detectedLeaders || '只读识别最多六个标签；队长推进任务，战斗逐号确认全队自动；羁绊不检查倍速。'}</span></div>${switchField('preformedDuos', '已组好二人队，保留当前队伍直接执行', false, 'style="margin-top:12px"')}
      ${config.preformedDuos ? `<div class="form-row" style="margin-top:12px">${(config.pipelineAuto ? [1,3,5] : config.pipelineLeaders.filter(Boolean)).map(leader => `<label class="field"><span>队长标签 ${leader} 的队员</span><select data-preformed-member="${leader}"><option value="">${'请选择'}</option>${options(slotLabels.filter(([slot]) => slot !== leader), config.preformedPairs.find(pair => pair[0] === leader)?.[1])}</select></label>`).join('')}</div>` : ''}</div>
      <div class="divider"></div><div class="card-header" style="padding:0"><div><h2>多人阶段任务</h2><p>副本、强者优先；通缉错峰时每120秒检查，其他队完成即恢复。</p></div><div class="card-tools">${taskTools('pipeline')}</div></div>
      <div style="margin:14px 0 20px">${renderTaskGrid('pipeline')}</div>
      ${config.pipelineTasks.includes('bond') ? renderBondGoals() : ''}
      <div class="card-header" style="padding:0"><div><h2>解散后执行的单人任务</h2><p>可全部取消，只运行多人任务及所选羁绊；最后托管可单独关闭。</p></div><div class="card-tools">${taskTools('solo')}</div></div>
      <div style="margin-top:14px">${renderTaskGrid('solo')}</div>
      ${renderSoloParameters()}`;
  }

  function renderTrioFields() {
    const trio=state.config.preformedTrio||[1,2,3];
    return `<div class="parameter-box"><h3>已有三人队 · 限时竞技场3v3</h3><p>先做完其他组队任务，再打3v3；三人奖励全部领取后退出，确认解散再做单人。已在3v3准备页会保留当前页面。</p><div class="trio-fields">${['队长标签','队员一标签','队员二标签'].map((label,i)=>`<label class="field"><span>${label}</span><select data-trio-index="${i}">${options(slotLabels, trio[i])}</select></label>`).join('')}</div><div class="inline-note">目标：每人六项任务奖励＋三个进度宝箱；保持当前阵容。</div></div>`;
  }

  function renderBondGoals(current = false) {
    const config = state.config;
    const [key, label, min, max] = config.bondTargetMode === 'kills'
      ? ['bondKillTarget', current ? '领取目标人数档' : '领取至此人数档（打满为160）', 0, 999]
      : config.bondTargetMode === 'score'
        ? ['bondScoreTarget', current ? '结束积分上限' : '积分降至此值及以下', 0, 99999]
        : ['bondCount', current ? '本次场数' : '场数', 1, 99];
    const fields = `<div class="form-row">${selectField('bondTargetMode', current ? '结束条件' : '默认结束条件', bondModes)}<label class="field"><span>${label}</span><input type="number" min="${min}" max="${max}" value="${config[key]}" data-config="${key}"></label></div>`;
    if (current) return `<div class="parameter-box"><h3>本号羁绊结束条件</h3><p>使用已有队伍，只操作当前账号；完成后保留队伍及准备页。</p>${fields}</div>`;
    const leaders = config.preformedPairs.length ? config.preformedPairs.map(pair=>pair[0]) : config.preformedDuos ? [1,3,5] : (config.pipelineAuto ? accountSlots : config.pipelineLeaders.filter(Boolean));
    return `<div class="parameter-box"><h3>羁绊结束条件</h3><p>仅检查队长并连续匹配，队长达标后集中领取击杀宝箱；最终含160人档领取完成。可给弱队单独设置掉分目标。</p>
      ${fields}
      ${leaders.map((leader) => { const row = config.bondTeamGoals.find(item => item[0] === leader); const member = config.preformedPairs.find(pair=>pair[0]===leader)?.[1] || leader+1; return `<div class="form-row" style="margin-top:12px"><label class="field"><span>${config.preformedDuos ? `标签 ${leader}+${member}` : `队长标签 ${leader}`} · 单队目标</span><select data-bond-team-mode="${leader}"><option value="inherit" ${!row ? 'selected' : ''}>沿用默认</option>${options(bondModes, row?.[1])}</select></label><label class="field"><span>${row?.[1] === 'score' ? '积分降至此值及以下' : row?.[1] === 'kills' ? '领取档位（0 = 160人档）' : '目标数值'}</span><input type="number" min="${row?.[1] === 'battles' ? 1 : 0}" max="${({battles:99,kills:999,score:99999})[row?.[1]] || 99999}" value="${row?.[2] ?? ''}" data-bond-team-target="${leader}" ${row ? '' : 'disabled'}></label></div>`; }).join('')}</div>`;
  }

  function renderIndependent() {
    const config = state.config;
    return `<section class="card">${cardHeader('01', '选择独立任务', '仅支持当前一个游戏窗口；每次只运行一种任务，不切换其他账号。')}
      <div class="card-body"><div class="independent-grid">${D.INDEPENDENT_TASKS.map((task) => `<button class="independent-card ${config.independent === task.code ? 'is-active' : ''}" data-independent="${task.code}" aria-pressed="${config.independent === task.code}">${icon(task.icon)}<strong>${task.label}</strong><small>${task.description}</small></button>`).join('')}</div></div></section>
      <section class="card">${cardHeader('02', `${D.taskLabel(config.independent)}设置`, '只显示当前任务实际支持的参数；按当前任务设置执行目标与收尾。')}<div class="card-body">${renderIndependentSettings()}</div></section>`;
  }

  function renderIndependentSettings() {
    const { independent } = state.config;
    if (independent === 'bond') {
      return `<div class="parameter-box"><h3>羁绊目标</h3><p>请先手动进入羁绊准备页，再启动脚本。</p><div class="form-row">${selectField('bondStopMode', '结束条件', [['endless', '一直打'], ['battles', '打5次'], ['wins', '5场胜利']])}${switchField('newBondRound', '开始新一轮羁绊')}</div></div>
      <div class="fixed-rule" style="margin-top:10px">${icon('shield')}<div>仅当前一个窗口：匹配 → 检查自动 → 等待结束 → 下一场。打5次按胜负都计数；5场胜利只累计确认的胜利。一直打需手动停止或按F12。达到目标后保留队伍和准备页；不自动进入活动，不领取宝箱，不回村或托管。中断后继续原轮次，未决场次不重复匹配。</div></div>`;
    }
    const footer = `<div style="margin-top:10px">${commonControls()}</div>`;
    if (independent === 'arena') return `<div class="parameter-box"><h3>结束条件与阵容</h3><p>按实际战令或所选胜场目标结束，奖励条件单独显示。</p>${arenaControls()}</div>${footer}`;
    const settings = {
      puzzle: ['weekend', '仅当前窗口。使用原拼图程序，按账号完成简单、普通和困难。活动日05:00刷新；已领取项只复核，未知开始或领奖保留断点。'],
      training_record: ['logs', '仅当前窗口。先领取已达成奖励，再连续完成本号可靠目标；仅在必要解锁边界复核，直到任务系列最终灰态。领奖结果不明时暂停该账号排任务。'],
      weekend: ['weekend', '拼图三个难度与达摩依次核实；活动未开放时不执行，也不计完成。'],
      treasure: ['treasure', '只使用已有地图，每账号独立计时 5 分钟；加载时只等待，到时核实暂停与回村。'],
    };
    const [symbol, message] = Object.prototype.hasOwnProperty.call(settings, independent) ? settings[independent] : settings.treasure;
    const single = independent === 'puzzle' || independent === 'training_record';
    return `<div class="fixed-rule" ${single ? 'style="margin-top:10px"' : ''}>${icon(symbol)}<div>${message}${single ? '' : '<br>实际购买始终禁用，识别阈值与断点规则不在新界面中修改。'}</div></div>${footer}`;
  }

  function renderSummary(plan) {
    const config = state.config;
    const error = D.validate(config);
    const status = state.snapshot?.status || 'idle';
    const baseFormation = { keep: '保持不变', main: '主力阵容', fast: '速刷阵容' }[config.formation];
    const specialFormation=plan.request.mode==='solo'&&plan.request.tasks?.some(code=>['group_instance','strong_approach'].includes(code));
    const formation=specialFormation?'按活动优先级；其他'+baseFormation:baseFormation;
    let index = 0;
    const phases = plan.phases.map((phase) => `<div class="summary-phase"><div class="summary-phase-label">${esc(phase.label)}</div>${phase.tasks.length ? phase.tasks.map((code) => {
      index += 1;
      return `<div class="summary-task"><span class="summary-index">${index}</span><div><strong>${D.taskLabel(code)}</strong><small>${esc(D.detailFor(code, config))}</small></div></div>`;
    }).join('') : '<div class="summary-empty">尚未选择任务</div>'}</div>`).join('');
    return `<aside class="card summary-card"><div class="summary-head"><h2>执行清单</h2>${statusBadge(status === 'not_open' ? 'skipped' : status === 'complete' ? 'done' : status === 'running' ? 'running' : status === 'pending' ? 'pending' : 'new', runMeta(status).label)}</div><div class="summary-content"><div class="summary-scope"><strong>${esc(plan.title)}</strong><span>${nativeMode?'开始时核实当前游戏窗口与账号，只执行本轮选择。':'开始前只创建演示请求；正式版将在运行时再核实账号与画面。'}</span></div><div class="summary-phases">${phases}</div><div class="summary-settings"><div class="summary-setting"><span>阵容</span><strong>${config.section === 'independent' && config.independent === 'bond' ? '不适用' : formation}</strong></div><div class="summary-setting"><span>最后托管</span><strong>${config.section === 'independent' && config.independent === 'bond' ? '不执行，保留羁绊准备页' : plan.request.final_managed ? '开启（默认）' : '关闭'}</strong></div><div class="summary-setting"><span>杂货屋</span><strong>购买已暂缓</strong></div></div><div class="safety-note">${icon('shield')}<span>${error ? `配置待修正：${esc(error)}` : nativeMode ? '完成须核实任务、领奖与回村证据；托管不替代这些判定。' : '完成必须有任务、领奖与回村证据。F12、识别阈值、INI 与断点格式仍由原运行层负责。'}</span></div><button class="button button-secondary button-small" style="width:100%;margin-top:13px" data-action="show-request">${icon('code')}${nativeMode?'查看任务参数':'查看演示 RunRequest'}</button></div></aside>`;
  }

  function renderProgress(summary) {
    const snapshot = state.snapshot;
    if (!snapshot) {
      return `<section class="card empty-state"><span class="empty-state-icon">${icon('progress')}</span><h2>尚未开始本轮</h2><p>先在任务计划中确认账号范围与执行清单。开始后，这里只显示新运行的核实记录，不带入上一轮进度。</p><button class="button button-primary" data-page="plan">${icon('plan')}前往任务计划</button></section>`;
    }
    const meta = runMeta(snapshot.status);
    renderAccountRows(summary.categories);
    const { counts, current } = summary;
    const subtitle = current ? `当前关注：${current.account.label} · ${D.taskLabel(current.code)}` : snapshot.status === 'complete' ? '任务、回村与最后托管均已核实' : '没有正在执行的任务';
    return `<section class="card run-hero"><div class="run-heading"><span class="run-hero-icon tone-${meta.tone}">${icon(snapshot.status === 'complete' ? 'check' : snapshot.status === 'running' ? 'clock' : 'alert')}</span><div><h2>${meta.title}</h2><p>${esc(subtitle)}<br><span class="mono">${esc(snapshot.runId)}</span> · 开始于 ${esc(snapshot.startedAt)}</p></div></div><div class="run-metrics"><div class="run-metric success"><strong>${counts.done}</strong><span>已核实完成</span></div><div class="run-metric"><strong>${counts.running}</strong><span>执行中</span></div><div class="run-metric ${counts.offline ? 'danger' : 'warning'}"><strong>${counts.attention}</strong><span>待处理 / 跳过</span></div><div class="run-metric"><strong>${counts.new}</strong><span>尚未执行</span></div></div></section>
      ${renderProgressNotice(summary)}
      <section class="card progress-card"><div class="progress-toolbar"><div><h2>账号与任务明细</h2><p>${nativeMode?'点击任务单元格查看次数、未决动作、回村与图片证据。':'点击任务单元格查看次数、未决动作、回村与演示证据。'}</p></div><div class="toolbar-actions"><select id="account-filter" aria-label="筛选账号"><option value="all" ${state.accountFilter === 'all' ? 'selected' : ''}>全部账号</option><option value="attention" ${state.accountFilter === 'attention' ? 'selected' : ''}>需要关注</option><option value="running" ${state.accountFilter === 'running' ? 'selected' : ''}>执行中</option><option value="done" ${state.accountFilter === 'done' ? 'selected' : ''}>已完成</option><option value="offline" ${state.accountFilter === 'offline' ? 'selected' : ''}>掉线</option></select><button class="button button-secondary button-small" data-action="refresh-progress">${icon('refresh')}刷新</button></div></div>
      <div class="table-wrap"><table class="progress-table"><thead><tr><th>账号 / 标签</th><th>账号状态 / 当前任务</th>${snapshot.taskCodes.map((code) => `<th>${D.taskLabel(code)}</th>`).join('')}</tr></thead><tbody></tbody></table></div><div class="progress-footer"><span>最近核实：${esc(snapshot.updatedAt || '暂无记录')}${snapshot.warning ? ' · 当前为上次有效快照' : ''}</span><span class="current-only">${icon('shield')}只读浏览 · 仅本轮 · 查看不点击游戏</span></div></section>${renderTrainingGoals()}`;
  }

  function trainingPlanText(rec) {
    const plan = rec.daily_plan;
    if (rec.rewards_complete === false || plan?.rewards_complete === false) return '先领取并核实全部可领奖励，随后计算本号日常';
    if (!plan) return '等待领奖后重新识别本号日常';
    const statuses = { ready: '待执行', running: '执行中', waiting: '等待结算，其他账号继续', satisfied: '本次目标已满足', operation_complete: '完整步骤已完成，数量待复扫', exhausted: '可用次数已用完', checked: '本次已处理', pending: '待核实', deferred: '保留待续', not_open: '今日未开放' };
    return plan.tasks.length ? plan.tasks.map(item => {
      const job = rec.active_job?.task === item.task ? rec.active_job : item;
      const units = {count:'次', wins:'胜', points:'积分', layers:'层', claims:'项'};
      const needed = Object.entries(job.deficits || {}).map(([unit,n]) => {
        const verified = unit === job.unit && Number.isInteger(job.settled) ? job.settled : 0;
        return `${Math.max(0,n-verified)}${units[unit] || ''}`;
      }).join('、');
      const quotaLabel = item.task === 'arena' ? '剩余战令' : job.quota_unit === 'current_grade_challenges' ? `${job.grade || '当前难度'}剩余挑战` : '剩余可用';
      const quota = job.available == null ? '可用数量待核实' : `${quotaLabel} ${job.available_lower_bound ? '至少' : ''}${job.available}${item.task === 'arena' ? '个' : '次'}`;
      const settled = job.settled == null ? '' : ` · 本次已核实 ${job.settled}${units[job.unit] || '次'}`;
      const policy = job.date_policy?.label ? ` · ${job.date_policy.label}` : '';
      return `${D.taskLabel(item.task)}${needed ? ` · 还需 ${needed}` : ''} · ${quota}${settled}${policy}（${statuses[job.status] || '待核实'}）${job.stop_reason ? ` · ${readable(job.stop_reason)}` : ''}`;
    }).join('；') : '当前无需新增可执行日常';
  }

  function renderTrainingGoals() {
    if (!state.snapshot?.taskCodes.includes('training_record')) return '';
    const rows = state.snapshot.accounts.flatMap(account => {
      const rec = account.tasks.training_record || {};
      const goals = rec.latest?.rows || rec.after?.rows || rec.before?.rows || [];
      const planRow = `<tr data-training-plan="${esc(account.slot)}"><td>${esc(account.label)}</td><td colspan="3"><strong>本号日常：</strong>${esc(trainingPlanText(rec))}</td></tr>`;
      if (!goals.length) return [planRow, `<tr><td>${esc(account.label)}</td><td colspan="3">${esc(readable(rec.last_error || '等待扫描该账号的修行录'))}</td></tr>`];
      return [planRow, ...goals.map(goal => `<tr><td>${esc(account.label)}</td><td>${esc(goal.description)}</td><td>${goal.progress_known ? `${esc(goal.current)} / ${esc(goal.target)}` : '计数待核实'}</td><td>${goal.series_state==='terminal_claimed'&&goal.terminal_gray_verified===true&&goal.terminal_samples?.length>=2 ? '系列已完成' : goal.tier_claimed||goal.completed ? '当前档已领取，后续待核实' : goal.claimable ? esc(readable(goal.reason || '目标已达成，奖励待领取')) : esc(readable(rec.errors?.[goal.task] || goal.reason || (goal.task ? '待执行对应任务' : '待处理')))}</td></tr>`)];
    });
    return `<section class="card training-goals"><div class="card-header"><div><h2>修行录目标清单</h2><p>先领完奖励，再连续执行可靠目标；只有最终灰态双帧核实才标记系列完成。</p></div></div><div class="table-wrap"><table class="progress-table"><thead><tr><th>账号</th><th>目标</th><th>进度</th><th>处理结果</th></tr></thead><tbody>${rows.join('')}</tbody></table></div></section>`;
  }

  function renderProgressNotice({ first, offline }) {
    const { status, warning, day } = state.snapshot;
    const notice = (symbol, title, text, tone = '', button = '') =>
      `<div class="attention-banner${tone ? ` ${tone}` : ''}">${icon(symbol)}<div><strong>${esc(title)}</strong><p>${esc(text)}</p></div>${button}</div>`;
    if (warning) return notice('alert', '进度刷新失败，已保留上次核实快照', `${warning} 空数据或读取故障不会被解释为任务完成，任务入口不受影响。`,
      'danger', '<button class="button button-secondary button-small" data-action="refresh-progress">重试刷新</button>');
    if (status === 'not_open') return notice('weekend', '活动未开放 · 未执行且不计完成', `执行日 ${day}：所选周末活动当前不在开放时间。保留请求与原因，不用“跳过”冒充完成。`);
    if (status === 'pending') {
      const { account, code } = first.pending || {};
      const button = account ? `<button class="button button-secondary button-small" data-action="open-detail" data-account="${account.slot}" data-task="${code}">查看原因</button>` : '';
      return notice('alert', account ? `${account.label} · ${D.taskLabel(code)}待核实` : '本轮有待处理项', account?.tasks[code].last_error || '任务、领奖或回村证据尚未齐全。', '', button);
    }
    if (offline) return notice('alert', `${offline.label} 掉线，本轮已跳过`, '该账号未记为完成；其他已核实账号继续。重新核实窗口前不会盲目执行内容操作。', 'danger');
    if (status === 'stopping') return notice('stop', '停止中 · 正在结束本轮', '已发出停止请求并保留断点；等待当前交接结束，不开始新的任务动作。');
    if (status === 'stopped') return notice('info', '本轮已停止，未核实内容保留', '原执行中任务已转为待核实；再次开始会根据当前选择与画面创建新运行，不提供旧批次切换。', 'info');
    return '';
  }

  const accountBody = document.createElement('tbody');
  let lastRows = [];
  function renderAccountRows(categories) {
    const snapshot = state.snapshot;
    const accounts = snapshot.accounts.filter((account) => {
      const category = categories.get(account);
      if (state.accountFilter === 'all') return true;
      if (state.accountFilter === 'attention') return ['attention', 'offline'].includes(category);
      return category === state.accountFilter;
    });
    const rows = !accounts.length ? [`<tr><td colspan="${snapshot.taskCodes.length + 2}"><div class="log-empty">没有符合当前筛选的账号。<button class="text-button" data-action="clear-account-filter">清除筛选</button></div></td></tr>`] : accounts.map((account) => {
      const current = snapshot.status === 'not_open' ? '—' : D.currentTask(account, snapshot.taskCodes);
      const offline = categories.get(account) === 'offline';
      return `<tr><td><div class="account-name"><span class="account-avatar">${account.slot}</span><div><strong>${account.label}</strong><small title="${esc(account.identity)}">${esc(account.identity)}</small></div></div></td><td><span class="health-text ${offline ? 'offline' : ''}">${offline ? '掉线' : account.health}</span><small class="muted" style="display:block;margin-top:4px;font-size:9px">${esc(current)}</small></td>${snapshot.taskCodes.map((code) => {
        const rec = account.tasks[code];
        const label = rec.outcome_label || (snapshot.status === 'not_open' && rec.status === 'skipped' ? '活动未开放' : '');
        const hint = rec.status === 'done' ? '查看核实记录' : rec.status === 'pending' ? '查看待处理原因' : rec.status === 'offline' ? '本轮已跳过' : rec.status === 'running' ? '结果核实中' : rec.status === 'skipped' ? '未执行' : '等待执行';
        return `<td><button class="task-cell" data-action="open-detail" data-account="${account.slot}" data-task="${code}" aria-label="${esc(`${account.label} ${D.taskLabel(code)} ${D.STATUS[rec.status]?.label || rec.status}`)}">${statusBadge(rec.status, label)}<small>${esc(rec.daily_observation?.label||hint)}</small></button></td>`;
      }).join('')}</tr>`;
    });
    if (rows.length !== lastRows.length) accountBody.innerHTML = rows.join('');
    else rows.forEach((html, i) => {
      if (html !== lastRows[i]) accountBody.rows[i].outerHTML = html;
    });
    lastRows = rows;
  }

  const nativeLogs = rows => rows.filter(row => (row.id || 0) > state.logClearedId);
  function allLogs() {
    return state.snapshot?.logs || nativeLogs(N?.info?.logs || []);
  }
  function readable(value,fallback='状态待核实，请查看诊断记录。') {
    if(!value)return '';
    const text=String(value).replace(/(?:SafetyError|PendingError|RuntimeError|ValueError|TypeError):\s*/g,'');
    const labels={ready:'检查通过',pending:'待核实',running:'执行中',done:'已完成',new:'未执行',offline:'已掉线',stopped:'已停止',complete:'已完成',unknown:'尚未确认',idle:'就绪'};
    if(labels[text])return labels[text];
    return /[\u3400-\u9fff]/.test(text)&&!/[A-Za-z_]{3,}/.test(text.replace(/OpenCV|YOLO|QQ|F12|VIP/g,''))?text:fallback;
  }
  const logLevels = { info:'信息', success:'已确认', warning:'注意', error:'异常', debug:'诊断' };
  function logLine(entry) {
    const level=logLevels[entry.level]||'信息';
    const repeated=entry.repeat>1?`（累计${entry.repeat}次，首次${entry.first_time||entry.time}）`:'';
    return `${entry.time} ${level} ${entry.account} ${entry.task_label||''} ${entry.message}${repeated}${entry.suggestion?' '+entry.suggestion:''}${state.logLevel==='debug'?'\n原始诊断：'+(entry.diagnostic||entry.event):''}`;
  }
  const logCard=document.createElement('section');
  logCard.className='card logs-card';
  logCard.innerHTML=`<div class="logs-toolbar"><input id="log-search" type="search" placeholder="搜索事件、账号或日志内容" aria-label="搜索日志"><select id="log-level" aria-label="日志级别"><option value="all">全部级别</option>${['debug','info','success','warning','error'].map(k=>`<option value="${k}">${k==='debug'?'调试原始事件':logLevels[k]}</option>`).join('')}</select><select id="log-account" aria-label="日志账号"></select><select id="log-task" aria-label="日志任务"></select><span class="toolbar-spacer"></span><button class="text-button" data-action="copy-logs">复制</button><button class="button button-secondary button-small" data-action="export-logs">${icon('download')}导出当前日志</button><button class="button button-ghost button-small" data-action="clear-logs">${icon('trash')}清空显示</button></div><div class="logs-subbar"><span id="log-count"></span><div><label class="switch-label"><input id="auto-scroll" type="checkbox">新日志自动到底部</label><button class="text-button" data-action="open-log-directory">${icon('folder')}打开日志目录</button></div></div><div class="table-wrap"><div class="log-stream"></div></div>`;
  const logStream=logCard.querySelector('.log-stream');
  function renderLogs(parent, logs) {
    if (logCard.parentElement!==parent) {
      if (parent===main) main.replaceChildren(logCard);
      else parent.append(logCard);
    }
    const input = document.getElementById('log-search');
    if (input.value!==state.logSearch) input.value=state.logSearch;
    document.getElementById('log-level').value=state.logLevel;
    document.getElementById('auto-scroll').checked=state.autoScroll;
    function logOptions(id, title, choices, current, label) {
      const field = document.getElementById(id);
      const key = JSON.stringify(choices);
      if (field.dataset.options!==key) {
        field.replaceChildren(new Option(title,'all'),...choices.map(x=>new Option(label(x),x)));
        field.dataset.options=key;
      }
      field.value=choices.includes(current)?current:'all';
    }
    logOptions('log-account','全部账号',[...new Set(logs.map(e=>e.account))],state.logAccount,x=>x);
    logOptions('log-task','全部任务',[...new Set(logs.map(e=>e.task).filter(Boolean))],state.logTask,D.taskLabel);
    refreshLogList(logs);
    if (state.autoScroll && parent!==main) logStream.parentElement.scrollTop=logStream.parentElement.scrollHeight;
  }

  function filteredLogs(logs = allLogs()) {
    const query = state.logSearch.trim().toLowerCase();
    return logs.filter((entry) => {
      if (state.logLevel === 'all' ? entry.level === 'debug' : entry.level !== state.logLevel) return false;
      if(state.logTask!=='all' && entry.task!==state.logTask)return false;
      if (state.logAccount !== 'all' && entry.account !== state.logAccount) return false;
      if (query && !`${entry.account} ${entry.event} ${entry.message} ${entry.suggestion||''} ${entry.task_label||''}`.toLowerCase().includes(query)) return false;
      return true;
    });
  }

  // Both views share one stream. Retain the unchanged subsequence after
  // independent queue evictions, then append only the missing suffix.
  let shownRows = [];
  function refreshLogList(logs = allLogs()) {
    if (!logStream.isConnected) return;
    const visible = filteredLogs(logs);
    const rows = visible.length ? visible.map(entry=>`<div class="log-row"><time class="log-time">${esc(entry.time)}</time><span class="log-level ${esc(entry.level)}">${esc(logLevels[entry.level] || '信息')}</span><span class="log-account">${esc(entry.account)}</span><div class="log-message"><p>${esc(entry.message)}${entry.repeat>1?` <small>（累计 ${entry.repeat} 次，首次 ${esc(entry.first_time||entry.time)}）</small>`:''}</p>${entry.suggestion?`<p class="log-suggestion">${esc(entry.suggestion)}</p>`:''}${entry.diagnostic?`<details class="log-diagnostic"><summary>原始诊断</summary><pre>${esc(entry.event)}\n${esc(entry.diagnostic)}</pre></details>`:''}</div></div>`) : [`<div class="log-empty">${state.snapshot ? '没有符合当前条件的日志。' : '尚未开始本轮，暂无运行日志。'}<br><button class="text-button" data-action="clear-log-filters">清除筛选</button></div>`];
    let index=0, node=logStream.firstElementChild;
    for (const row of shownRows) {
      const next=node.nextElementSibling;
      if (rows[index]===row) index++;
      else node.remove();
      node=next;
    }
    if (index<rows.length) logStream.insertAdjacentHTML('beforeend',rows.slice(index).join(''));
    shownRows=rows;
    const label=nativeMode?'最近日志，完整记录见日志目录':'最近运行记录';
    document.getElementById('log-count').textContent=`${visible.length} / ${logs.length} 条 · ${label}`;
  }

  function windowScope() {
    const request = D.requestFor(state.config);
    let slots = [];
    if (request.mode === 'team_then_multi') slots = request.preformed_trio?.length ? request.preformed_trio : accountSlots;
    else if (['multi', 'puzzle', 'training_record', 'anniversary'].includes(request.mode)) slots = Array.from({ length: request.account_count }, (_, i) => i + 1);
    else if (request.mode === 'team') slots = [...new Set([request.leader, ...(request.friend_shortcut ? [] : request.members)])];
    return { scope: slots.length ? 'tabs' : 'current', slots };
  }

  async function nativeCommand(method) {
    try {
      if (method === 'check_window') state.lastCheck = '';
      if (method === 'detect_leaders') state.lastLeaders = '';
      const result = method === 'check_window' ? await N.call(method, windowScope()) : await N.call(method);
      if (!result.ok) { toast(result.error || '当前操作未执行。', 'warning'); return; }
      if (result.path) toast('已保存：'+result.path);
      if (result.warning) toast(result.warning, 'warning');
      await N.refresh(true);
      if (N.submitted) render();
    } catch (error) { toast(error.message || String(error), 'warning'); }
  }

  async function nativeStart() {
    if (nativeActive() || state.settingsSaving || !N.ready) return;
    const connection = N.connection;
    const token=++state.nativeStartToken;
    state.nativePending = true;
    render();
    try {
      await loadTaskOrder();
      await flushTaskOrder();
      if (token !== state.nativeStartToken || connection !== N.connection || !N.ready || N.info?.busy) return;
      const result = await N.call('start',D.requestFor(state.config));
      if(token!==state.nativeStartToken){if(result.ok)await N.call('stop');return;}
      if (!result.ok) { toast(result.error || '本轮尚未开始。', 'warning'); return; }
      showNewRun();
      state.logClearedId = 0;
      main.scrollTop = 0;
    } catch (error) { toast(error.message || String(error), 'warning'); }
    finally {
      state.nativePending = false;
      await N.refresh(true);
      render();
    }
  }

  function configFromRequest(request) {
    const config = {...D.freshConfig(),...D.clone(state.config)};
    const mode = request.mode;
    config.section = mode === 'anniversary' ? 'anniversary' : ['solo','multi'].includes(mode) ? 'daily' : ['team','team_then_multi'].includes(mode) ? 'team' : 'independent';
    config.scope = mode === 'multi' ? 'multi' : 'current';
    config.dailyMode = ['solo','multi'].includes(mode) && request.tasks?.length === 1 && request.tasks[0] === 'training_record' ? 'training_record' : 'manual';
    config.teamMode = mode === 'team_then_multi' ? 'pipeline' : 'auto';
    config.independent = config.section === 'independent' ? mode : config.independent;
    const pairs = {tasks:'tasks',account_count:'accountCount',arena_wins:'arenaWins',formation:'formation',
      leader:'leader',members:'members',friend_shortcut:'friendShortcut',preformed_duos:'preformedDuos',preformed_pairs:'preformedPairs',preformed_trio:'preformedTrio',bond_count:'bondCount',
      bond_target_mode:'bondTargetMode',bond_kill_target:'bondKillTarget',bond_score_target:'bondScoreTarget',bond_team_goals:'bondTeamGoals',
      new_bond_round:'newBondRound',bond_stop_mode:'bondStopMode',final_managed:'finalManaged',arena_target_mode:'arenaTargetMode',
      escort_remaining:'escortRemaining',escort_prior_settled:'escortPriorSettled',training_arena_stop_policy:'trainingArenaStopPolicy',arena_second_skill:'arenaSecondSkill',grocery_items:'groceryItems'};
    for (const [source,target] of Object.entries(pairs)) if (request[source] !== undefined) config[target] = request[source];
    if(mode==='solo' && config.dailyMode!=='training_record' && Array.isArray(request.tasks)){
      Object.assign(config, currentTasks(request.tasks));
    }
    if(config.dailyMode==='training_record'){config.tasks=[...state.config.tasks];config.currentTeamTasks=[...state.config.currentTeamTasks];}
    if(!config.preformedTrio?.length)config.preformedTrio=state.config.preformedTrio?.length?state.config.preformedTrio:[1,2,3];
    if (mode === 'anniversary') config.tasks = D.freshConfig().tasks;
    config.pipelineAuto = !request.leaders?.length;
    config.pipelineLeaders = request.leaders?.length ? request.leaders.slice(0,3) : [1,3,null];
    if (mode === 'team_then_multi') config.pipelineTasks = request.team_tasks;
    else config.teamTasks = request.team_tasks || config.teamTasks;
    config.newBondRound = false; // The explicit new-round request is consumed once.
    config.escortPriorSettled = false; // A later partial request needs a fresh confirmation.
    config.taskOrder ||= D.defaultOrders();
    return config;
  }

  if (nativeMode) {
    const note = document.querySelector('.demo-notice-text');
    const card = document.querySelector('.connection-card');
    const footer = document.querySelector('.sidebar-version');
    const version = document.querySelector('.version-chip');
    window.addEventListener('hyol-native-state', ({detail:info}) => {
      if (footer && info.version) footer.textContent = info.version;
      if (version && info.version) version.textContent = 'V '+info.version;
      loadTaskOrder();
      if (info.snapshot?.runId && state.nativeRunId !== info.snapshot.runId) {
        state.nativeRunId = info.snapshot.runId;
        if (info.request) state.config = configFromRequest(info.request);
        state.logClearedId = 0;
      }
      state.snapshot = info.snapshot && { ...info.snapshot, logs: nativeLogs(info.snapshot.logs || []) };
      state.scenario = state.snapshot ? 'native' : 'idle';
      if (note) note.textContent = info.detail || '本地运行层已连接；点击开始后执行所选任务';
      const connection = card?.querySelector('div span');
      if (connection) connection.textContent = info.busy ? '本轮正在处理' : '运行层已连接';
      render();
      if(info.log_warning && info.log_warning!==state.logArchiveWarning){state.logArchiveWarning=info.log_warning;toast(info.log_warning,'warning');}
      if (info.close_notice && info.close_notice !== state.closeNotice) {
        state.closeNotice = info.close_notice;
        toast(info.close_notice,'warning');
      }
      const check = JSON.stringify(info.last_check);
      if (info.last_check && check !== state.lastCheck) {
        state.lastCheck = check;
        const got = info.last_check;
        const accounts = (got.accounts || []).map(row => `<div class="task-order-row"><span>标签 ${esc(row.tab_index)} · ${row.leaf_verified === true ? '已回木叶村' : row.status === 'offline' ? '掉线' : '待处理'}</span><span>${esc(readable(row.reason))}</span></div>`).join('');
        showDialog('help', got.preparation ? '检查并回木叶村' : '只读窗口检查', '实际运行层返回的检查结果', `<div class="detail-grid">${detailItem('状态', readable(got.status, '待核实'))}${detailItem('窗口健康', got.healthy === true ? '是' : '尚未确认')}${detailItem('木叶村确认', got.main_ready === true ? '已确认' : '尚未确认')}${detailItem(got.preparation ? '导航点击数' : '内容点击数', got.navigation_clicks ?? got.content_clicks ?? '未知')}</div>${accounts}<div class="reason-box" style="margin-top:16px">${esc(readable(got.reason || info.detail))}</div>`);
      }
      const leaders = JSON.stringify(info.leaders);
      if (info.leaders && leaders !== state.lastLeaders) {
        state.lastLeaders = leaders;
        const slots = info.leaders.leaders || [];
        if (slots.length) state.config.pipelineLeaders = slots.slice(0,3);
        state.detectedLeaders = slots.length ? '已核实队长标签：'+slots.join('、') : '未核实到队长，请先在游戏组成队伍。';
        render();
        toast(state.detectedLeaders,slots.length ? 'info' : 'warning');
      }
    });
    window.addEventListener('hyol-native-error', () => {
      if (note) note.textContent = '连接中断。若任务仍在执行请按 F12，关闭或刷新网页后请重新启动客户端。';
      render();
    });
  }

  function showDialog(kind, title, subtitle, content) {
    dialog.dataset.kind = kind;
    dialogContent.innerHTML = `<div class="dialog-header"><div><h2 id="dialog-title">${esc(title)}</h2><p>${esc(subtitle)}</p></div><button class="dialog-close" data-action="close-dialog" aria-label="关闭">${icon('close')}</button></div><div class="dialog-body">${content}</div>`;
    if (!dialog.open) dialog.showModal ? dialog.showModal() : dialog.setAttribute('open','');
  }
  function closeDialog() {
    if (dialog.close) { if (dialog.open) dialog.close(); } else dialog.removeAttribute('open');
    state.detailSelection = null;
    if (nativeMode) dialogContent.replaceChildren();
  }
  function detailItem(label, value) {
    return `<div class="detail-item"><span>${esc(label)}</span><strong>${esc(value)}</strong></div>`;
  }

  function activityDetails(code, rec) {
    const proofs = nativeMode ? `<div class="dialog-actions">${(rec.evidence_paths || []).map((path, index) => `<button class="button button-secondary button-small" data-action="open-evidence" data-evidence-index="${index}" title="${esc(path)}">证据 ${index + 1}</button>`).join('')}</div>` : '';
    if(code==='arena_3v3' && rec.arena3v3){
      const item=rec.arena3v3;
      const label={claimed:'已领取',available:'可领取',locked:'目标未达成',unknown:'待核实',pending:'领取待核实'};
      const rows = Object.entries(item.rewards || {}).map(([key, row]) => detailItem(row.label || key, `${row.current == null ? '计数待核实' : `${row.current} / ${row.target}`} · ${label[row.state] || '待核实'}`)).join('');
      const boxes = Object.entries(item.chests || {}).map(([tier, row]) => detailItem(`完成 ${tier} 项宝箱`, label[row.state] || '待核实')).join('');
      return `<div class="dialog-section"><h3>竞技场3v3 · 本号任务与宝箱</h3><p>本轮领取 ${esc(item.script_claims||0)} 份；退出、无队和回村分别核实。</p><div class="detail-grid">${rows}${boxes}</div>${proofs}</div>`;
    }
    if (code === 'anniversary' && rec.anniversary) {
      const event = rec.anniversary;
      const days = (event.confirmed_days || []).join('、') || '尚未核实';
      return `<div class="dialog-section"><h3>限时活动 · 周年庆薪火签到</h3><p>本次领取 ${esc(event.claimed_now || 0)} 份；已核实第 ${esc(days)} 天。${event.next_day ? `第 ${esc(event.next_day)} 天待游戏解锁后继续。` : ''}</p>${proofs}</div>`;
    }
    if (['puzzle', 'weekend'].includes(code) && rec.puzzle?.difficulties) {
      const rows = [['easy', '简单'], ['normal', '普通'], ['hard', '困难']].map(([key, label]) => {
        const row = rec.puzzle.difficulties[key] || {};
        return detailItem(label, `${row.claimed === true ? '已领取' : row.solved === true ? '已通关，领奖待核实' : '尚未核实'}${row.phase ? ` · ${readable(row.phase)}` : ''}`);
      }).join('');
      return `<div class="dialog-section"><h3>拼图三难度 · 活动日 ${esc(rec.puzzle.game_day || '待核实')}</h3><div class="detail-grid">${rows}</div>${proofs}</div>`;
    }
    if (code === 'training_record') {
      const before = rec.before?.rows || [];
      const after = rec.after?.rows || [];
      return `<div class="dialog-section"><h3>修行录目标复查</h3><p>执行前扫描 ${before.length} 项；执行后扫描 ${after.length} 项；${rec.all_goals_complete === true ? '全部目标已核实' : '仍有目标待核实或未支持'}。</p><p>本号日常：${esc(trainingPlanText(rec))}</p>${(rec.remaining || []).map((row) => `<div class="reason-box">${esc(row.description || row.text || '待核实目标')}${row.reason ? ` · ${esc(row.reason)}` : ''}</div>`).join('')}${proofs}</div>`;
    }
    return '';
  }

  function showDetail(slot, code) {
    const account = state.snapshot?.accounts.find((item) => item.slot === Number(slot));
    if (!account) return;
    const rec = account.tasks[code];
    state.detailSelection = { slot: Number(slot), code };
    const labels = {
      completed: '已核实轮次 / 次数', verified_battles: '已核实战斗总数', verified_first_round_battles: '已归档首轮战斗',
      verified_current_round_battles: '当前轮战斗', verified_defeats: '已核实失败场数', tickets_remaining: '战令剩余', remaining: '剩余次数', verified_wins: '已确认新增胜场', requested_wins: '目标胜场',
      phase: '当前阶段', requested: '目标场数', finished_at: '完成时间',
      actual_reward_claims: '本轮实际领取', reconciled_reward_claims: '原领取结果对账',
      preexisting_reward_rounds: '进入时已领取轮数', observed_complete_rounds: '观察到的满分轮数',
      bond_goal_label: '羁绊结束条件', bond_current_score: '最近确认积分', bond_current_kills: '最近确认击杀数',
    };
    const details = Object.entries(labels).filter(([key]) => rec[key] !== undefined).map(([key, label]) => detailItem(label, key === 'phase' ? rec.phase_label || readable(rec[key]) : rec[key])).join('');
    const events = allLogs().filter((entry) => (entry.account === account.label || (account.label === '当前窗口' && entry.account === '系统')) && entry.task===code && entry.level!=='debug').slice(-4).reverse();
    const evidence = rec.evidence_paths || [];
    const ready = keepsTeam(code) && rec.ready_returned !== undefined;
    const returned = ready ? rec.ready_returned : rec.home_returned;
    showDialog('detail', `${account.label} · ${D.taskLabel(code)}`, `${account.identity}${nativeMode ? ' · 本轮核实记录' : ' · 界面演示数据'}`, `<div class="dialog-section"><div style="margin-bottom:13px">${statusBadge(rec.status, state.snapshot.status === 'not_open' && rec.status === 'skipped' ? '活动未开放' : '')}</div><div class="detail-grid">${detailItem(rec.completion_scope === 'current_account' ? '本账号任务完成确认' : '任务完成确认', rec.task_completed === true ? (rec.preexisting_complete ? '既有完成，本次未重复执行' : '是') : rec.outcome === 'quota_exhausted' ? '战令目标已达成，奖励条件不足' : '否 / 尚未核实')}${detailItem(ready ? '准备页确认' : '回村确认', code === 'managed' ? '不适用' : returned === true ? '是' : '否 / 尚未核实')}${details}</div></div>
      ${rec.daily_observation?`<div class="dialog-section"><h3>日常检查</h3><p>${esc(rec.daily_observation.label)}</p><small>${esc(rec.daily_observation.observed_at||'')}</small><p>日常状态与本轮所选结束条件分别核验。</p></div>`:''}
      ${activityDetails(code, rec)}
      ${rec.last_error ? `<div class="dialog-section"><h3>待处理原因</h3><div class="reason-box">${esc(readable(rec.last_error))}${rec.error_suggestion?`<p>${esc(rec.error_suggestion)}</p>`:''}</div>${rec.error_diagnostic?`<details><summary>原始诊断</summary><pre>${esc(rec.error_diagnostic)}</pre></details>`:''}</div>` : ''}
      ${rec.pending_actions?.length ? `<div class="dialog-section"><h3>未决动作 · 禁止盲目重复</h3><p class="reason-box">${rec.pending_actions.length} 项原操作等待核实，未重复发送。</p><details><summary>原动作诊断</summary><div class="reason-box mono">${rec.pending_actions.map(esc).join('<br>')}</div></details></div>` : ''}
      <div class="dialog-section"><h3>已核实记录</h3><div class="detail-grid">${detailItem('结果记录', `${rec.verified_results?.length || 0} 条`)}${detailItem('领奖记录', `${rec.verified_claims?.length || 0} 条`)}</div></div>
      <div class="dialog-section"><h3>最近明细</h3>${events.length ? `<div class="event-timeline">${events.map((entry) => `<div class="event-item"><time>${esc(entry.time)}</time>${esc(entry.message)}</div>`).join('')}</div>` : '<p class="muted small">该环节尚无事件明细，保持未执行状态。</p>'}</div>
      <div class="dialog-section"><h3>本地证据</h3>${evidence.length ? `${nativeMode ? `<p class="muted small">本轮已保存 ${evidence.length} 张图片证据。</p>` : '<img class="evidence-thumb" src="assets/demo-evidence.svg" alt="界面演示证据示意图，非真实游戏截图">'}<div class="dialog-actions"><button class="button button-secondary button-small" data-action="open-evidence">${icon('eye')}${nativeMode ? '查看图片证据' : '查看演示证据'}</button></div>` : '<p class="muted small">该环节尚无可打开的截图；原状态保留，不会伪造完成凭证。</p>'}</div>`);
  }

  async function showEvidence(index) {
    const selection = state.detailSelection;
    const account = state.snapshot?.accounts.find((item) => item.slot === Number(selection?.slot));
    const rec = account?.tasks[selection?.code];
    const path = (Number.isInteger(index) ? rec?.evidence_paths?.[index] : rec?.evidence_paths?.slice(-1)[0]) || 'demo://evidence/unavailable.svg';
    if (nativeMode) {
      try {
        const result = await N.call('read_evidence', path);
        if (!result.ok) { toast(result.error, 'warning'); return; }
        showDialog('evidence', '本轮图片证据', '按运行层已记录路径只读查看', `<img class="evidence-thumb" src="${esc(result.data_url)}" alt="本轮运行已保存的图片证据"><div class="detail-item"><span>本地图片路径</span><strong class="mono">${esc(result.path)}</strong></div><div class="dialog-actions"><button class="button button-secondary" data-action="back-to-detail">返回任务明细</button><button class="button button-primary" data-action="close-dialog">关闭</button></div>`);
      } catch (error) { toast(error.message, 'warning'); }
      return;
    }
    showDialog('evidence', '演示证据查看器', '仅验证查看交互，不是任务完成凭证', `<img class="evidence-thumb" src="assets/demo-evidence.svg" alt="明确标注为界面演示证据的示意图"><div class="reason-box" style="margin-top:14px"><strong>界面演示数据</strong><br>此图是设计用矢量示意，不是游戏截图，不代表账号核验、任务完成、领奖或回村。正式版应通过现有证据路径只读打开 PNG / JPG。</div><div class="detail-item" style="margin-top:14px"><span>演示证据标识</span><strong class="mono">${esc(path)}</strong></div><div class="dialog-actions">${selection ? '<button class="button button-secondary" data-action="back-to-detail">返回任务明细</button>' : ''}<button class="button button-primary" data-action="close-dialog">关闭</button></div>`);
  }

  function showHelp() {
    const lead = nativeMode
      ? '任务在这台 Windows 电脑上执行。先登录游戏微端，把需要的账号放在同一个窗口里，按从左到右的顺序核对标签。'
      : '这份计划保存在当前浏览器中。可以离线修改、导出和预演，不会读取游戏、账号、日志或运行记录。';
    const action = nativeMode
      ? '保持游戏窗口可见。核对账号和任务后点击“开始本轮”。按 F12 或点击“停止本轮”，等任务结束后再关页面。刷新页面会断开连接，请重新打开客户端。'
      : '点击“开始演示”可以预览流程。进度、日志和图片都是示例数据。要执行任务，请在运行游戏微端的 Windows 电脑上打开客户端。';
    showDialog('help', '使用说明', nativeMode ? '本机运行' : '离线任务计划', `
      <div class="help-lead">${lead}</div>
      <div class="help-list">
        <div class="help-item"><span>1</span><div><strong>选择范围和顺序</strong><p>选择当前账号或多个标签。勾选任务，用上下箭头或拖动手柄调整顺序。点击“设置”核对参数。</p></div></div>
        <div class="help-item"><span>2</span><div><strong>换电脑使用</strong><p>点击“导出计划”，把 JSON 文件复制到另一台电脑，在“任务计划”中点击“导入计划”。导入后先核对，再保存设置。导入不会自动开始。</p></div></div>
        <div class="help-item"><span>3</span><div><strong>核对并开始</strong><p>${action}</p></div></div>
      </div>
      ${nativeMode ? '<div class="dialog-section"><h3>进度与日志</h3><p>掉线、跳过和待核实的任务都不算完成。查看任务详情可核对本轮证据。清空显示不会删除磁盘日志。</p><button class="button button-secondary" data-action="onboarding">重新查看新人引导</button></div>' : ''}
      <div class="dialog-section"><h3>计划包含哪些数据</h3><p>只携带任务、顺序、标签编号和参数。不会携带登录信息、截图、断点或一次性确认。购买功能保持关闭。</p></div>`);
  }

  function showWindowCheck() {
    if (nativeMode) { nativeCommand('check_window'); return; }
    showDialog('help', '检查并回木叶村 · 演示结果', '没有读取或点击任何真实窗口', `<div class="help-lead">正式检查会按所选范围关闭已核实普通面板并回村，逐号显示实际导航次数。此处为界面演示。</div><div class="dialog-actions"><button class="button button-primary" data-action="close-dialog">知道了</button></div>`);
  }

  function showRequest() {
    previewing=false;
    const request = D.requestFor(state.config);
    showDialog('help', nativeMode ? '本轮任务参数' : '演示 RunRequest', nativeMode ? '开始时由现有运行层再次校验' : '只生成预览，不提交给 RuntimeController', `<pre class="request-preview">${esc(JSON.stringify(request, null, 2))}</pre><div class="dialog-actions"><button class="button button-primary" data-action="close-dialog">关闭</button></div>`);
  }

  function showNewRun() {
    state.config.newBondRound = false;
    state.page = 'progress';
    state.accountFilter = 'all';
  }

  function demoLog(level, event, message, account = '系统') {
    state.snapshot.logs.push({ time: clockText(), level, account, event, message });
  }

  function startDemo() {
    if(state.onboarding?.required||state.tour){openOnboarding();return;}
    const error = D.validate(state.config);
    if (error) {
      state.page = 'plan';
      state.advancedOpen = true;
      render();
      toast(error, 'warning');
      return;
    }
    if (nativeMode) { nativeStart(); return; }
    clearTimers();
    const snapshot = state.snapshot = D.makeSnapshot(state.config, 'fresh');
    snapshot.runId = `DEMO-${Date.now().toString().slice(-8)}`;
    snapshot.startedAt = snapshot.updatedAt = nowText();
    snapshot.logs = [];
    demoLog('info', 'unified_run_started', `已创建演示运行 ${snapshot.runId}；${snapshot.plan.title}。`);
    demoLog('success', 'unified_window_check', '演示只读预检通过；未检查或点击真实游戏窗口。');
    const current = summarize().first.running;
    if (current) demoLog('info', 'multi_solo_task_started', `${D.taskLabel(current.code)}开始（演示推进，不代表真实调度时序）。`, current.account.label);
    state.scenario = snapshot.status;
    showNewRun();
    render();
    toast('已创建新的演示运行；没有调用真实任务执行器。');
    state.autoTimer = setInterval(advanceDemo, 2400);
  }

  function advanceDemo() {
    if (nativeMode) return;
    const snapshot = state.snapshot;
    if (snapshot?.status !== 'running') return clearInterval(state.autoTimer);
    const { running: current, new: next } = summarize().first;
    if (current) {
      current.account.tasks[current.code] = D.record('done', current.code);
      demoLog('success', current.code === 'managed' ? 'multi_solo_managed_complete' : 'multi_solo_task_complete', `${D.taskLabel(current.code)}任务、结果与所需收尾已确认（界面演示数据）。`, current.account.label);
    }
    if (next) {
      next.account.tasks[next.code] = D.record('running', next.code);
      demoLog('info', 'multi_solo_task_started', `${D.taskLabel(next.code)}开始（演示）。`, next.account.label);
    } else {
      snapshot.status = state.scenario = 'complete';
      clearTimers();
      demoLog('success', 'unified_finished', '本轮演示已结束；所选任务与最后收尾均显示为已确认。');
      toast('演示运行已到达已完成状态。');
    }
    snapshot.updatedAt = nowText();
    render();
    if (state.page === 'logs' && state.autoScroll) main.scrollTop = main.scrollHeight;
  }

  function stopDemo(source = 'button') {
    if(nativeMode && state.nativePending){state.nativeStartToken++;state.nativePending=false;render();if(nativeActive())nativeCommand('stop');else toast('已取消开始，本轮尚未执行。');return;}
    if (nativeMode) { nativeCommand('stop'); return; }
    if (state.snapshot?.status !== 'running') return;
    clearTimers();
    state.snapshot.status = state.scenario = 'stopping';
    demoLog('warning', 'unified_stop_requested', source === 'F12' ? '收到演示 F12：正在紧急结束本轮，保留断点。' : '停止已请求：正在结束本轮，保留断点。');
    render();
    state.stopTimer = setTimeout(() => {
      if (!state.snapshot) return;
      state.snapshot.accounts.forEach((account) => state.snapshot.taskCodes.forEach((code) => {
        if (account.tasks[code].status === 'running') account.tasks[code] = D.record('pending', code, { last_error: '运行已停止，完成条件尚未核实；未重复提交原动作。' });
      }));
      state.snapshot.status = state.scenario = 'stopped';
      state.snapshot.updatedAt = nowText();
      if (source === 'F12') demoLog('warning', 'emergency_stop', 'F12 停止演示，保留断点；未操作真实游戏。');
      demoLog('warning', 'unified_finished', '本轮已停止；再次开始将按当前画面和选择创建新运行。');
      render();
      toast('演示已停止；未核实内容保留为待处理。', 'warning');
    }, 1800);
  }

  function loadScenario(kind, quiet = false) {
    if (nativeMode) return;
    clearTimers();
    state.config = D.scenarioConfig(kind);
    state.scenario = kind;
    state.snapshot = kind === 'idle' ? null : D.makeSnapshot(state.config, kind);
    state.page = kind === 'idle' ? 'plan' : 'progress';
    state.accountFilter = 'all';
    state.logAccount = 'all';
    state.logSearch = '';
    state.logLevel = 'all';
    closeDialog();
    if (quiet) return;
    render();
    if (kind !== 'idle') toast(`已载入“${scenarioSelect.querySelector(`option[value="${kind}"]`)?.textContent || kind}”演示状态。`);
  }

  async function exportNativeLogs() {
    try {
      const result=await N.call('export_logs',{level:state.logLevel,account:state.logAccount,task:state.logTask,query:state.logSearch,after_id:state.logClearedId});
      if(!result.ok){toast(result.error||'日志导出失败。','warning');return;}
      toast(`已导出当前筛选的 ${result.count} 条日志，已保存到桌面的火影OL日志文件夹。`);
    } catch(error){toast('日志导出失败，请检查客户端目录权限。','warning');}
  }
  function exportLogs() {
    if (nativeMode) { exportNativeLogs(); return; }
    const lines = filteredLogs().map(logLine);
    const content = ['火影 OL 客户端界面原型 · 仅界面演示数据', `导出时间：${nowText()}`, '', ...lines].join('\r\n');
    const url = URL.createObjectURL(new Blob(['\ufeff', content], { type: 'text/plain;charset=utf-8' }));
    const link = document.createElement('a');
    link.href = url;
    link.download = `hyol-demo-${Date.now()}.log.txt`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    toast(`已导出 ${lines.length} 条演示日志；未读取个人日志。`);
  }

  document.addEventListener('click', (event) => {
    const button = event.target.closest('[data-page],[data-section],[data-team-mode],[data-daily-mode],[data-independent],[data-action]');
    if (!button || button.disabled) return;
    const { page, action } = button.dataset;
    if (page) {
      state.page = page;
      render();
      main.scrollTop = 0;
      return;
    }
    if (!action) {
      const field = ['section', 'teamMode', 'dailyMode', 'independent'].find(key => button.dataset[key]);
      if (field) state.config[field] = button.dataset[field];
      render();
      return;
    }
    if(action==='select-task'){state.taskSettings=button.dataset.taskCode;state.advancedOpen=true;render();requestAnimationFrame(()=>main.querySelector('[data-advanced]')?.scrollIntoView({block:'start'}));return;}
    if(action==='copy-logs'){if(!navigator.clipboard){toast('此浏览器不支持复制，请使用导出日志','warning');return;}navigator.clipboard.writeText(filteredLogs().map(logLine).join('\n')).then(()=>toast('日志已复制')).catch(()=>toast('复制失败，请使用导出日志','warning'));return;}
    if (action === 'onboarding') {openOnboarding();return;}
    if (action === 'tour-next') {advanceTour();return;}
    if (action === 'tour-back') {state.tour.index=Math.max(0,state.tour.index-1);render();return;}
    if (action === 'help') showHelp();
    if (action === 'check-window') showWindowCheck();
    if (action === 'import-plan') planInput.click();
    if (action === 'export-plan') exportPlan();
    if (action === 'save-settings') saveSettings();
    if (action === 'close-dialog') closeDialog();
    if (action === 'show-request') showRequest();
    if (action === 'start') startDemo();
    if (action === 'stop') stopDemo();
    if (action === 'reset-demo') { loadScenario('idle'); toast('演示已恢复默认设置。'); }
    if (action === 'account-minus' || action === 'account-plus') {
      state.config.accountCount = Math.max(1, Math.min(6, Number(state.config.accountCount) + (action === 'account-plus' ? 1 : -1)));
      render();
    }
    if (action === 'toggle-member') {
      const slot = Number(button.dataset.slot);
      const selected = state.config.members.includes(slot);
      if (!selected && state.config.members.length >= 2) { toast('最多选择两名队员；请先取消一名。', 'warning'); return; }
      state.config.members = selected ? state.config.members.filter((item) => item !== slot) : [...state.config.members, slot].sort((a, b) => a - b);
      render();
    }
    if (action === 'clear-tasks' || action === 'default-tasks') {
      const group = button.dataset.taskGroup;
      const source = catalogs[group];
      setSelection(group,action==='clear-tasks'?[]:source.filter(task=>task.default).map(task=>task.code));
      if (action === 'default-tasks') {
        setOrder(group,group==='current'?[...D.defaultOrders().solo,...D.CURRENT_TEAM_TASKS.map(task=>task.code)]:D.defaultOrders()[group]);
      }
      render();
    }
    if (action === 'task-up' || action === 'task-down') {
      const group = button.dataset.taskGroup;
      const source = catalogs[group];
      state.config.taskOrder = state.config.taskOrder || D.defaultOrders();
      const order = D.orderedCatalog(state.config,group,source);
      const chosen = selectionFor(group);
      const selected = order.filter(code => chosen.includes(code));
      if(button.dataset.taskCode==='arena_3v3')return;
      const at = selected.indexOf(button.dataset.taskCode), other = at+(action==='task-up'?-1:1);
      if (at>=0 && other>=0 && other<selected.length && selected[other]!=='arena_3v3') {
        const left = order.indexOf(selected[at]), right = order.indexOf(selected[other]);
        [order[left],order[right]] = [order[right],order[left]];
        setOrder(group,order);
        render();
      }
    }
    if (action === 'detect-leaders') {
      if (nativeMode) { nativeCommand('detect_leaders'); return; }
      state.config.pipelineLeaders = [1, 3, 5];
      state.detectedLeaders = '演示识别结果：队长标签 1、6；内容点击数 0。未读取真实窗口。';
      render();
      toast('已填入演示队长标签；未执行真实识别。');
    }
    if (action === 'open-detail') showDetail(button.dataset.account, button.dataset.task);
    if (action === 'open-evidence') showEvidence(Number(button.dataset.evidenceIndex));
    if (action === 'back-to-detail' && state.detailSelection) showDetail(state.detailSelection.slot, state.detailSelection.code);
    if (action === 'refresh-progress') {
      if (nativeMode) { N.refresh(true); return; }
      if (!state.snapshot) { toast('尚未开始本轮，暂无可刷新的演示进度。', 'warning'); return; }
      const recovered = Boolean(state.snapshot.warning);
      state.snapshot.warning = '';
      state.snapshot.updatedAt = nowText();
      if (state.scenario === 'refresh_failed') state.scenario = 'running';
      demoLog('success', 'progress_refreshed', recovered ? '演示索引已恢复；沿用上次有效快照，未伪造新增完成项。' : '已刷新当前演示快照；没有读取个人运行资料。');
      render();
      toast(recovered ? '演示刷新已恢复，原核实数据保持不变。' : '已刷新本轮演示进度。');
    }
    if (action === 'clear-account-filter') { state.accountFilter = 'all'; render(); }
    if (action === 'export-logs') exportLogs();
    if (action === 'clear-logs') {
      if(nativeMode)state.logClearedId=Math.max(state.logClearedId,...allLogs().map(row=>row.id||0));
      if (state.snapshot) state.snapshot.logs = [];
      render(); toast(nativeMode ? '已清空当前日志显示，磁盘记录保留。' : '仅清空了当前演示日志显示，未删除任何磁盘文件。');
    }
    if (action === 'clear-log-filters') { state.logSearch = ''; state.logLevel = 'all'; state.logAccount = 'all'; state.logTask='all'; render(); }
    if (action === 'open-log-directory') {
      if (nativeMode) nativeCommand('open_logs');
      else toast('演示模式不读取或打开个人日志目录；正式接入后保留此入口。', 'warning');
    }
  });

  const logFilters = { 'log-level': 'logLevel', 'log-task': 'logTask', 'log-account': 'logAccount' };
  document.addEventListener('change', ({ target }) => {
    const { dataset, id, checked, value } = target;
    const config = state.config;
    if (target === scenarioSelect) return loadScenario(value);
    if (logFilters[id]) {
      state[logFilters[id]] = value;
      return refreshLogList();
    }
    if (id === 'auto-scroll') {
      state.autoScroll = checked;
      return;
    }
    if (id === 'account-filter') state.accountFilter = value;
    else if (dataset.trioIndex !== undefined) config.preformedTrio[Number(dataset.trioIndex)] = Number(value);
    else if (dataset.pipelineLeader !== undefined) config.pipelineLeaders[Number(dataset.pipelineLeader)] = value ? Number(value) : '';
    else if (dataset.preformedMember !== undefined) {
      const leader = Number(dataset.preformedMember);
      config.preformedPairs = config.preformedPairs.filter(pair => pair[0] !== leader);
      if (value) config.preformedPairs.push([leader, Number(value)]);
    } else if (dataset.bondTeamMode !== undefined) {
      const leader = Number(dataset.bondTeamMode);
      config.bondTeamGoals = config.bondTeamGoals.filter(row => row[0] !== leader);
      if (value !== 'inherit') config.bondTeamGoals.push([leader, value, { battles: 5, kills: 160, score: 100 }[value]]);
    } else if (dataset.bondTeamTarget !== undefined) {
      const row = config.bondTeamGoals.find(item => item[0] === Number(dataset.bondTeamTarget));
      if (row) row[2] = Number(value);
    } else if (dataset.groceryItem) {
      const { groceryItem } = dataset;
      const items = config.groceryItems || [];
      config.groceryItems = checked ? [...new Set([...items, groceryItem])] : items.filter(item => item !== groceryItem);
    } else if (dataset.taskCode) {
      const { taskGroup: group, taskCode: code } = dataset;
      const old = selectionFor(group);
      if (old.includes(code) === checked) return;
      setSelection(group, checked ? [...old, code] : old.filter(item => item !== code));
      if (group === 'pipeline' && checked && code === 'arena_3v3') {
        config.formation = 'keep';
        if (!config.preformedTrio?.length) config.preformedTrio = [1, 2, 3];
        config.preformedDuos = false;
        config.preformedPairs = [];
        config.pipelineTasks = config.pipelineTasks.filter(t => t !== 'bond');
      }
      if (group === 'pipeline' && checked && code === 'bond') config.pipelineTasks = config.pipelineTasks.filter(t => t !== 'arena_3v3');
    } else if (dataset.config) {
      const key = dataset.config;
      const numeric = ['accountCount', 'arenaWins', 'bondCount', 'bondKillTarget', 'bondScoreTarget', 'leader', 'escortRemaining'];
      config[key] = target.type === 'checkbox' ? checked : numeric.includes(key) ? Number(value) : value;
      if (key === 'preformedDuos' && checked) config.pipelineAuto = false;
      if (key === 'escortRemaining') config.escortPriorSettled = false;
      if (key === 'leader') config.members = config.members.filter(slot => slot !== config.leader);
    } else return;
    render();
  });

  document.addEventListener('input', (event) => {
    if (event.target.id === 'log-search') {
      state.logSearch = event.target.value;
      refreshLogList();
    }
  });
  document.addEventListener('toggle', (event) => {
    if (event.target.matches('[data-advanced]')) state.advancedOpen = event.target.open;
  }, true);
  let draggedQueue=null;
  document.addEventListener('dragstart',event=>{
    const row=event.target.closest('[data-queue-drag]')?.closest('[data-queue-code]');
    if(!row||row.dataset.queueCode==='arena_3v3'||(nativeMode&&N.info?.busy)){event.preventDefault();return;}
    draggedQueue={group:row.dataset.queueGroup,code:row.dataset.queueCode};
    event.dataTransfer.setData('text/plain',draggedQueue.code);event.dataTransfer.effectAllowed='move';
  });
  document.addEventListener('dragover',event=>{const row=event.target.closest('[data-queue-code]');if(row&&draggedQueue&&row.dataset.queueGroup===draggedQueue.group){event.preventDefault();event.dataTransfer.dropEffect='move';}});
  document.addEventListener('drop',event=>{
    const row=event.target.closest('[data-queue-code]');
    if(!row||!draggedQueue||row.dataset.queueGroup!==draggedQueue.group||row.dataset.queueCode==='arena_3v3')return;
    event.preventDefault();
    const group = draggedQueue.group, source = catalogs[group];
    const order=D.orderedCatalog(state.config,group,source).filter(code=>code!==draggedQueue.code);
    order.splice(order.indexOf(row.dataset.queueCode),0,draggedQueue.code);
    setOrder(group,order);draggedQueue=null;render();
  });
  document.addEventListener('dragend',()=>{draggedQueue=null;});
  setInterval(()=>{
    const snap = nativeMode ? N.info?.snapshot : state.snapshot;
    const elapsed=Math.max(0,Math.floor(snap?.elapsedSeconds||0));
    const el=document.getElementById('live-elapsed');
    if (el) el.textContent=snap?`本轮运行 ${Math.floor(elapsed/60)} 分 ${elapsed%60} 秒 · ${snap.timerRunning?'正在执行或等待任务结果':'当前操作已结束'}`:'开始后显示实际运行耗时';
  },1000);
  document.addEventListener('keydown', (event) => {
    if (event.key === 'F12' && (nativeMode ? nativeActive() : state.snapshot?.status === 'running')) {
      event.preventDefault();
      stopDemo('F12');
    }
    if (event.key === 'Escape' && dialog.open) closeDialog();
  });
  dialog.addEventListener('click', (event) => {
    if (event.target === dialog) {
      const rect = dialog.getBoundingClientRect();
      if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) closeDialog();
    }
  });

  document.querySelectorAll('[data-icon]').forEach(el=>{if (!el.children.length) el.innerHTML=icon(el.dataset.icon);});
  if (!nativeMode) {
    const scenario = params.get('scenario');
    if (scenario && [...scenarioSelect.options].some(option => option.value === scenario)) loadScenario(scenario, true);
    else if (!scenario) {
      try {
        const saved = JSON.parse(localStorage.getItem('hyol-desktop-settings') || 'null');
        if (saved) state.config = portableConfig(saved);
      } catch (_) { /* Keep the default plan when preview storage is unavailable. */ }
    }
    if (params.get('section')) {
      const candidate = {...state.config};
      for (const key of ['section', 'teamMode', 'independent']) {
        if (params.get(key)) candidate[key] = params.get(key);
      }
      try { state.config = portableConfig(candidate); } catch (_) { /* Ignore invalid preview links. */ }
      state.page = 'plan';
      state.scenario = 'idle';
      state.snapshot = null;
    }
    if (Object.prototype.hasOwnProperty.call(headings, params.get('page'))) state.page = params.get('page');
  }
  render();
  if (!nativeMode && params.get('detail') === 'pending') {
    const current = summarize().first.pending;
    if (current) showDetail(current.account.slot, current.code);
  }
})();
