/* Local native bridge. Ordinary browser previews keep the isolated demo. */
(() => {
  const params = new URLSearchParams(location.search);
  const enabled = location.protocol === 'http:' && location.hostname === '127.0.0.1' && params.get('native') === '1';
  const browserHost = enabled && params.get('browser') === '1';
  const token = browserHost ? location.hash.slice(1) : '';
  if (browserHost) history.replaceState(null, '', location.pathname + location.search);
  async function browserCall(method, args) {
    if (!token) throw new Error('会话已结束，请重新打开客户端。');
    const response = await fetch('/api', {
      method: 'POST', credentials: 'omit', cache: 'no-store', redirect: 'error',
      headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + token },
      body: JSON.stringify({ method, args }), keepalive: method === 'disconnect',
    });
    if (!response.ok) throw new Error('本地请求未完成，请核实运行状态。');
    if (method === 'watch') return response.body.getReader();
    return response.json();
  }
  let timer = null;
  let polling = true;
  let inFlight = false;
  let signature = '', logSignature;
  const rowsOf = info => (info?.snapshot || info)?.logs;
  let revision = null;
  const bridge = { enabled, ready: false, info: null, error: '', connection: 0, submitted: null };
  window.HYOL_NATIVE = bridge;
  bridge.call = async (method, ...args) => {
    const api = window.pywebview?.api;
    const launch = ['start', 'check_window', 'detect_leaders'].includes(method);
    if ((launch && !bridge.ready) || (!browserHost && typeof api?.[method] !== 'function')) throw new Error('本地运行层尚未连接，请稍后重试。');
    if (launch && (bridge.info?.busy !== false || bridge.submitted)) throw new Error('当前操作尚未结束，请先停止并等待结束。');
    const result = browserHost ? await browserCall(method, args) : await api[method](...args);
    // Keep stop available if the first poll after a successful launch fails.
    if (launch && result?.ok) bridge.submitted = result;
    return result;
  };
  bridge.refresh = async (force = false) => {
    if (!enabled || inFlight) return;
    inFlight = true;
    const submitted = bridge.submitted;
    const cursor = force || submitted ? null : revision;
    try {
      let packet = browserHost || typeof window.pywebview?.api?.poll_state === 'function'
        ? await bridge.call('poll_state', cursor)
        : { state: await bridge.call('get_state') };
      if (!packet.state && cursor !== null && Number.isFinite(packet.elapsedSeconds)) {
        if (bridge.info.snapshot) bridge.info.snapshot.elapsedSeconds = packet.elapsedSeconds;
        return;
      }
      let logsChanged;
      if (packet.retained) {
        const previous = rowsOf(bridge.info);
        const keep = new Set(packet.retained);
        const rows = previous.filter(row => keep.has(row.id));
        if (rows.length === keep.size) {
          const target = packet.state.snapshot || packet.state;
          logsChanged = rows.length !== previous.length || target.logs.length !== 0;
          target.logs = logsChanged ? rows.concat(target.logs) : previous;
        } else {
          packet = await bridge.call('poll_state', null);
        }
      }
      const info = packet.state;
      if (!info || typeof info !== 'object' || (!('snapshot' in info) && typeof info.busy !== 'boolean')) throw new Error('运行状态暂未读取。');
      if (!polling || submitted !== bridge.submitted) return; // This poll predates a successful launch.
      // Retained rows are immutable. Only full replies need a content comparison.
      if (logsChanged === undefined) {
        const logs = JSON.stringify(rowsOf(info));
        logsChanged = logs !== (logSignature ?? JSON.stringify(rowsOf(bridge.info)));
        logSignature = logs;
      } else if (logsChanged) logSignature = undefined;
      const snapshot = info.snapshot && { ...info.snapshot, elapsedSeconds: null, logs: null };
      const next = JSON.stringify({ ...info, snapshot, logs: info.snapshot ? info.logs : null });
      revision = packet.revision ?? null;
      Object.assign(bridge, { ready: true, info, error: '', submitted: null });
      if (force || submitted || logsChanged || next !== signature) {
        signature = next;
        window.dispatchEvent(new CustomEvent('hyol-native-state', { detail: info }));
      }
    } catch (error) {
      revision = null;
      signature = '';
      bridge.ready = false;
      bridge.connection++;
      bridge.error = error.message || String(error);
      window.dispatchEvent(new CustomEvent('hyol-native-error', { detail: bridge.error }));
    } finally {
      inFlight = false;
    }
  };
  if (!enabled) return;
  const poll = async () => {
    await bridge.refresh();
    if (polling) timer = setTimeout(poll, 900);
  };
  let connection;
  async function watchBrowser() {
    try {
      connection = await browserCall('watch', []);
      if (!(await connection.read()).done && polling) {
        poll();
        while (polling) {
          if ((await connection.read()).done) break;
        }
      }
    } catch (_) {
      // A lost connection, including a server shutdown, ends this session.
    }
    if (!polling) return;
    polling = false;
    clearTimeout(timer);
    bridge.ready = false;
    bridge.connection++;
    bridge.error = '本机会话已结束，请重新打开客户端。';
    window.dispatchEvent(new CustomEvent('hyol-native-error', {detail:bridge.error}));
  }
  if (!browserHost) window.addEventListener('pywebviewready', () => bridge.refresh(true));
  window.addEventListener('pagehide', () => {
    polling = false;
    clearTimeout(timer);
    if (browserHost && connection) {
      connection.cancel().catch(() => {});
      browserCall('disconnect', []).catch(() => {});
    }
  }, { once: true });
  document.addEventListener('DOMContentLoaded', () => {
    document.title = '火影 OL · 本轮任务控制台';
    document.documentElement.dataset.runtime = 'native';
    const actions = document.querySelector('.demo-actions');
    if (actions) actions.style.display = 'none';
    const badge = document.querySelector('.demo-badge');
    if (badge) badge.textContent = browserHost ? '真实任务 · 关闭前请停止' : '本地任务运行';
    const note = document.querySelector('.demo-notice-text');
    if (note) note.textContent = '正在连接本地运行层；点击开始后才执行所选任务';
    const card = document.querySelector('.connection-card');
    if (card) card.innerHTML = '<span class="connection-dot"></span><div><strong>本地桌面客户端</strong><span>等待运行层连接</span></div>';
    if (browserHost) watchBrowser();
    else poll();
  });
})();
