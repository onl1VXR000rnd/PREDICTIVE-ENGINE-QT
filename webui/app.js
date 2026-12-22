/* PREDICTIVE ENGINE - WebUI controller (Phase 0: Foundation & Contracts).
   Vanilla JavaScript, no build step. All API paths are relative so the UI also
   works behind a local reverse proxy. */
'use strict';

(function () {
  // --------------------------------------------------------------- utilities
  const $ = (id) => document.getElementById(id);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

  function escapeHtml(value) {
    return String(value === null || value === undefined ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function fmtNum(value, digits) {
    if (value === null || value === undefined || Number.isNaN(Number(value))) return 'n/a';
    return Number(value).toFixed(digits === undefined ? 2 : digits);
  }

  function fmtPct(value, digits) {
    if (value === null || value === undefined || Number.isNaN(Number(value))) return 'n/a';
    return (Number(value) * 100).toFixed(digits === undefined ? 1 : digits) + '%';
  }

  function shortTime(iso) {
    if (!iso) return '-';
    const s = String(iso);
    return s.length >= 19 ? s.slice(11, 19) : s;
  }

  function fmtUptime(seconds) {
    const s = Math.max(0, Math.floor(Number(seconds) || 0));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const sec = s % 60;
    return (h > 0 ? h + 'h ' : '') + (h > 0 || m > 0 ? m + 'm ' : '') + sec + 's';
  }

  function fmtOffset(minutes) {
    const n = Number(minutes) || 0;
    const sign = n < 0 ? '-' : '+';
    const abs = Math.abs(n);
    return sign + String(Math.floor(abs / 60)).padStart(2, '0') + ':' + String(abs % 60).padStart(2, '0');
  }

  const ACTION_CLASS = {
    BUY: 'up', SELL: 'down', HOLD: 'neutral',
    WAIT_THROTTLE: 'warn', MARKET_CLOSED: 'info', INSUFFICIENT_DATA: 'error',
  };
  const STATUS_CLASS = {
    OK: 'ok', WAIT_THROTTLE: 'warn', MARKET_CLOSED: 'info', INSUFFICIENT_DATA: 'error',
  };
  const GATE_CLASS = { LONG: 'long', SHORT: 'short', WAIT: 'neutral' };
  const DIR_CLASS = { UP: 'up', DOWN: 'down', UNCERTAIN: 'neutral' };
  const TREND_CLASS = { BULLISH: 'up', BEARISH: 'down', NEUTRAL: 'neutral' };
  const OUTCOME_CLASS = { hit: 'ok', miss: 'error', timeout: 'warn', pending: 'info', none: 'neutral' };

  function badge(text, cls) {
    return '<span class="badge ' + escapeHtml(cls || 'neutral') + '">' + escapeHtml(text) + '</span>';
  }

  function outcomeBadge(outcome) {
    const value = outcome || 'none';
    return badge(value.toUpperCase(), OUTCOME_CLASS[value] || 'neutral');
  }

  function kvRows(rows) {
    return '<dl class="kv">' + rows.map((r) =>
      '<dt>' + escapeHtml(r[0]) + '</dt><dd>' + (r[2] === true ? r[1] : escapeHtml(r[1])) + '</dd>'
    ).join('') + '</dl>';
  }

  function skeleton(rows, cls) {
    let html = '<div class="skeleton-stack">';
    for (let i = 0; i < rows; i += 1) {
      html += '<div class="skeleton ' + (cls || '') + '"></div>';
    }
    return html + '</div>';
  }

  function stateBox(title, message, actionsHtml) {
    return '<div class="state"><div class="state-title">' + escapeHtml(title) + '</div>' +
      '<div>' + escapeHtml(message) + '</div>' +
      (actionsHtml ? '<div class="state-actions">' + actionsHtml + '</div>' : '') + '</div>';
  }

  function plannedNote(title, message) {
    return '<div class="planned-note"><strong>' + escapeHtml(title) + '</strong><span>' + escapeHtml(message) + '</span></div>';
  }

  function banner(kind, text, action, label) {
    const icon = kind === 'error' ? 'i-alert' : (kind === 'ok' ? 'i-check' : 'i-info');
    return '<div class="banner ' + kind + '" role="status"><svg class="icon" aria-hidden="true"><use href="vendor/icons/sprite.svg#' + icon + '"></use></svg>' +
      '<span class="banner-text">' + escapeHtml(text) + '</span>' +
      (action ? '<button class="btn btn-sm" type="button" data-action="' + escapeHtml(action) + '">' + escapeHtml(label || 'Retry') + '</button>' : '') + '</div>';
  }

  function errorText(err) {
    if (!err) return 'Unknown error';
    return (err.code ? err.code + ': ' : '') + (err.message || 'Request failed');
  }

  // ------------------------------------------------------------------ state
  const state = {
    activeTab: 'overview',
    status: null,
    statusError: null,
    statusLoading: false,
    settings: null,
    settingsError: null,
    settingsLoading: false,
    settingsDraft: null,
    settingsDirty: {},
    settingsFieldErrors: {},
    settingsSaving: false,
    showOptionalSources: false,
    restarting: false,
    templates: null,
    templatesError: null,
    templatesLoading: false,
    signal: null,
    signalError: null,
    signalLoading: false,
    marketState: null,
    marketStateError: null,
    marketStateLoading: false,
    evaluation: null,
    evaluationError: null,
    evaluationLoading: false,
    walkForward: null,
    forward: null,
    evalRun: null,
    evalRunTimer: null,
    evalStarting: false,
    overviewLoaded: false,
    overviewBusy: false,
    recentSignals: [],
    recentError: null,
    signals: { items: [], total: 0, limit: 50, offset: 0, loading: false, error: null, loaded: false },
    filters: { symbol: '', timeframe: '', status: '', action_label: '', template_id: '' },
    selectedSignalId: null,
    selectedSignal: null,
    detailTab: 'decision',
    detailLoading: false,
    detailError: null,
    settingsSection: 'general',
    brokerLoaded: false,
    profile: null,
    profileError: null,
    profileLoading: false,
    quality: null,
    qualityError: null,
    events: [],
    eventsPaused: false,
    logBuffer: [],
    sse: null,
    sseConnected: false,
    sseRetryTimer: null,
    logInitial: { loading: false, error: null, loaded: false },
  };

  // ------------------------------------------------------------------ API
  async function api(path, options) {
    const opts = options || {};
    const init = { method: opts.method || 'GET', cache: 'no-store', headers: {} };
    if (opts.body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(opts.body);
    }
    let res;
    try {
      res = await fetch(path, init);
    } catch (err) {
      return {
        ok: false, status: 0, data: null,
        error: { code: 'NETWORK_ERROR', message: 'Cannot reach the engine API. Is the server running?' },
      };
    }
    const text = await res.text();
    let data = null;
    let parseError = false;
    if (text) {
      try { data = JSON.parse(text); } catch (err) { parseError = true; }
    }
    if (res.ok) return { ok: true, status: res.status, data: data };
    let err = data && data.error ? data.error : null;
    if (!err) {
      err = {
        code: 'HTTP_' + res.status,
        message: parseError ? 'Server returned a non-JSON response (HTTP ' + res.status + ').'
          : 'Request failed with HTTP ' + res.status + '.',
      };
    }
    return { ok: false, status: res.status, data: data, error: err };
  }

  // ---------------------------------------------------------------- toast / modal
  function showToast(message, kind) {
    const stack = $('toasts');
    if (!stack) return;
    const el = document.createElement('div');
    el.className = 'toast ' + (kind || '');
    el.setAttribute('role', 'status');
    el.textContent = message;
    stack.appendChild(el);
    setTimeout(() => { if (el.parentNode) el.parentNode.removeChild(el); }, 4500);
  }

  function openModal(opts) {
    $('modal-title').textContent = opts.title || '';
    $('modal-body').innerHTML = opts.bodyHtml || '';
    const foot = $('modal-foot');
    foot.innerHTML = '';
    (opts.actions || []).forEach((act) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'btn' + (act.kind === 'danger' ? ' btn-danger' : '');
      btn.textContent = act.label;
      btn.addEventListener('click', () => {
        if (act.onClick) act.onClick();
        if (act.close !== false) closeModal();
      });
      foot.appendChild(btn);
    });
    $('modal').hidden = false;
  }

  function closeModal() {
    const modal = $('modal');
    if (modal) modal.hidden = true;
  }

  // ------------------------------------------------------------- chrome / status
  function setChip(id, text, stateName) {
    const chip = $(id);
    if (!chip) return;
    chip.dataset.state = stateName;
    const led = chip.querySelector('.led');
    if (led) led.className = 'led ' + stateName;
    const txt = chip.querySelector('[data-chip-text]');
    if (txt) txt.textContent = text;
  }

  function applyChrome() {
    const st = state.status;
    if (!st) {
      setChip('chip-engine', 'UNKNOWN', 'neutral');
      setChip('chip-ea', 'UNKNOWN', 'neutral');
      setChip('chip-feed', '-', 'neutral');
      $('sb-status').textContent = state.statusError ? 'API unreachable' : 'No data';
      $('sb-status-led').className = 'led ' + (state.statusError ? 'error' : 'neutral');
      return;
    }
    const running = !!(st.engine && st.engine.running);
    setChip('chip-engine', running ? 'RUNNING' : 'STOPPED', running ? 'ok' : 'warn');
    const eaOnline = !!(st.ea && st.ea.online);
    setChip('chip-ea', eaOnline ? 'ONLINE' : 'OFFLINE', eaOnline ? 'ok' : 'neutral');
    const feedName = (st.active && st.active.feed) ? String(st.active.feed).toUpperCase() : '-';
    const feedIsFixture = feedName.indexOf('FIXTURE') >= 0;
    setChip('chip-feed', feedName, feedIsFixture ? 'info' : 'ok');

    const btnStart = $('btn-start');
    const btnStop = $('btn-stop');
    if (btnStart) btnStart.disabled = running;
    if (btnStop) btnStop.disabled = !running;

    const sigStatus = st.status;
    const sbLed = $('sb-status-led');
    if (sigStatus) {
      $('sb-status').textContent = sigStatus;
      sbLed.className = 'led ' + (STATUS_CLASS[sigStatus] || 'neutral');
    } else {
      $('sb-status').textContent = eaOnline ? 'NO SIGNAL YET' : 'WAITING FOR EA';
      sbLed.className = 'led ' + (eaOnline ? 'info' : 'neutral');
    }

    const active = st.active || {};
    $('sb-context').textContent = active.symbol
      ? active.symbol + ' (' + (active.broker_symbol || active.symbol) + ') \u00b7 ' + active.timeframe + ' \u00b7 ' + active.template_id
      : '-';
    const hq = st.history_quality || {};
    const sync = st.sync || {};
    const bar = st.signal && st.signal.as_of_bar_close_utc
      ? shortTime(st.signal.as_of_bar_close_utc) + ' UTC'
      : (hq.last_bar_utc ? shortTime(hq.last_bar_utc) + ' UTC' : '-');
    $('sb-bar').textContent = 'Bar ' + bar;
    const eaAge = st.ea && st.ea.last_activity_age_seconds !== null && st.ea.last_activity_age_seconds !== undefined
      ? fmtNum(st.ea.last_activity_age_seconds, 1) + 's ago' : 'never';
    $('sb-ea').textContent = eaOnline ? 'EA ONLINE (' + eaAge + ')' : 'EA OFFLINE';
    const syncTxt = sync.mode && sync.mode !== 'none' ? ' · ' + String(sync.mode).toUpperCase() + ' +' + (sync.inserted || 0) : '';
    $('sb-feed').textContent = 'FEED ' + feedName + syncTxt +
      (hq.bars !== undefined ? ' · ' + hq.bars + ' bars' : '') +
      (hq.gaps ? ' · gaps ' + hq.gaps : '') +
      (hq.duplicates ? ' · dup ' + hq.duplicates : '');
    const ver = (st.service && st.service.version) || '-';
    const phase = (st.service && st.service.phase !== undefined) ? st.service.phase : 0;
    $('phase-badge').textContent = 'PHASE ' + phase;
    $('sb-version').textContent = 'v' + ver + ' / Phase ' + phase;
  }

  function updateClock() {
    const iso = new Date().toISOString();
    $('sb-clock').textContent = iso.slice(11, 19) + ' UTC';
  }

  async function loadStatus() {
    if (state.statusLoading) return { ok: false, status: 0, error: { code: 'BUSY', message: 'Status request already in flight.' } };
    state.statusLoading = true;
    const res = await api('api/v1/status');
    state.statusLoading = false;
    if (res.ok) {
      state.status = res.data;
      state.statusError = null;
    } else {
      state.statusError = res.error;
    }
    applyChrome();
    updateClock();
    updateFeedRestartChrome();

    if (state.activeTab === 'overview' && state.overviewLoaded && !state.overviewBusy) {
      const sig = state.status && state.status.signal;
      const currentId = state.signal ? state.signal.id : null;
      if (sig && sig.id !== currentId) {
        loadSignal().then(() => { if (state.activeTab === 'overview') renderOverview(); });
      } else if (!sig && state.signal) {
        state.signal = null;
        renderOverview();
      } else {
        renderQuality();
        renderMarket();
      }
    }
    if (state.activeTab === 'broker' && state.brokerLoaded) renderBroker();
    return res;
  }

  function syncTitlebar() {
    const st = state.settings;
    const status = state.status;
    const active = status && status.active ? status.active : {};
    const symbolSel = $('ctx-symbol');
    const tfSel = $('ctx-timeframe');
    const tplSel = $('ctx-template');
    if (!symbolSel || !tfSel || !tplSel) return;

    if (state.settings) {
      symbolSel.disabled = false;
      tfSel.disabled = false;
    }
    if (state.templates) tplSel.disabled = false;

    const curSymbol = (st && st.symbol && st.symbol.symbol) || active.symbol || 'XAUUSD';
    const curTf = (st && st.symbol && st.symbol.timeframe) || active.timeframe || 'M15';
    const curTpl = (st && st.strategy && st.strategy.template) || active.template_id || '';

    const symbols = ['XAUUSD', 'EURUSD', 'GBPUSD', 'USDJPY', 'AUDUSD', 'USDCAD', 'USDCHF', 'NZDUSD'];
    if (symbols.indexOf(curSymbol) < 0) symbols.push(curSymbol);
    if (symbolSel.dataset.populated !== '1') {
      symbolSel.innerHTML = symbols.map((s) => '<option value="' + escapeHtml(s) + '">' + escapeHtml(s) + '</option>').join('');
      symbolSel.dataset.populated = '1';
    }
    symbolSel.value = curSymbol;
    tfSel.value = curTf;

    const tpls = state.templates || [];
    const validTpls = tpls.filter((t) => t.valid);
    let tplHtml = '';
    validTpls.forEach((t) => {
      tplHtml += '<option value="' + escapeHtml(t.id) + '">' + escapeHtml(t.id + ' v' + t.version + ' (' + t.status + ')') + '</option>';
    });
    if (curTpl && !validTpls.some((t) => t.id === curTpl)) {
      tplHtml += '<option value="' + escapeHtml(curTpl) + '">' + escapeHtml(curTpl) + ' (not loaded)</option>';
    }
    if (!tplHtml) tplHtml = '<option value="">No template</option>';
    tplSel.innerHTML = tplHtml;
    tplSel.value = curTpl;
  }

  async function applyContextChange(mutator, label) {
    if (!state.settings) {
      showToast('Settings are not loaded yet.', 'warn');
      syncTitlebar();
      return;
    }
    const next = JSON.parse(JSON.stringify(state.settings));
    mutator(next);
    const res = await api('api/v1/settings', { method: 'PUT', body: next });
    if (!res.ok) {
      showToast('Update failed: ' + errorText(res.error), 'error');
      syncTitlebar();
      return;
    }
    state.settings = res.data.settings;
    if (!Object.keys(state.settingsDirty).length) {
      state.settingsDraft = settingsClone(state.settings);
      state.settingsFieldErrors = {};
    }
    syncTitlebar();
    showToast('Active context updated (' + label + '). Press Recompute to evaluate the new context.', 'ok');
    await loadStatus();
    if (state.activeTab === 'overview') {
      state.signal = null;
      await refreshOverview();
    } else if (state.activeTab === 'settings') {
      renderSettings();
    } else if (state.activeTab === 'signals') {
      state.signals.offset = 0;
      await loadSignals();
    }
  }

  // ------------------------------------------------------------- signal data
  async function loadSignal() {
    state.signalLoading = true;
    const res = await api('api/v1/signal');
    state.signalLoading = false;
    if (res.ok) {
      state.signal = res.data;
      state.signalError = null;
    } else if (res.status === 404 && res.error && res.error.code === 'NO_SIGNAL') {
      state.signal = null;
      state.signalError = null;
    } else {
      state.signalError = res.error;
    }
    return res;
  }

  async function loadRecentSignals() {
    const res = await api('api/v1/signals?limit=8');
    if (res.ok) {
      state.recentSignals = res.data.items || [];
      state.recentError = null;
    } else {
      state.recentError = res.error;
    }
    return res;
  }

  async function loadMarketState() {
    if (state.marketStateLoading) return;
    state.marketStateLoading = true;
    const res = await api('api/v1/market-state/latest');
    state.marketStateLoading = false;
    if (res.ok) {
      state.marketState = res.data;
      state.marketStateError = null;
    } else if (res.error && res.error.code === 'NO_MARKET_STATE') {
      state.marketState = null;
      state.marketStateError = null;
    } else {
      state.marketStateError = res.error;
    }
    renderMarket();
  }

  async function loadEvaluation() {
    if (state.evaluationLoading) return;
    state.evaluationLoading = true;
    if (state.activeTab === 'evaluation') renderEvaluation();
    const res = await api('api/v1/evaluation/summary');
    state.evaluationLoading = false;
    if (res.ok) {
      state.evaluation = res.data && res.data.available ? res.data.evaluation : null;
      state.walkForward = (res.data && res.data.walk_forward) || null;
      state.forward = (res.data && res.data.forward) || null;
      state.evalRun = (res.data && res.data.run) || null;
      state.evaluationError = null;
    } else {
      state.evaluationError = res.error;
    }
    scheduleEvalPoll();
    if (state.activeTab === 'evaluation') renderEvaluation();
  }

  function scheduleEvalPoll() {
    if (state.evalRunTimer) {
      clearTimeout(state.evalRunTimer);
      state.evalRunTimer = null;
    }
    const running = state.evalRun && state.evalRun.state === 'running';
    if (!running) return;
    state.evalRunTimer = setTimeout(async () => {
      state.evalRunTimer = null;
      await loadTemplates();
      await loadEvaluation();
    }, 900);
  }

  async function runEvaluation() {
    if (state.evalStarting) return;
    state.evalStarting = true;
    const res = await api('api/v1/evaluation/run', { method: 'POST' });
    state.evalStarting = false;
    if (res.ok) {
      state.evalRun = res.data && res.data.run ? res.data.run : { state: 'running', progress: 0, stage: 'starting' };
      showToast('Walk-forward evaluation started.', 'ok');
    } else if (res.error && res.error.code === 'EVALUATION_RUNNING') {
      showToast('Evaluation is already running; waiting for it to finish.', 'warn');
    } else {
      showToast('Evaluation failed to start: ' + errorText(res.error), 'error');
    }
    if (state.activeTab === 'evaluation') renderEvaluation();
    await loadEvaluation();
  }

  async function refreshOverview() {
    state.overviewLoaded = true;
    state.overviewBusy = true;
    if (!state.signal) renderDecision();
    if (!state.signal && !state.recentSignals.length) $('ov-recent').innerHTML = skeleton(5);
    await loadStatus();
    await loadSignal();
    await loadMarketState();
    await loadRecentSignals();
    state.overviewBusy = false;
    renderOverview();
  }

  function renderOverview() {
    renderDecision();
    renderChartNote();
    renderMarket();
    renderQuality();
    renderRisk();
    renderDiagnostics();
    renderRecent();
    renderOverviewEvents();
    const active = (state.status && state.status.active) || {};
    $('ov-template').textContent = active.template_id
      ? active.template_id + ' v' + (active.template_version || '?') + ' / ' + (active.timeframe || '')
      : '-';
  }

  function renderChartNote() {
    const el = $('ov-chart');
    if (!el) return;
    const active = (state.status && state.status.active) || {};
    const meta = el.closest('.panel') ? el.closest('.panel').querySelector('.panel-meta') : null;
    if (meta && active.timeframe) meta.textContent = active.timeframe;
    el.innerHTML = plannedNote(
      'Price chart arrives in Phase 2',
      'Phase 1 stores closed candles per symbol/timeframe in Parquet + DuckDB (see Broker & Data); candlestick rendering arrives in Phase 2.'
    );
  }

  function animateFills(root) {
    const fills = $$('.prob-fill[data-width]', root || document);
    const apply = () => fills.forEach((el) => { el.style.width = el.dataset.width + '%'; });
    if (typeof window.requestAnimationFrame === 'function') window.requestAnimationFrame(apply);
    else setTimeout(apply, 0);
  }

  function presetModelLabel(preset) {
    const p = preset || {};
    if (!p.model_id || p.model_id === 'stub_rule') return 'fallback: belum ada laporan validated';
    return p.model_id + '@' + (p.model_version || '-');
  }

  function renderDecision() {
    const el = $('ov-decision');
    if (!el) return;
    const res = state.signal;
    if (state.signalError) {
      el.innerHTML = banner('error', 'Signal request failed: ' + errorText(state.signalError), 'overview-retry');
      return;
    }
    if (!res) {
      if (state.signalLoading || !state.overviewLoaded) {
        el.innerHTML = skeleton(1, 'sk-gauge') + skeleton(3);
        return;
      }
      const active = (state.status && state.status.active) || {};
      el.innerHTML = stateBox(
        'No signal yet',
        'The engine waits for the next ' + (active.timeframe || 'M15') + ' bar close, or press Recompute to evaluate the latest closed bar.',
        '<button class="btn" type="button" data-action="recompute">Recompute</button>'
      );
      return;
    }
    const sig = res;
    const prob = sig.probability || {};
    const thetaDir = (state.settings && state.settings.decision && state.settings.decision.theta_dir) || 0.55;
    const thetaPct = Math.max(0, Math.min(100, thetaDir * 100));
    const actCls = ACTION_CLASS[sig.action_label] || 'neutral';
    const pUp = Number(prob.up) || 0;
    const pDn = Number(prob.down) || 0;
    const pNe = Number(prob.neutral) || 0;

    function probRow(label, value, cls, threshold) {
      return '<div class="prob-row"><span>' + label + '</span>' +
        '<div class="prob-track">' +
        (threshold ? '<span class="prob-band" style="left:' + thetaPct.toFixed(1) + '%;width:' + (100 - thetaPct).toFixed(1) + '%" title="threshold band (' + thetaDir + ' .. 1.00)"></span>' : '') +
        '<div class="prob-fill ' + cls + '" data-width="' + (value * 100).toFixed(1) + '"></div>' +
        (threshold ? '<span class="prob-threshold" style="left:' + thetaPct.toFixed(1) + '%" title="theta_dir = ' + thetaDir + '"></span>' : '') +
        '</div><span class="prob-value">' + fmtPct(value) + '</span></div>';
    }

    const preset = sig.preset || {};
    let html = '';
    if (sig.provisional) {
      html += banner('warn', (sig.provisional_label || 'PROVISIONAL — belum tervalidasi') +
        ': baseline direction shown without a VALIDATED walk-forward report; probability and EV are reported as-is.');
    }
    html += '<div class="gauge-label">ACTION LABEL' + (sig.provisional ? ' — ' + escapeHtml(sig.provisional_label || 'PROVISIONAL — belum tervalidasi') : '') + '</div>';
    html += '<div class="gauge-action ' + actCls + '">' + escapeHtml(sig.action_label) + '</div>';
    html += '<div class="gauge-sub">' +
      badge('GATE ' + sig.gate, GATE_CLASS[sig.gate]) +
      badge('DIR ' + sig.direction, DIR_CLASS[sig.direction]) +
      badge('TREND ' + sig.trend_regime, TREND_CLASS[sig.trend_regime]) +
      badge('VERDICT ' + (sig.verdict || 'N/A'), sig.verdict === 'VALIDATED' ? 'ok' : (sig.verdict === 'REJECTED' ? 'error' : 'warn')) +
      badge('STATUS ' + sig.status, STATUS_CLASS[sig.status]) +
      (sig.provisional ? badge(sig.provisional_label || 'PROVISIONAL — belum tervalidasi', 'warn') : '') + '</div>';
    const sigBlockers = Array.isArray(sig.blockers) ? sig.blockers : [];
    if (sigBlockers.length) {
      html += '<ul class="status-reasons">' + sigBlockers.map((b) =>
        '<li><strong>' + escapeHtml(b.code) + '</strong> &mdash; ' + escapeHtml(b.message) + '</li>').join('') + '</ul>';
    }
    html += '<div class="prob-bars">' +
      probRow('UP', pUp, 'up', true) +
      probRow('DOWN', pDn, 'down', true) +
      probRow('NEUT', pNe, 'neutral', false) + '</div>';

    const evNet = sig.ev_net ? fmtNum(sig.ev_net.pips, 2) + ' pips (cost ' + fmtNum(sig.ev_net.cost_pips, 2) + ')' : 'n/a (Phase 0 stub)';
    const expMove = sig.expected_move ? fmtNum(sig.expected_move.pips, 2) + ' pips' : 'n/a';
    const rows = [
      ['Status', sig.status],
      ['Confidence', fmtPct(sig.confidence)],
      ['EV net', evNet],
      ['P(TP before SL)', sig.p_tp_before_sl === null || sig.p_tp_before_sl === undefined ? 'n/a' : fmtPct(sig.p_tp_before_sl)],
      ['Expected move', expMove],
      ['Verdict', (sig.verdict || 'N/A') + (sig.provisional ? ' — ' + (sig.provisional_label || 'PROVISIONAL — belum tervalidasi') : '')],
      ['Signal policy', sig.signal_policy || 'validated_only'],
      ['Model', presetModelLabel(preset) + ' / ' + (preset.template_id || '-') + '@' + (preset.template_version || '-')],
      ['Bar close', sig.as_of_bar_close_utc || '-'],
      ['Expires', sig.expires_at_utc || '-'],
      ['Generated', sig.generated_utc || '-'],
      ['Data hash', sig.data_hash ? sig.data_hash.slice(0, 23) + '...' : '-'],
    ];
    html += kvRows(rows);

    if (sig.status !== 'OK' && Array.isArray(sig.status_reasons) && sig.status_reasons.length) {
      html += '<ul class="status-reasons">' + sig.status_reasons.map((r) => '<li>' + escapeHtml(r) + '</li>').join('') + '</ul>';
    }
    if (Array.isArray(sig.reasons) && sig.reasons.length) {
      html += '<p class="block-title" style="margin-top:var(--sp-3)">Reasons</p><ul class="reasons-list">' +
        sig.reasons.map((r) => '<li>' + escapeHtml(r) + '</li>').join('') + '</ul>';
    }
    el.innerHTML = html;
    animateFills(el);
  }

  function sparklineSvg(series, key, color) {
    const points = (series || []).map((p) => (typeof p[key] === 'number' ? p[key] : null));
    const valid = points.filter((v) => v !== null);
    if (valid.length < 2) return '';
    const min = Math.min.apply(null, valid);
    const max = Math.max.apply(null, valid);
    const span = (max - min) || 1;
    const w = 260;
    const h = 54;
    const coords = [];
    points.forEach((v, i) => {
      if (v === null) return;
      const x = (i / Math.max(1, points.length - 1)) * w;
      const y = h - ((v - min) / span) * (h - 6) - 3;
      coords.push(x.toFixed(1) + ',' + y.toFixed(1));
    });
    return '<svg viewBox="0 0 ' + w + ' ' + h + '" role="img" aria-label="' + escapeHtml(key) + ' sparkline" style="width:100%;height:54px;display:block">' +
      '<polyline fill="none" stroke="' + color + '" stroke-width="1.5" points="' + coords.join(' ') + '"/></svg>';
  }

  function regimeProbRow(label, value, cls) {
    const v = Math.max(0, Math.min(1, Number(value) || 0));
    return '<div class="prob-row"><span>' + label + '</span>' +
      '<div class="prob-track"><div class="prob-fill ' + cls + '" data-width="' + (v * 100).toFixed(1) + '"></div></div>' +
      '<span class="prob-value">' + fmtPct(v) + '</span></div>';
  }

  function renderMarket() {
    const el = $('ov-market');
    if (!el) return;
    const st = state.status;
    if (!st) {
      el.innerHTML = state.statusError ? banner('error', 'Status request failed: ' + errorText(state.statusError), 'overview-retry') : skeleton(4);
      return;
    }
    const market = st.market;
    let html = '';
    if (market) {
      html += kvRows([
        ['Market', market.open ? 'OPEN' : 'CLOSED'],
        ['Sessions source', market.sessions_source],
        ['Broker GMT offset', fmtOffset(market.gmt_offset_minutes)],
        ['Session windows', String(market.windows)],
      ]);
    }
    const ms = state.marketState;
    if (state.marketStateError) {
      html += '<div style="margin-top:var(--sp-3)">' + banner('error', 'Market state request failed: ' + errorText(state.marketStateError), 'overview-retry') + '</div>';
      el.innerHTML = html;
      return;
    }
    if (!ms) {
      html += '<div style="margin-top:var(--sp-3)">' + plannedNote(
        'No L1 market state yet',
        'Press Recompute or wait for the next bar close. EWMA, GJR-GARCH, HMM 3-state and Kalman trend run on closed bars only.'
      ) + '</div>';
      el.innerHTML = html;
      return;
    }
    const vol = ms.volatility || {};
    const reg = ms.regime || {};
    const trend = ms.trend || {};
    const methodLabel = vol.method === 'gjr_garch' ? 'GJR-GARCH(1,1)' : (vol.method === 'ewma' ? 'EWMA (fallback)' : '-');
    html += '<p class="block-title" style="margin-top:var(--sp-3)">L1 Market State</p>';
    html += kvRows([
      ['As of bar close', ms.as_of_bar_close_utc || '-'],
      ['Volatility model', methodLabel],
      ['Sigma forecast (' + (vol.horizon_bars || 0) + ' bars)', vol.forecast_sigma_pips !== undefined ? fmtNum(vol.forecast_sigma_pips, 2) + ' pips' : '-'],
      ['Annualized vol', vol.annualized_pct !== undefined ? fmtNum(vol.annualized_pct, 2) + '%' : '-'],
      ['Regime', reg.label ? String(reg.label).toUpperCase() : '-'],
      ['Kalman level', trend.kalman_level !== undefined ? fmtNum(trend.kalman_level, 3) : '-'],
      ['Kalman slope', trend.kalman_slope_pips_per_bar !== undefined ? fmtNum(trend.kalman_slope_pips_per_bar, 4) + ' pips/bar' : '-'],
      ['Trend z-score', trend.z_score !== undefined ? fmtNum(trend.z_score, 2) : '-'],
      ['Trend regime', ms.trend_regime || 'NEUTRAL'],
    ]);
    if (reg.label) {
      html += '<p class="block-title" style="margin-top:var(--sp-3)">Regime probabilities (HMM)</p>' +
        regimeProbRow('Calm', reg.calm, 'up') +
        regimeProbRow('Active', reg.active, 'neutral') +
        regimeProbRow('Stress', reg.stress, 'down');
    }
    const series = ms.series || [];
    if (series.length >= 2) {
      const sigmaSeries = series.map((p) => Object.assign({}, p, {
        sigma: (typeof p.garch_sigma_pips === 'number') ? p.garch_sigma_pips : p.ewma_sigma_pips,
      }));
      html += '<p class="block-title" style="margin-top:var(--sp-3)">Sigma forecast sparkline (pips, last ' + series.length + ' bars)</p>' +
        sparklineSvg(sigmaSeries, 'sigma', '#4ade80');
      const regimeStrip = series.map((p) => {
        const label = p.regime || '';
        const color = label === 'stress' ? '#f87171' : (label === 'calm' ? '#4ade80' : '#fbbf24');
        return '<span title="' + escapeHtml((p.bar_close_utc || '') + ' ' + label + ' sigma=' + (p.garch_sigma_pips || p.ewma_sigma_pips || '-')) + '" style="display:inline-block;width:5px;height:12px;background:' + color + ';margin-right:1px"></span>';
      }).join('');
      html += '<div style="margin-top:4px" aria-label="Regime history">' + regimeStrip + '</div>';
    }
    el.innerHTML = html;
    animateFills(el);
  }

  function historyQualityHtml(st) {
    const hq = (st && st.history_quality) || {};
    const sync = (st && st.sync) || {};
    const active = (st && st.active) || {};
    const syncText = sync.mode && sync.mode !== 'none'
      ? sync.mode + ' · fetched ' + (sync.fetched || 0) + ' · inserted ' + (sync.inserted || 0) +
        ' · dup ' + (sync.duplicates || 0) + (sync.error ? ' · error ' + sync.error : '')
      : '-';
    return '<p class="block-title" style="margin-top:var(--sp-3)">History (Parquet + DuckDB)</p>' + kvRows([
      ['Series', (active.symbol || '-') + ' / ' + (active.timeframe || '-')],
      ['Bars stored', hq.bars !== undefined ? String(hq.bars) : '-'],
      ['Gaps', hq.gaps !== undefined ? String(hq.gaps) : '-'],
      ['Duplicates', hq.duplicates !== undefined ? String(hq.duplicates) : '-'],
      ['Coverage', hq.coverage_pct !== undefined ? fmtNum(hq.coverage_pct, 2) + '%' : '-'],
      ['First bar', hq.first_bar_utc || '-'],
      ['Last bar', hq.last_bar_utc || '-'],
      ['Last sync', syncText],
    ]);
  }

  function renderQuality() {
    const el = $('ov-quality');
    const meta = $('ov-quality-meta');
    const st = state.status;
    if (!el) return;
    const dq = (st && st.data_quality) || (state.signal && state.signal.data_quality) || null;
    const lastCycle = st && st.engine && st.engine.last_cycle_utc ? shortTime(st.engine.last_cycle_utc) + ' UTC' : '-';
    const hq = (st && st.history_quality) || {};
    if (meta) meta.textContent = dq
      ? 'Feed ' + String((st.active && st.active.feed) || '-').toUpperCase() + ' · ' + (hq.bars || 0) + ' bars · Cycle ' + lastCycle
      : '-';
    const errorBanner = state.statusError && st
      ? banner('warn', 'Status refresh failed; showing last known state (' + errorText(state.statusError) + ').', 'overview-retry') : '';
    if (!dq) {
      if (!st && state.statusError) {
        el.innerHTML = banner('error', 'Status request failed: ' + errorText(state.statusError), 'overview-retry');
        return;
      }
      if (!st) {
        el.innerHTML = skeleton(4);
        return;
      }
      el.innerHTML = stateBox('No gate evaluation yet', 'Press Recompute on the toolbar to run the first status-gate evaluation.');
      return;
    }
    el.innerHTML = errorBanner + gateListHtml(dq, st && st.status) + historyQualityHtml(st);
  }

  function renderDiagnostics() {
    const el = $('ov-diagnostics');
    const meta = $('ov-diagnostics-meta');
    if (!el) return;
    const st = state.status;
    if (!st) {
      if (meta) meta.textContent = '-';
      el.innerHTML = skeleton(2);
      return;
    }
    const items = Array.isArray(st.diagnostics) ? st.diagnostics : [];
    if (meta) meta.textContent = items.length ? items.length + ' item' + (items.length === 1 ? '' : 's') : 'No issues';
    if (!items.length) {
      el.innerHTML = stateBox('All clear', 'No known problems detected for the active context.');
      return;
    }
    el.innerHTML = '<ul class="diag-list">' + items.map((it) => {
      const sev = String(it.severity || 'INFO').toLowerCase();
      return '<li class="diag-item sev-' + escapeHtml(sev) + '">' +
        '<span class="diag-sev">' + escapeHtml(String(it.severity || 'INFO')) + '</span>' +
        '<div class="diag-body">' +
        '<div class="diag-title">' + escapeHtml(String(it.title || '')) + '</div>' +
        (it.detail ? '<div class="diag-detail">' + escapeHtml(String(it.detail)) + '</div>' : '') +
        (it.fix ? '<div class="diag-fix">Fix: ' + escapeHtml(String(it.fix)) + '</div>' : '') +
        '</div></li>';
    }).join('') + '</ul>';
  }

  function gateListHtml(dq, sigStatus) {
    const spreadLimit = state.settings && state.settings.risk ? state.settings.risk.spread_max_pips : null;
    const items = [
      ['Fresh', dq.fresh ? 'YES' : 'NO', dq.fresh ? 'ok' : 'bad'],
      ['Bars', dq.bars_available + ' / ' + dq.bars_required, dq.bars_available >= dq.bars_required ? 'ok' : 'bad'],
      ['Spread', fmtNum(dq.spread_pips, 2) + ' pips' + (spreadLimit !== null ? ' / max ' + fmtNum(spreadLimit, 2) : ''),
        dq.spread_ok ? 'ok' : 'warn'],
      ['EA', dq.ea_online ? 'ONLINE' : 'OFFLINE', dq.ea_online ? 'ok' : 'bad'],
      ['Age', fmtNum(dq.age_seconds, 1) + ' s', 'ok'],
    ];
    if (Array.isArray(dq.missing) && dq.missing.length) {
      items.push(['Missing', dq.missing.join(', '), 'bad']);
    }
    if (sigStatus) {
      items.push(['Status', sigStatus, STATUS_CLASS[sigStatus] === 'ok' ? 'ok' : (STATUS_CLASS[sigStatus] === 'info' ? 'warn' : 'bad')]);
    }
    return '<div class="gate-list">' + items.map((it) =>
      '<div class="gate-item ' + it[2] + '"><span class="gate-key">' + escapeHtml(it[0]) + '</span>' +
      '<span class="gate-val">' + escapeHtml(it[1]) + '</span></div>'
    ).join('') + '</div>';
  }

  function renderRisk() {
    const el = $('ov-risk');
    if (!el) return;
    if (state.signalError) {
      el.innerHTML = banner('error', 'Signal request failed: ' + errorText(state.signalError), 'overview-retry');
      return;
    }
    if (!state.overviewLoaded && !state.signal) {
      el.innerHTML = skeleton(3);
      return;
    }
    const sig = state.signal;
    const risk = sig && sig.risk ? sig.risk : null;
    if (!risk) {
      el.innerHTML = '<div class="planned-note">No risk estimate yet. The L5 risk layer runs when status is OK and the EA snapshot supplies equity and pip value.</div>';
      return;
    }
    let html = kvRows([
      ['Suggested lot', fmtNum(risk.suggested_lot, 2) + ' lot'],
      ['Risk per trade', fmtNum(risk.risk_pct, 2) + '% equity'],
      ['Stop distance', fmtNum(risk.stop_distance_pips, 1) + ' pips'],
      ['Take profit', fmtNum(risk.take_profit_pips, 1) + ' pips'],
      ['P(drawdown breach)', fmtPct(risk.p_drawdown_breach, 1)],
      ['Expected shortfall 95%', fmtNum(risk.expected_shortfall_pips, 1) + ' pips'],
    ]);
    html += '<p class="risk-note">Advisory only: a sizing estimate from Monte Carlo paths, not an execution instruction. The EA never places orders automatically.</p>';
    el.innerHTML = html;
  }

  function renderRecent() {
    const el = $('ov-recent');
    const meta = $('ov-recent-meta');
    if (!el) return;
    if (meta) meta.innerHTML = '<button class="btn btn-sm" type="button" data-tab-jump="signals">Open Signals</button>';
    if (state.recentError) {
      el.innerHTML = '<div style="padding:var(--sp-3)">' + banner('error', 'Recent signals failed: ' + errorText(state.recentError), 'overview-retry') + '</div>';
      return;
    }
    if (!state.overviewLoaded) {
      el.innerHTML = skeleton(5);
      return;
    }
    const items = state.recentSignals || [];
    if (!items.length) {
      el.innerHTML = stateBox('No signals yet', 'Signals appear here after the first evaluation of a closed bar.');
      return;
    }
    let html = '<table class="data-table"><thead><tr>' +
      '<th>TIME (UTC)</th><th>ACTION</th><th>GATE</th><th>DIR</th><th class="num">P_UP</th><th class="num">P_DN</th>' +
      '<th>STATUS</th><th>OUT</th><th>TEMPLATE</th></tr></thead><tbody>';
    items.forEach((s) => {
      html += '<tr data-signal-id="' + escapeHtml(s.id) + '" tabindex="0">' +
        '<td>' + escapeHtml(shortTime(s.as_of_bar_close_utc)) + '</td>' +
        '<td>' + badge(s.action_label, ACTION_CLASS[s.action_label]) + '</td>' +
        '<td>' + badge(s.gate, GATE_CLASS[s.gate]) + '</td>' +
        '<td>' + badge(s.direction, DIR_CLASS[s.direction]) + '</td>' +
        '<td class="num">' + fmtNum(s.probability && s.probability.up, 2) + '</td>' +
        '<td class="num">' + fmtNum(s.probability && s.probability.down, 2) + '</td>' +
        '<td>' + escapeHtml(s.status) + '</td>' +
        '<td>' + outcomeBadge(s.outcome) + '</td>' +
        '<td>' + escapeHtml(s.template_id || '-') + '</td>' +
        '</tr>';
    });
    html += '</tbody></table>';
    el.innerHTML = html;
  }

  function renderOverviewEvents() {
    const el = $('ov-events');
    const meta = $('ov-events-meta');
    if (!el) return;
    if (meta) meta.innerHTML = '<button class="btn btn-sm" type="button" data-tab-jump="logs">Open Logs</button>';
    const events = state.events.slice(-12).reverse();
    if (!events.length) {
      el.innerHTML = stateBox('No events yet', 'Engine events (start, signals, EA handshakes) stream here in real time.');
      return;
    }
    el.innerHTML = events.map((ev) => {
      const lvlCls = 'lvl-' + String(ev.level || 'info').toLowerCase();
      return '<div class="event-mini" title="' + escapeHtml(ev.message) + '">' +
        '<span class="ev-time">' + escapeHtml(shortTime(ev.ts)) + '</span>' +
        '<span class="' + lvlCls + '">' + escapeHtml(ev.level) + '</span>' +
        '<span class="ev-msg"><span class="ev-type">' + escapeHtml(ev.type) + '</span> ' + escapeHtml(ev.message) + '</span>' +
        '</div>';
    }).join('');
  }

  // ------------------------------------------------------------- Signals tab
  function populateSignalFilters() {
    const st = state.settings;
    const active = (state.status && state.status.active) || {};
    const symbolSel = $('sig-f-symbol');
    if (symbolSel) {
      const cur = symbolSel.value;
      const symbols = ['XAUUSD', 'EURUSD', 'GBPUSD', 'USDJPY', 'AUDUSD', 'USDCAD', 'USDCHF', 'NZDUSD'];
      const actSym = (st && st.symbol && st.symbol.symbol) || active.symbol;
      if (actSym && symbols.indexOf(actSym) < 0) symbols.unshift(actSym);
      symbolSel.innerHTML = '<option value="">Symbol: all</option>' +
        symbols.map((s) => '<option value="' + escapeHtml(s) + '">' + escapeHtml(s) + '</option>').join('');
      symbolSel.value = cur;
    }
    const tplSel = $('sig-f-template');
    if (tplSel) {
      const cur = tplSel.value;
      const items = state.templates || [];
      tplSel.innerHTML = '<option value="">Template: all</option>' + items.map((t) =>
        '<option value="' + escapeHtml(t.id) + '">' + escapeHtml(t.id + ' v' + t.version) + '</option>').join('');
      tplSel.value = cur;
    }
  }

  function readFilters() {
    state.filters = {
      symbol: $('sig-f-symbol') ? $('sig-f-symbol').value : '',
      timeframe: $('sig-f-timeframe') ? $('sig-f-timeframe').value : '',
      status: $('sig-f-status') ? $('sig-f-status').value : '',
      action_label: $('sig-f-action') ? $('sig-f-action').value : '',
      template_id: $('sig-f-template') ? $('sig-f-template').value : '',
    };
  }

  async function loadSignals() {
    populateSignalFilters();
    const params = new URLSearchParams();
    params.set('limit', String(state.signals.limit));
    params.set('offset', String(state.signals.offset));
    Object.keys(state.filters).forEach((k) => {
      if (state.filters[k]) params.set(k, state.filters[k]);
    });
    state.signals.loading = true;
    state.signals.error = null;
    renderSignalsTable();
    const res = await api('api/v1/signals?' + params.toString());
    state.signals.loading = false;
    state.signals.loaded = true;
    if (res.ok) {
      state.signals.items = res.data.items || [];
      state.signals.total = res.data.total || 0;
    } else {
      state.signals.error = res.error;
    }
    renderSignalsTable();
  }

  function renderSignalsTable() {
    const el = $('sig-table');
    const pager = $('sig-pager');
    const prev = $('sig-prev');
    const next = $('sig-next');
    if (!el) return;
    const sg = state.signals;
    const start = sg.total ? sg.offset + 1 : 0;
    const end = sg.offset + sg.items.length;
    if (pager) pager.textContent = sg.loaded ? start + '\u2013' + end + ' / ' + sg.total : '-';
    if (prev) prev.disabled = sg.loading || sg.offset <= 0;
    if (next) next.disabled = sg.loading || sg.offset + sg.limit >= sg.total;

    if (sg.loading && !sg.loaded) {
      el.innerHTML = '<div style="padding:var(--sp-3)">' + skeleton(8) + '</div>';
      return;
    }
    if (sg.error) {
      el.innerHTML = '<div style="padding:var(--sp-3)">' + banner('error', 'Signals request failed: ' + errorText(sg.error), 'signals-retry') + '</div>';
      return;
    }
    if (!sg.items.length) {
      el.innerHTML = stateBox('No signals found', 'No signals match the current filter. Clear the filters or press Recompute.',
        '<button class="btn" type="button" data-action="signals-clear">Clear filters</button>');
      return;
    }
    let html = '<table class="data-table"><thead><tr>' +
      '<th>TIME (UTC)</th><th>ACTION</th><th>GATE</th><th>DIR</th><th>TREND</th>' +
      '<th class="num">P_UP</th><th class="num">P_DN</th><th class="num">CONF</th>' +
      '<th>STATUS</th><th>OUT</th><th>TEMPLATE</th></tr></thead><tbody>';
    sg.items.forEach((s) => {
      const sel = s.id === state.selectedSignalId ? ' selected' : '';
      html += '<tr data-signal-id="' + escapeHtml(s.id) + '" tabindex="0" class="' + sel.trim() + '">' +
        '<td>' + escapeHtml(shortTime(s.as_of_bar_close_utc)) + '</td>' +
        '<td>' + badge(s.action_label, ACTION_CLASS[s.action_label]) + '</td>' +
        '<td>' + badge(s.gate, GATE_CLASS[s.gate]) + '</td>' +
        '<td>' + badge(s.direction, DIR_CLASS[s.direction]) + '</td>' +
        '<td>' + badge(s.trend_regime, TREND_CLASS[s.trend_regime]) + '</td>' +
        '<td class="num">' + fmtNum(s.probability && s.probability.up, 2) + '</td>' +
        '<td class="num">' + fmtNum(s.probability && s.probability.down, 2) + '</td>' +
        '<td class="num">' + fmtPct(s.confidence, 0) + '</td>' +
        '<td>' + escapeHtml(s.status) + '</td>' +
        '<td>' + outcomeBadge(s.outcome) + '</td>' +
        '<td>' + escapeHtml(s.template_id || '-') + '</td>' +
        '</tr>';
    });
    html += '</tbody></table>';
    el.innerHTML = html;
  }

  async function selectSignal(id) {
    state.selectedSignalId = id;
    state.selectedSignal = null;
    state.detailError = null;
    state.detailLoading = true;
    renderSignalsTable();
    renderDetail();
    const res = await api('api/v1/signals/' + encodeURIComponent(id));
    if (state.selectedSignalId !== id) return;
    state.detailLoading = false;
    if (res.ok) {
      state.selectedSignal = res.data;
      state.detailError = null;
    } else {
      state.detailError = res.error;
    }
    renderDetail();
  }

  function kvBlock(obj, skip) {
    if (!obj || typeof obj !== 'object') return '';
    const rows = [];
    Object.keys(obj).forEach((k) => {
      if (skip && skip.indexOf(k) >= 0) return;
      const v = obj[k];
      let text;
      if (v === null || v === undefined) text = 'null';
      else if (typeof v === 'object') text = JSON.stringify(v);
      else if (typeof v === 'boolean') text = v ? 'true' : 'false';
      else text = String(v);
      rows.push([k, text]);
    });
    return kvRows(rows);
  }

  function renderDetail() {
    const el = $('sig-detail');
    const idEl = $('sig-detail-id');
    if (!el) return;
    if (idEl) idEl.textContent = state.selectedSignalId || '-';
    $$('[data-detail-tab]').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.detailTab === state.detailTab);
    });
    if (state.detailError) {
      el.innerHTML = banner('error', 'Signal detail failed: ' + errorText(state.detailError), 'signals-retry');
      return;
    }
    if (state.detailLoading) {
      el.innerHTML = skeleton(6);
      return;
    }
    const sig = state.selectedSignal;
    if (!sig) {
      el.innerHTML = stateBox('No signal selected', 'Select a signal row to inspect its decision, reasons and raw JSON.');
      return;
    }
    if (state.detailTab === 'reasons') {
      let html = '';
      if (sig.provisional) {
        html += banner('warn', (sig.provisional_label || 'PROVISIONAL — belum tervalidasi') +
          ': baseline direction shown without a VALIDATED walk-forward report; probability and EV are reported as-is.');
      }
      html += '<p class="block-title">Verdict</p>' + kvRows([
        ['verdict', sig.verdict || 'N/A'],
        ['signal_policy', sig.signal_policy || 'validated_only'],
        ['provisional', sig.provisional ? (sig.provisional_label || 'PROVISIONAL — belum tervalidasi') : 'no'],
      ]);
      if (sig.status !== 'OK' && Array.isArray(sig.status_reasons) && sig.status_reasons.length) {
        html += '<p class="block-title">Status reasons</p><ul class="status-reasons">' +
          sig.status_reasons.map((r) => '<li>' + escapeHtml(r) + '</li>').join('') + '</ul>';
      }
      const blockers = Array.isArray(sig.blockers) ? sig.blockers : [];
      if (blockers.length) {
        html += '<p class="block-title" style="margin-top:var(--sp-3)">Blockers</p><ul class="status-reasons">' +
          blockers.map((b) => '<li><strong>' + escapeHtml(b.code) + '</strong> &mdash; ' + escapeHtml(b.message) + '</li>').join('') + '</ul>';
      }
      html += '<p class="block-title" style="margin-top:var(--sp-3)">Decision reasons</p>';
      if (Array.isArray(sig.reasons) && sig.reasons.length) {
        html += '<ul class="reasons-list">' + sig.reasons.map((r) => '<li>' + escapeHtml(r) + '</li>').join('') + '</ul>';
      } else {
        html += '<div class="planned-note">No reasons recorded.</div>';
      }
      const diag = sig.diagnostics || {};
      const pdiag = diag.probability || {};
      html += '<p class="block-title" style="margin-top:var(--sp-3)">Diagnostics</p>' + kvRows([
        ['features_version', diag.features_version || 'n/a'],
        ['latency_ms', diag.latency_ms !== undefined ? String(diag.latency_ms) : 'n/a'],
        ['probability_source', pdiag.source || 'n/a'],
        ['theta_dir', pdiag.theta_dir !== undefined ? String(pdiag.theta_dir) : 'n/a'],
        ['p_meta / p_fav', (pdiag.p_meta !== null && pdiag.p_meta !== undefined ? fmtNum(pdiag.p_meta, 4) : 'n/a') +
          ' / ' + (pdiag.p_fav !== null && pdiag.p_fav !== undefined ? fmtNum(pdiag.p_fav, 4) : 'n/a')],
        ['passes_theta_dir', pdiag.passes_theta_dir === undefined ? 'n/a' : (pdiag.passes_theta_dir ? 'yes' : 'no')],
        ['meta_skipped_reason', pdiag.meta_skipped_reason || 'none'],
        ['notes', Array.isArray(diag.notes) ? diag.notes.join(', ') : 'none'],
      ]);
      el.innerHTML = html;
      return;
    }
    if (state.detailTab === 'json') {
      const pretty = JSON.stringify(sig, null, 2);
      el.innerHTML = '<div class="detail-actions">' +
        '<button class="btn btn-sm" type="button" data-action="detail-copy">Copy JSON</button>' +
        '<button class="btn btn-sm" type="button" data-action="detail-download">Download JSON</button></div>' +
        '<pre class="json-view">' + escapeHtml(pretty) + '</pre>';
      return;
    }
    const prob = sig.probability || {};
    const preset = sig.preset || {};
    const dq = sig.data_quality || {};
    const rows = [
      ['id', sig.id],
      ['schema_version', sig.schema_version],
      ['idempotency_key', sig.idempotency_key],
      ['symbol / broker', sig.symbol + ' / ' + sig.broker_symbol],
      ['timeframe', sig.timeframe],
      ['status', sig.status],
      ['action_label', sig.action_label],
      ['action', sig.action],
      ['gate', sig.gate],
      ['verdict', sig.verdict || 'N/A'],
      ['signal_policy', sig.signal_policy || 'validated_only'],
      ['provisional', sig.provisional ? (sig.provisional_label || 'PROVISIONAL — belum tervalidasi') : 'no'],
      ['blockers', Array.isArray(sig.blockers) && sig.blockers.length
        ? sig.blockers.map((b) => b.code).join(', ')
        : 'none'],
      ['direction', sig.direction],
      ['trend_regime', sig.trend_regime],
      ['probability', 'up ' + fmtNum(prob.up, 3) + ' / down ' + fmtNum(prob.down, 3) + ' / neutral ' + fmtNum(prob.neutral, 3)],
      ['probability source', ((sig.diagnostics || {}).probability || {}).source || 'n/a'],
      ['confidence', fmtPct(sig.confidence)],
      ['horizon', sig.horizon_bars + ' bars (' + sig.horizon_minutes + ' min)'],
      ['preset', (preset.template_id || '-') + '@' + (preset.template_version || '-') + ' / ' + presetModelLabel(preset)],
      ['bar open UTC', sig.as_of_bar_open_utc],
      ['bar close UTC', sig.as_of_bar_close_utc],
      ['broker time', sig.broker_time],
      ['generated UTC', sig.generated_utc],
      ['expires UTC', sig.expires_at_utc],
      ['ev_net', sig.ev_net ? JSON.stringify(sig.ev_net) : 'null'],
      ['p_tp_before_sl', sig.p_tp_before_sl === null || sig.p_tp_before_sl === undefined ? 'null' : String(sig.p_tp_before_sl)],
      ['risk', sig.risk ? JSON.stringify(sig.risk) : 'null'],
      ['outcome', (sig.outcome || 'none') + (sig.outcome_detail ? ' (' + JSON.stringify(sig.outcome_detail) + ')' : '')],
      ['spread pips', fmtNum(dq.spread_pips, 2) + (dq.spread_ok ? ' (ok)' : ' (above limit)')],
      ['bars', (dq.bars_available !== undefined ? dq.bars_available : '?') + ' / ' + (dq.bars_required !== undefined ? dq.bars_required : '?')],
      ['EA online', dq.ea_online ? 'true' : 'false'],
      ['data_hash', sig.data_hash],
    ];
    el.innerHTML = kvRows(rows);
  }

  // ------------------------------------------------------------- Settings tab
  const SETTINGS_SECTIONS = {
    general: {
      title: 'General',
      desc: 'Server bind, startup behaviour and runtime data location. Host and port are locked to 127.0.0.1:8089 (static, never shifts).',
      keys: ['general'],
    },
    symbol: {
      title: 'Symbol & Template',
      desc: 'Active single pair, timeframe, horizon and strategy template. The title bar can switch the active context in Phase 0.',
      keys: ['symbol', 'strategy'],
    },
    decision: {
      title: 'Decision',
      desc: 'Thresholds for the single Decision Object: direction floor, margin, EV floor and cooldown.',
      keys: ['decision'],
    },
    risk: {
      title: 'Risk',
      desc: 'Spread cap, volatility band and suggested sizing. Risk values are advisory; the EA never opens orders.',
      keys: ['risk'],
    },
    market_data: {
      title: 'Market Data Sources',
      desc: 'MT5 auto-reconnect works without a restart. Optional external sources (MT5 calendar, Alpha Vantage, OSINT) are disabled by default.',
      keys: ['market_data'],
    },
    ea: {
      title: 'EA Connector',
      desc: 'Heartbeat timeout, snapshot cadence, control socket and the transient snapshot request flag for the EA Connector.',
      keys: ['ea'],
    },
    control: {
      title: 'Engine Control',
      desc: 'Control command queue settings for the read-only EA control channel (sync_context, recompute, ping).',
      keys: ['control'],
    },
    logging: {
      title: 'Logging',
      desc: 'In-memory log buffer size, retention of daily log files and log level.',
      keys: ['logging'],
    },
  };

  const SETTING_SELECT_OPTIONS = {
    'general.log_level': ['DEBUG', 'INFO', 'WARNING', 'ERROR'],
    'logging.level': ['DEBUG', 'INFO', 'WARNING', 'ERROR'],
    'symbol.timeframe': ['M5', 'M15', 'M30', 'H1', 'H4', 'D1'],
    'strategy.signal_policy': ['validated_only', 'directional_provisional'],
  };
  const SETTING_HINTS = {
    'strategy.signal_policy': 'validated_only = BUY/SELL only from a VALIDATED walk-forward report (default). ' +
      'directional_provisional = baseline direction may be emitted as BUY/SELL labelled ' +
      '"PROVISIONAL — belum tervalidasi", with probability & EV reported as-is.',
  };
  const SETTING_LOCKED_PATHS = ['general.host', 'general.port', 'schema_version'];
  const SETTING_SECRET_PATHS = ['market_data.alpha_vantage.api_key_obfuscated'];
  const SETTING_NULLABLE_PATHS = ['risk.commission_per_lot_override'];
  const SETTING_SPECIAL_PATHS = ['strategy.template'];

  function settingsClone(obj) {
    return obj === null || obj === undefined ? obj : JSON.parse(JSON.stringify(obj));
  }

  function settingsGet(obj, path) {
    return path.split('.').reduce((cur, key) => (cur && typeof cur === 'object' ? cur[key] : undefined), obj);
  }

  function settingsSet(obj, path, value) {
    const parts = path.split('.');
    let cur = obj;
    for (let i = 0; i < parts.length - 1; i += 1) {
      cur = cur[parts[i]];
      if (!cur || typeof cur !== 'object') return;
    }
    cur[parts[parts.length - 1]] = value;
  }

  function settingsSame(a, b) {
    return JSON.stringify(a) === JSON.stringify(b);
  }

  function settingsDirtyCount() {
    return Object.keys(state.settingsDirty).length;
  }

  function settingsErrorBanner() {
    const err = state.settingsError;
    if (!err) return '';
    let detail = errorText(err);
    const fields = err.fields || {};
    const keys = Object.keys(fields);
    if (keys.length) detail += ' [' + keys.map((k) => k + ': ' + fields[k]).join('; ') + ']';
    return banner('error', 'Settings rejected: ' + detail, 'settings-retry');
  }

  function flattenSettingPaths(obj, prefix, out) {
    Object.keys(obj).forEach((k) => {
      const path = prefix ? prefix + '.' + k : k;
      const v = obj[k];
      if (v && typeof v === 'object' && !Array.isArray(v)) flattenSettingPaths(v, path, out);
      else out.push([path, v]);
    });
    return out;
  }

  function settingInputHtml(path, value) {
    const id = 'set-' + path.replace(/[^a-zA-Z0-9_-]/g, '-');
    const locked = SETTING_LOCKED_PATHS.indexOf(path) >= 0;
    const secret = SETTING_SECRET_PATHS.indexOf(path) >= 0;
    const nullable = SETTING_NULLABLE_PATHS.indexOf(path) >= 0;
    const attrs = ' id="' + id + '" data-setting-path="' + escapeHtml(path) + '"' +
      (SETTING_HINTS[path] ? ' aria-describedby="' + id + '-hint"' : '');
    const dis = locked ? ' disabled' : '';
    if (secret) {
      return '<input class="input"' + attrs + ' type="text" value="' +
        escapeHtml(value ? '(set, value hidden)' : '(not set)') + '" disabled autocomplete="off">';
    }
    if (!locked && SETTING_SELECT_OPTIONS[path]) {
      const opts = SETTING_SELECT_OPTIONS[path].slice();
      if (value !== null && value !== undefined && opts.indexOf(String(value)) < 0) opts.unshift(String(value));
      let options = '';
      opts.forEach((opt) => {
        options += '<option value="' + escapeHtml(opt) + '"' + (String(value) === opt ? ' selected' : '') + '>' +
          escapeHtml(opt) + '</option>';
      });
      return '<select class="select"' + attrs + ' data-setting-type="text">' + options + '</select>';
    }
    if (typeof value === 'boolean') {
      return '<input type="checkbox"' + attrs + ' data-setting-type="bool"' + (value ? ' checked' : '') + dis + '>';
    }
    if (typeof value === 'number') {
      return '<input class="input"' + attrs + ' type="number" step="any" data-setting-type="number"' +
        (nullable ? ' data-nullable="true"' : '') +
        ' value="' + escapeHtml(String(value)) + '"' + dis + '>';
    }
    if (value === null || value === undefined) {
      return '<input class="input"' + attrs + ' type="text" data-setting-type="json" placeholder="null or number" value="' +
        (value === null ? 'null' : '') + '"' + dis + '>';
    }
    if (typeof value === 'object') {
      return '<textarea class="input setting-json"' + attrs + ' data-setting-type="json-array" rows="3"' + dis + '>' +
        escapeHtml(JSON.stringify(value)) + '</textarea>';
    }
    return '<input class="input"' + attrs + ' type="text" data-setting-type="text" value="' +
      escapeHtml(String(value)) + '" autocomplete="off"' + dis + '>';
  }

  function settingRowHtml(path, value) {
    const id = 'set-' + path.replace(/[^a-zA-Z0-9_-]/g, '-');
    const locked = SETTING_LOCKED_PATHS.indexOf(path) >= 0;
    const secret = SETTING_SECRET_PATHS.indexOf(path) >= 0;
    const dirty = !!state.settingsDirty[path];
    const err = state.settingsFieldErrors[path] || '';
    let tag = '';
    if (locked || secret) tag += '<span class="setting-lock">' + (secret ? 'hidden' : 'locked') + '</span>';
    if (!locked && !secret) tag += '<span class="setting-dirty"' + (dirty ? '' : ' hidden') + '>modified</span>';
    return '<div class="form-row setting-row' + (dirty ? ' dirty' : '') + (err ? ' has-error' : '') + '">' +
      '<label for="' + id + '">' + escapeHtml(path) + tag + '</label>' +
      settingInputHtml(path, value) +
      (SETTING_HINTS[path]
        ? '<span class="settings-hint" id="' + id + '-hint">' + escapeHtml(SETTING_HINTS[path]) + '</span>'
        : '') +
      '<span class="field-error">' + escapeHtml(err) + '</span></div>';
  }

  function templateSelectHtml(path, value) {
    const curTpl = (state.settingsDraft && state.settingsDraft.strategy)
      ? state.settingsDraft.strategy.template : value;
    const tpls = (state.templates || []).filter((t) => t.valid);
    let options = '';
    tpls.forEach((t) => {
      const verdict = t.release_status || 'not_evaluated';
      options += '<option value="' + escapeHtml(t.id) + '"' + (t.id === curTpl ? ' selected' : '') + '>' +
        escapeHtml(t.id + ' v' + t.version + ' (' + verdict + ')') + '</option>';
    });
    if (curTpl && !tpls.some((t) => t.id === curTpl)) {
      options += '<option value="' + escapeHtml(curTpl) + '" selected>' + escapeHtml(curTpl) + ' (not loaded)</option>';
    }
    const dirty = !!state.settingsDirty[path];
    const err = state.settingsFieldErrors[path] || '';
    return '<div class="form-row setting-row' + (dirty ? ' dirty' : '') + (err ? ' has-error' : '') + '">' +
      '<label for="settings-template">' + escapeHtml(path) +
      ' <span class="setting-dirty"' + (dirty ? '' : ' hidden') + '>modified</span></label>' +
      '<select class="select" id="settings-template" data-setting-path="' + escapeHtml(path) +
      '" data-setting-type="text">' + (options || '<option value="">No template</option>') + '</select>' +
      '<span class="field-error">' + escapeHtml(err) + '</span></div>';
  }

  function feedRestartHtml() {
    const st = state.status || {};
    const feedName = String((st.active && st.active.feed) || '-').toUpperCase();
    const running = !!(st.engine && st.engine.running);
    const cur = feedName.indexOf('MT5') >= 0 ? 'mt5' : (feedName.indexOf('FIXTURE') >= 0 ? 'fixture' : 'auto');
    let opts = '';
    [
      ['auto', 'auto (MT5 if available, else fixture)'],
      ['fixture', 'fixture (deterministic local data)'],
      ['mt5', 'mt5 (MetaTrader 5 terminal)'],
    ].forEach((pair) => {
      opts += '<option value="' + pair[0] + '"' + (pair[0] === cur ? ' selected' : '') + '>' +
        escapeHtml(pair[1]) + '</option>';
    });
    return '<div class="settings-feed-box" id="settings-feed-box">' +
      '<p class="block-title">Feed &amp; engine restart</p>' +
      '<dl class="kv">' +
      '<dt>Current feed</dt><dd id="settings-feed-current">' + escapeHtml(feedName) + '</dd>' +
      '<dt>Engine</dt><dd id="settings-engine-state">' + (running ? 'RUNNING' : 'STOPPED') + '</dd>' +
      '<dt>Server bind</dt><dd>127.0.0.1:8089 (fixed)</dd>' +
      '</dl>' +
      '<div class="form-row"><label for="restart-feed">Restart with feed</label>' +
      '<select class="select" id="restart-feed">' + opts + '</select></div>' +
      '<button class="btn" type="button" id="btn-restart-engine" data-action="engine-restart"' +
      (state.restarting ? ' disabled' : '') + '>' +
      (state.restarting ? 'Restarting...' : 'Restart engine') + '</button>' +
      '<p class="settings-hint">Restart re-initialises the engine and API server in-process (a few seconds). ' +
      'The WebUI reconnects automatically. Use it to switch between MT5 and fixture feed or to apply startup settings.</p>' +
      '</div>';
  }

  function updateFeedRestartChrome() {
    const box = $('settings-feed-box');
    if (!box) return;
    const st = state.status || {};
    const feedName = String((st.active && st.active.feed) || '-').toUpperCase();
    const cur = $('settings-feed-current');
    if (cur) cur.textContent = feedName;
    const eng = $('settings-engine-state');
    if (eng) eng.textContent = (st.engine && st.engine.running) ? 'RUNNING' : 'STOPPED';
    const btn = $('btn-restart-engine');
    if (btn) {
      btn.disabled = !!state.restarting;
      btn.textContent = state.restarting ? 'Restarting...' : 'Restart engine';
    }
  }

  function updateSettingsChrome() {
    const count = settingsDirtyCount();
    const hasErrors = Object.keys(state.settingsFieldErrors).length > 0;
    const countEl = $('settings-dirty-count');
    if (countEl) {
      countEl.textContent = count === 0 ? 'No unsaved changes'
        : count + ' unsaved change' + (count === 1 ? '' : 's') + (hasErrors ? ' (fix highlighted fields)' : '');
      countEl.classList.toggle('has-changes', count > 0 || hasErrors);
    }
    const applyBtn = $('btn-settings-apply');
    if (applyBtn) applyBtn.disabled = state.settingsSaving || count === 0 || hasErrors;
    const discardBtn = $('btn-settings-discard');
    if (discardBtn) discardBtn.disabled = state.settingsSaving || (count === 0 && !hasErrors);
    updateFeedRestartChrome();
  }

  function parseSettingInput(target) {
    const type = target.dataset.settingType;
    if (type === 'bool') return { ok: true, value: !!target.checked };
    const raw = target.value;
    if (type === 'number') {
      const trimmed = String(raw).trim();
      if (trimmed === '') {
        if (target.dataset.nullable === 'true') return { ok: true, value: null };
        return { ok: false, error: 'Enter a number.' };
      }
      const num = Number(trimmed);
      if (!isFinite(num)) return { ok: false, error: 'Enter a valid number.' };
      return { ok: true, value: num };
    }
    if (type === 'json' || type === 'json-array') {
      const trimmed = String(raw).trim();
      if (trimmed === '') return { ok: false, error: 'Enter valid JSON (or null).' };
      let parsed;
      try {
        parsed = JSON.parse(trimmed);
      } catch (err) {
        return { ok: false, error: 'Invalid JSON.' };
      }
      if (type === 'json-array' && !Array.isArray(parsed)) return { ok: false, error: 'Must be a JSON array.' };
      return { ok: true, value: parsed };
    }
    return { ok: true, value: String(raw) };
  }

  function applySettingField(target) {
    if (!target || target.disabled) return;
    const path = target.dataset ? target.dataset.settingPath : '';
    if (!path || !state.settingsDraft) return;
    const row = target.closest('.setting-row');
    const errEl = row ? row.querySelector('.field-error') : null;
    const parsed = parseSettingInput(target);
    if (!parsed.ok) {
      state.settingsFieldErrors[path] = parsed.error;
      if (errEl) errEl.textContent = parsed.error;
      if (row) row.classList.add('has-error');
      updateSettingsChrome();
      return;
    }
    delete state.settingsFieldErrors[path];
    if (errEl) errEl.textContent = '';
    if (row) row.classList.remove('has-error');
    settingsSet(state.settingsDraft, path, parsed.value);
    const dirty = !settingsSame(settingsGet(state.settingsDraft, path), settingsGet(state.settings, path));
    if (dirty) state.settingsDirty[path] = true;
    else delete state.settingsDirty[path];
    if (row) {
      row.classList.toggle('dirty', dirty);
      const mark = row.querySelector('.setting-dirty');
      if (mark) mark.hidden = !dirty;
    }
    updateSettingsChrome();
  }

  async function loadSettings() {
    state.settingsLoading = true;
    state.settingsError = null;
    if (state.activeTab === 'settings') renderSettings();
    const res = await api('api/v1/settings');
    state.settingsLoading = false;
    if (res.ok) {
      const hadDirty = settingsDirtyCount() > 0;
      state.settings = res.data.settings;
      state.settingsError = null;
      if (!hadDirty || !state.settingsDraft) {
        state.settingsDraft = settingsClone(res.data.settings);
        state.settingsDirty = {};
        state.settingsFieldErrors = {};
      } else {
        Object.keys(state.settingsDirty).forEach((p) => {
          if (settingsSame(settingsGet(state.settingsDraft, p), settingsGet(state.settings, p))) {
            delete state.settingsDirty[p];
          }
        });
      }
    } else {
      state.settingsError = res.error;
    }
    syncTitlebar();
    if (state.activeTab === 'settings') renderSettings();
  }

  function renderSettings() {
    const el = $('settings-body');
    if (!el) return;
    if (state.settingsLoading && !state.settings) {
      el.innerHTML = skeleton(8);
      return;
    }
    if (state.settingsError && !state.settings) {
      el.innerHTML = banner('error', 'Settings request failed: ' + errorText(state.settingsError), 'settings-retry');
      return;
    }
    if (!state.settings) {
      el.innerHTML = stateBox('No settings loaded', 'The engine did not return a settings document.');
      return;
    }
    if (!state.settingsDraft) state.settingsDraft = settingsClone(state.settings);
    const section = SETTINGS_SECTIONS[state.settingsSection] || SETTINGS_SECTIONS.general;
    let html = '<h3 class="settings-section-title">' + escapeHtml(section.title) + '</h3>' +
      '<p class="settings-section-desc">' + escapeHtml(section.desc) + '</p>';
    html += '<div class="settings-actions">' +
      '<button class="btn" type="button" id="btn-settings-apply" data-action="settings-apply">Apply changes</button>' +
      '<button class="btn" type="button" id="btn-settings-discard" data-action="settings-discard">Discard</button>' +
      '<span class="settings-dirty-count" id="settings-dirty-count">No unsaved changes</span></div>';
    if (state.settingsError) html += settingsErrorBanner();
    if (section.keys.indexOf('general') >= 0) html += feedRestartHtml();
    const corePaths = ['market_data.auto_reconnect_mt5', 'market_data.mt5_reconnect_interval_seconds'];
    const hideOptionalSources = section.keys.indexOf('market_data') >= 0 && !state.showOptionalSources;
    if (section.keys.indexOf('market_data') >= 0) {
      html += '<div class="settings-toggle-row">' +
        '<button class="btn" type="button" data-action="toggle-optional-sources">' +
        (state.showOptionalSources ? 'Hide optional external sources' : 'Show optional external sources') + '</button>' +
        '<span class="settings-hint">Optional sources are off by default.</span></div>';
    }
    const rowsHtml = [];
    section.keys.forEach((k) => {
      const src = state.settingsDraft[k] !== undefined ? state.settingsDraft[k] : state.settings[k];
      if (src && typeof src === 'object') {
        flattenSettingPaths(src, k, []).forEach((pair) => {
          if (hideOptionalSources && corePaths.indexOf(pair[0]) < 0) return;
          if (SETTING_SPECIAL_PATHS.indexOf(pair[0]) >= 0) {
            rowsHtml.push(templateSelectHtml(pair[0], pair[1]));
          } else {
            rowsHtml.push(settingRowHtml(pair[0], pair[1]));
          }
        });
      }
    });
    if (rowsHtml.length) html += '<div class="settings-form-grid">' + rowsHtml.join('') + '</div>';
    el.innerHTML = html;
    updateSettingsChrome();
  }

  async function applySettings() {
    if (!state.settingsDraft || state.settingsSaving) return;
    if (Object.keys(state.settingsFieldErrors).length) {
      showToast('Fix the highlighted fields before applying.', 'warn');
      return;
    }
    const changedPaths = Object.keys(state.settingsDirty);
    if (!changedPaths.length) {
      showToast('No changes to apply.', 'info');
      return;
    }
    state.settingsSaving = true;
    updateSettingsChrome();
    const res = await api('api/v1/settings', { method: 'PUT', body: state.settingsDraft });
    state.settingsSaving = false;
    if (res.ok) {
      state.settings = res.data.settings;
      state.settingsDraft = settingsClone(res.data.settings);
      state.settingsDirty = {};
      state.settingsFieldErrors = {};
      state.settingsError = null;
      showToast('Settings applied (' + changedPaths.length + ' change' + (changedPaths.length === 1 ? '' : 's') + ').', 'ok');
      await loadTemplates();
      await loadStatus();
      syncTitlebar();
      if (state.activeTab === 'settings') renderSettings();
      if (state.activeTab === 'overview') refreshOverview();
      else if (state.activeTab === 'signals') loadSignals();
    } else {
      state.settingsError = res.error;
      const fields = (res.error && res.error.fields) || {};
      const errs = {};
      Object.keys(fields).forEach((key) => { errs[key] = String(fields[key]); });
      state.settingsFieldErrors = errs;
      showToast('Settings rejected: ' + errorText(res.error), 'error');
      renderSettings();
    }
  }

  function discardSettings() {
    if (!state.settings) return;
    state.settingsDraft = settingsClone(state.settings);
    state.settingsDirty = {};
    state.settingsFieldErrors = {};
    state.settingsError = null;
    renderSettings();
    showToast('Unsaved changes discarded.', 'info');
  }

  function confirmRestartEngine() {
    if (state.restarting) return;
    const sel = $('restart-feed');
    const feedChoice = sel ? sel.value : 'auto';
    openModal({
      title: 'Restart PREDICTIVE ENGINE',
      bodyHtml: '<p>This restarts the local engine and API server in-process with feed <strong>' +
        escapeHtml(feedChoice) + '</strong>. The WebUI may briefly disconnect and reconnects automatically. ' +
        'Saved settings stay in effect; unsaved edits stay in this page.</p>',
      actions: [
        { label: 'Cancel' },
        {
          label: 'Restart engine',
          close: false,
          onClick: () => { closeModal(); restartEngine(feedChoice); },
        },
      ],
    });
  }

  async function waitForEngineBack(timeoutMs) {
    const deadline = Date.now() + (timeoutMs || 25000);
    while (Date.now() < deadline) {
      await new Promise((resolve) => setTimeout(resolve, 800));
      const res = await api('api/v1/health');
      if (res.ok) return true;
    }
    return false;
  }

  async function restartEngine(feedChoice) {
    if (state.restarting) return;
    state.restarting = true;
    updateFeedRestartChrome();
    showToast('Restarting engine (' + feedChoice + ') ...', 'info');
    const res = await api('api/v1/engine/restart', {
      method: 'POST',
      body: feedChoice ? { feed: feedChoice } : {},
    });
    if (!res.ok) {
      state.restarting = false;
      updateFeedRestartChrome();
      showToast('Restart failed: ' + errorText(res.error), 'error');
      return;
    }
    const back = await waitForEngineBack(25000);
    state.restarting = false;
    if (back) {
      connectSSE();
      await loadStatus();
      await loadSettings();
      await loadTemplates();
      if (state.activeTab === 'settings') renderSettings();
      const feedLabel = (state.status && state.status.active && state.status.active.feed) || '-';
      showToast('Engine restarted. Active feed: ' + feedLabel + '.', 'ok');
    } else {
      updateFeedRestartChrome();
      showToast('Engine did not answer within 25s. Check the terminal window.', 'warn');
    }
  }

  // ------------------------------------------------------- Broker & Data tab
  async function refreshBroker() {
    state.brokerLoaded = true;
    state.profileLoading = true;
    if (!state.status) renderBrokerLoading();
    const results = await Promise.all([
      loadStatus(),
      api('api/v1/broker/profile'),
      api('api/v1/data/quality'),
    ]);
    state.profileLoading = false;
    const prof = results[1];
    if (prof && prof.ok) {
      state.profile = prof.data;
      state.profileError = null;
    } else if (prof) {
      state.profileError = prof.error;
    }
    const qual = results[2];
    if (qual && qual.ok) {
      state.quality = qual.data;
      state.qualityError = null;
    } else if (qual) {
      state.qualityError = qual.error;
    }
    renderBroker();
  }

  async function saveCommissionOverride(reset) {
    let value = null;
    if (!reset) {
      const input = $('profile-commission');
      const raw = input ? input.value.trim() : '';
      if (raw === '') {
        showToast('Enter a commission value (>= 0) or press Reset to auto.', 'warn');
        return;
      }
      value = Number(raw);
      if (!isFinite(value) || value < 0) {
        showToast('Commission must be a number >= 0.', 'error');
        return;
      }
    }
    const res = await api('api/v1/broker/overrides', {
      method: 'PUT',
      body: { commission_per_lot_round_turn: value },
    });
    if (!res.ok) {
      const fields = res.error && res.error.fields ? Object.values(res.error.fields).join('; ') : '';
      showToast('Override failed: ' + errorText(res.error) + (fields ? ' (' + fields + ')' : ''), 'error');
      return;
    }
    state.profile = res.data;
    state.profileError = null;
    showToast(reset ? 'Commission override reset to auto.' : 'Commission override saved.', 'ok');
    renderBroker();
  }

  function renderBrokerLoading() {
    ['broker-ea', 'broker-sessions', 'broker-quality', 'broker-profile', 'broker-spread', 'broker-contract'].forEach((id) => {
      const el = $(id);
      if (el) el.innerHTML = skeleton(5);
    });
  }

  function renderBroker() {
    const eaEl = $('broker-ea');
    if (!eaEl) return;
    const st = state.status;
    if (!st) {
      if (state.statusError) {
        eaEl.innerHTML = banner('error', 'Status request failed: ' + errorText(state.statusError), 'broker-retry');
      } else {
        eaEl.innerHTML = skeleton(6);
      }
      return;
    }
    const ea = st.ea || {};
    const online = !!ea.online;
    const meta = $('broker-ea-meta');
    if (meta) meta.textContent = online ? 'ONLINE' : 'OFFLINE';
    let html = '';
    if (state.statusError) {
      html += banner('warn', 'Status refresh failed; showing last known state (' + errorText(state.statusError) + ').', 'broker-retry');
    }
    if (!online) {
      html += banner('info', 'Start PES_EA_Connector in MT5 on the active chart and allow WebRequest to http://127.0.0.1:8089 (Tools > Options > Expert Advisors).');
    }
    html += kvRows([
      ['State', online ? 'ONLINE' : 'OFFLINE'],
      ['EA version', ea.ea_version || 'n/a'],
      ['Chart symbol', ea.chart_symbol || 'n/a'],
      ['Chart timeframe', ea.chart_timeframe || 'n/a'],
      ['Last handshake', ea.last_handshake_utc || 'never'],
      ['Last heartbeat', ea.last_heartbeat_utc || 'never'],
      ['Last snapshot', ea.last_snapshot_utc || 'never'],
      ['Last ack', ea.last_ack_utc || 'never'],
      ['Last activity age', ea.last_activity_age_seconds === null || ea.last_activity_age_seconds === undefined ? 'never' : fmtNum(ea.last_activity_age_seconds, 1) + ' s'],
      ['Timeout', (ea.timeout_seconds !== undefined ? ea.timeout_seconds : 'n/a') + ' s'],
      ['Handshakes / Heartbeats', (ea.handshake_count || 0) + ' / ' + (ea.heartbeat_count || 0)],
      ['Snapshots / Acks', (ea.snapshot_count || 0) + ' / ' + (ea.ack_count || 0)],
    ]);
    eaEl.innerHTML = html;

    const sessEl = $('broker-sessions');
    const sessMeta = $('broker-sessions-meta');
    if (sessEl) {
      const market = st.market;
      if (sessMeta) sessMeta.textContent = market ? (market.open ? 'OPEN' : 'CLOSED') : '-';
      if (market) {
        sessEl.innerHTML = kvRows([
          ['Market', market.open ? 'OPEN' : 'CLOSED'],
          ['Sessions source', market.sessions_source],
          ['Broker GMT offset', fmtOffset(market.gmt_offset_minutes)],
          ['Session windows', String(market.windows)],
        ]) + '<p class="settings-section-desc" style="margin-top:var(--sp-3)">Windows come from the EA snapshot when available, otherwise from config/sessions_default.json (fallback UTC schedule).</p>';
      } else {
        sessEl.innerHTML = stateBox('No market state yet', 'Press Recompute to evaluate sessions and market hours.');
      }
    }

    const qEl = $('broker-quality');
    const qMeta = $('broker-quality-meta');
    if (qEl) {
      const dq = st.data_quality || (state.signal && state.signal.data_quality) || null;
      const quality = state.quality || null;
      const feedName = String((st.active && st.active.feed) || (quality && quality.feed) || '-').toUpperCase();
      if (qMeta) qMeta.textContent = feedName + (quality && quality.connected ? ' · CONNECTED' : ' · OFFLINE');
      let qHtml = '';
      if (state.qualityError) {
        qHtml += banner('warn', 'Data quality request failed: ' + errorText(state.qualityError), 'broker-retry');
      }
      if (!dq) {
        qHtml += stateBox('No gate evaluation yet', 'Press Recompute to run the status-gate evaluation.');
      } else {
        qHtml += gateListHtml(dq, st.status);
      }
      qHtml += historyQualityHtml(quality || st);
      qEl.innerHTML = qHtml;
    }

    const profile = state.profile;
    const profileEl = $('broker-profile');
    const profileMeta = $('broker-profile-meta');
    if (profileEl) {
      if (state.profileError && !profile) {
        profileEl.innerHTML = banner('error', 'Broker profile request failed: ' + errorText(state.profileError), 'broker-retry');
      } else if (!profile) {
        profileEl.innerHTML = skeleton(5);
      } else {
        const acc = profile.account || {};
        const sym = profile.symbol || {};
        if (profileMeta) profileMeta.textContent = profile.broker_company ? 'AUTO + OVERRIDE' : 'DEFAULT (EA OFFLINE)';
        const ov = profile.overrides || {};
        const manual = ov.commission_per_lot_round_turn;
        let pHtml = kvRows([
          ['Broker company', profile.broker_company || '-'],
          ['Terminal build', String(profile.terminal_build || 0)],
          ['Account', (acc.currency || '-') + ' · leverage ' + (acc.leverage || '-') + ' · ' + (acc.trade_mode || '-')],
          ['GMT offset', fmtOffset(profile.gmt_offset_minutes) + (profile.dst_active ? ' (DST)' : '')],
          ['Active symbol', sym.active_symbol || '-'],
          ['Broker symbol', sym.broker_name || '-'],
          ['Sessions source', (sym.sessions_source || '-').toUpperCase()],
          ['Sessions', Array.isArray(sym.sessions_trade)
            ? sym.sessions_trade.map((w) => 'D' + w.day + ' ' + Math.floor(w.from_min / 60) + ':' + String(w.from_min % 60).padStart(2, '0') + '-' + Math.floor(w.to_min / 60) + ':' + String(w.to_min % 60).padStart(2, '0')).join(', ')
            : '-'],
          ['Commission (round turn)', profile.commission && profile.commission.per_lot_round_turn !== null && profile.commission.per_lot_round_turn !== undefined
            ? fmtNum(profile.commission.per_lot_round_turn, 2) + ' / lot · ' + profile.commission.status
            : 'unknown · ' + (profile.commission ? profile.commission.status : '-')],
          ['Updated', profile.updated_utc || '-'],
        ]);
        pHtml += '<p class="block-title" style="margin-top:var(--sp-3)">Manual override · commission per lot round turn</p>' +
          '<div class="inline-form">' +
          '<label class="sr-only" for="profile-commission">Commission per lot round turn</label>' +
          '<input class="input" id="profile-commission" type="number" min="0" step="0.01" placeholder="auto" value="' +
          escapeHtml(manual !== null && manual !== undefined ? String(manual) : '') + '">' +
          '<button class="btn btn-sm" type="button" data-action="profile-apply">Apply</button>' +
          '<button class="btn btn-sm" type="button" data-action="profile-reset">Reset to auto</button>' +
          '</div>' +
          '<p class="settings-section-desc">Manual values are stored in config/broker_profile.json; reset sets the field back to AUTO.</p>';
        profileEl.innerHTML = pHtml;
      }
    }

    const spreadEl = $('broker-spread');
    if (spreadEl) {
      if (!profile) {
        spreadEl.innerHTML = skeleton(4);
      } else {
        const sp = profile.spread || {};
        const sMeta = $('broker-spread-meta');
        if (sMeta) sMeta.textContent = (sp.samples || 0) + ' samples';
        spreadEl.innerHTML = kvRows([
          ['Median spread', sp.median_pips !== null && sp.median_pips !== undefined ? fmtNum(sp.median_pips, 2) + ' pips' : '-'],
          ['p95 spread', sp.p95_pips !== null && sp.p95_pips !== undefined ? fmtNum(sp.p95_pips, 2) + ' pips' : '-'],
          ['Window', (sp.window_days !== undefined ? sp.window_days : '-') + ' days'],
          ['Samples', String(sp.samples !== undefined ? sp.samples : 0)],
        ]);
      }
    }

    const contractEl = $('broker-contract');
    if (contractEl) {
      if (!profile) {
        contractEl.innerHTML = skeleton(4);
      } else {
        const sym = profile.symbol || {};
        const cMeta = $('broker-contract-meta');
        if (cMeta) cMeta.textContent = sym.broker_name || '-';
        contractEl.innerHTML = kvRows([
          ['Digits', String(sym.digits !== undefined ? sym.digits : '-')],
          ['Point', String(sym.point !== undefined ? sym.point : '-')],
          ['Contract size', String(sym.contract_size !== undefined ? sym.contract_size : '-')],
          ['Tick size', String(sym.tick_size !== undefined ? sym.tick_size : '-')],
          ['Tick value', String(sym.tick_value !== undefined ? sym.tick_value : '-')],
          ['Swap long / short', fmtNum(sym.swap_long, 2) + ' / ' + fmtNum(sym.swap_short, 2)],
          ['Stops / freeze (points)', (sym.stops_level_points || 0) + ' / ' + (sym.freeze_level_points || 0)],
          ['Sessions source', (sym.sessions_source || '-').toUpperCase()],
        ]);
      }
    }
  }

  // ----------------------------------------------------------- Evaluation tab
  async function loadTemplates() {
    state.templatesLoading = true;
    if (state.templatesError) state.templatesError = null;
    if (state.activeTab === 'evaluation') renderEvaluation();
    const res = await api('api/v1/templates');
    state.templatesLoading = false;
    if (res.ok) {
      state.templates = res.data.templates || [];
      state.templatesActive = res.data.active || '';
      state.templatesError = null;
    } else {
      state.templatesError = res.error;
    }
    populateSignalFilters();
    syncTitlebar();
    if (state.activeTab === 'evaluation') renderEvaluation();
  }

  function calibrationSvg(summary) {
    const rel = (summary && summary.reliability_calibrated) || [];
    const raw = (summary && summary.reliability_raw) || [];
    if (!rel.length) return '';
    const w = 300;
    const h = 180;
    const padL = 34;
    const padB = 26;
    const padT = 10;
    const padR = 10;
    const plotW = w - padL - padR;
    const plotH = h - padT - padB;
    const px = (v) => padL + Math.max(0, Math.min(1, v)) * plotW;
    const py = (v) => padT + (1 - Math.max(0, Math.min(1, v))) * plotH;
    const maxCount = Math.max(1, ...rel.map((b) => Number(b.count) || 0));
    let bars = '';
    rel.forEach((b) => {
      const lo = Number(b.lower) || 0;
      const hi = Number(b.upper) || 0;
      const count = Number(b.count) || 0;
      if (!count) return;
      const bh = (count / maxCount) * 26;
      bars += '<rect x="' + px(lo).toFixed(1) + '" y="' + (h - padB - bh).toFixed(1) + '" width="' +
        Math.max(1, px(hi) - px(lo) - 1).toFixed(1) + '" height="' + bh.toFixed(1) + '" fill="var(--text-muted)" opacity="0.35"></rect>';
    });
    const line = (bins) => bins.filter((b) => b.count).map((b) =>
      px(Number(b.mean_confidence) || 0).toFixed(1) + ',' + py(Number(b.accuracy) || 0).toFixed(1)
    ).join(' ');
    const rawPts = line(raw);
    const calPts = line(rel);
    let svg = '<svg viewBox="0 0 ' + w + ' ' + h + '" role="img" aria-label="Calibration reliability diagram" style="width:100%;max-width:340px;height:auto;display:block">';
    svg += '<line x1="' + px(0) + '" y1="' + py(0) + '" x2="' + px(1) + '" y2="' + py(1) + '" stroke="var(--border)" stroke-dasharray="4 3"></line>';
    svg += '<line x1="' + padL + '" y1="' + (h - padB) + '" x2="' + (w - padR) + '" y2="' + (h - padB) + '" stroke="var(--border)"></line>';
    svg += '<line x1="' + padL + '" y1="' + padT + '" x2="' + padL + '" y2="' + (h - padB) + '" stroke="var(--border)"></line>';
    svg += bars;
    if (rawPts) svg += '<polyline points="' + rawPts + '" fill="none" stroke="var(--warn, #f59e0b)" stroke-width="1.5" opacity="0.8"></polyline>';
    svg += '<polyline points="' + calPts + '" fill="none" stroke="var(--accent)" stroke-width="2"></polyline>';
    svg += '<text x="' + (padL + plotW / 2) + '" y="' + (h - 6) + '" text-anchor="middle" font-size="9" fill="var(--text-muted)">predicted probability</text>';
    svg += '<text x="10" y="' + (padT + plotH / 2) + '" text-anchor="middle" font-size="9" fill="var(--text-muted)" transform="rotate(-90 10 ' + (padT + plotH / 2) + ')">observed frequency</text>';
    svg += '</svg>';
    return svg + '<div class="chart-legend"><span class="legend-accent">calibrated</span><span class="legend-warn">raw</span></div>';
  }

  function forwardDriftSvg(drift) {
    const pts = (drift && drift.rolling) || [];
    if (!pts.length) return '';
    const oos = drift.oos_brier;
    const hasOos = oos !== null && oos !== undefined && Number.isFinite(Number(oos));
    const vals = pts.map((p) => Number(p.brier)).filter((v) => Number.isFinite(v));
    if (hasOos) vals.push(Number(oos));
    if (!vals.length) return '';
    const minV = Math.max(0, Math.min.apply(null, vals) - 0.03);
    const maxV = Math.max.apply(null, vals) + 0.03;
    const w = 560;
    const h = 140;
    const padL = 42;
    const padR = 14;
    const padT = 10;
    const padB = 24;
    const plotW = w - padL - padR;
    const plotH = h - padT - padB;
    const span = Math.max(1e-6, maxV - minV);
    const py = (v) => padT + (1 - (v - minV) / span) * plotH;
    const px = (i) => padL + (pts.length === 1 ? plotW / 2 : (i / (pts.length - 1)) * plotW);
    const line = pts.map((p, i) => px(i).toFixed(1) + ',' + py(Number(p.brier)).toFixed(1)).join(' ');
    let svg = '<svg viewBox="0 0 ' + w + ' ' + h + '" role="img" aria-label="Rolling forward Brier vs OOS Brier" style="width:100%;max-width:620px;height:auto;display:block">';
    svg += '<line x1="' + padL + '" y1="' + (h - padB) + '" x2="' + (w - padR) + '" y2="' + (h - padB) + '" stroke="var(--border)"></line>';
    svg += '<line x1="' + padL + '" y1="' + padT + '" x2="' + padL + '" y2="' + (h - padB) + '" stroke="var(--border)"></line>';
    if (hasOos) {
      svg += '<line x1="' + padL + '" y1="' + py(Number(oos)).toFixed(1) + '" x2="' + (w - padR) + '" y2="' + py(Number(oos)).toFixed(1) + '" stroke="var(--warn, #f59e0b)" stroke-dasharray="4 3"></line>';
      svg += '<text x="' + (w - padR) + '" y="' + (py(Number(oos)) - 4).toFixed(1) + '" text-anchor="end" font-size="9" fill="var(--text-muted)">OOS ' + Number(oos).toFixed(4) + '</text>';
    }
    svg += '<polyline points="' + line + '" fill="none" stroke="var(--accent)" stroke-width="2"></polyline>';
    svg += '<text x="4" y="' + (padT + 8) + '" font-size="9" fill="var(--text-muted)">' + maxV.toFixed(3) + '</text>';
    svg += '<text x="4" y="' + (h - padB) + '" font-size="9" fill="var(--text-muted)">' + minV.toFixed(3) + '</text>';
    svg += '<text x="' + (padL + plotW / 2) + '" y="' + (h - 6) + '" text-anchor="middle" font-size="9" fill="var(--text-muted)">resolved signals in rolling window</text>';
    svg += '</svg>';
    return svg;
  }

  function renderForward(el) {
    const meta = $('eval-forward-meta');
    const fwd = state.forward;
    if (!fwd) {
      if (meta) meta.textContent = 'Phase 6';
      el.innerHTML = plannedNote('No forward report yet', 'Forward scoreboard, calibration and drift appear once signals are published and resolved.');
      return;
    }
    const drift = fwd.drift || {};
    const sb = fwd.scoreboard || {};
    const cal = fwd.calibration || {};
    const model = fwd.model || {};
    const cmp = fwd.vs_backtest || {};
    const f = cmp.forward || {};
    const b = cmp.backtest || {};
    const acks = fwd.acks || {};
    const status = String(drift.status || fwd.status || 'INSUFFICIENT_DATA');
    const statusCls = status === 'OK' ? 'ok' : (status === 'DRIFT' ? 'error' : 'warn');
    const modelCls = model.under_review ? 'error' : (model.promoted ? 'ok' : 'warn');
    if (meta) meta.textContent = 'as of ' + (fwd.generated_utc || '-');
    const num = (v, d) => (v === null || v === undefined ? '-' : fmtNum(v, d));
    const pctOr = (v) => (v === null || v === undefined ? '-' : fmtPct(v));
    let html = '<div class="panel-head" style="border:0;padding-left:0;padding-right:0"><span>' +
      escapeHtml(fwd.template_id || '-') + (fwd.template_version ? ' v' + escapeHtml(fwd.template_version) : '') +
      ' &middot; forward calibration ' + (fwd.available ? 'available' : 'pending') + '</span>' +
      badge(status, statusCls) + ' ' +
      badge(String(model.status || 'unknown').toUpperCase(), modelCls) + ' ' +
      (model.promoted ? badge('PROMOTED', 'ok') : badge('NOT PROMOTED', 'warn')) + '</div>';
    html += '<p class="risk-note">' + escapeHtml(drift.reason || '') + '</p>';
    html += '<p class="block-title">Forward (demo) vs backtest (out-of-sample)</p>' +
      '<table class="data-table"><thead><tr><th>METRIC</th><th>FORWARD</th><th>BACKTEST</th></tr></thead><tbody>' +
      '<tr><td>Brier</td><td>' + num(f.brier, 4) + '</td><td>' + num(b.brier, 4) + '</td></tr>' +
      '<tr><td>ECE</td><td>' + num(f.ece, 4) + '</td><td>' + num(b.ece, 4) + '</td></tr>' +
      '<tr><td>Win rate</td><td>' + pctOr(f.win_rate) + '</td><td>' + pctOr(b.win_rate) + '</td></tr>' +
      '<tr><td>Avg pips / trade</td><td>' + num(f.avg_pips, 2) + '</td><td>' + num(b.avg_trade_pips, 2) + '</td></tr>' +
      '<tr><td>Profit factor</td><td>' + num(f.profit_factor, 3) + '</td><td>' + num(b.profit_factor, 3) + '</td></tr>' +
      '<tr><td>Samples / trades</td><td>' + String(f.n !== undefined && f.n !== null ? f.n : 0) + '</td><td>' +
      String(b.n_trades !== undefined && b.n_trades !== null ? b.n_trades : '-') + '</td></tr>' +
      '</tbody></table>';
    html += '<p class="block-title">Scoreboard (signals vs result)</p>' + kvRows([
      ['Signals / directional', String(sb.signals || 0) + ' / ' + String(sb.directional || 0)],
      ['Hit / miss / timeout', String(sb.hit || 0) + ' / ' + String(sb.miss || 0) + ' / ' + String(sb.timeout || 0)],
      ['Pending / none', String(sb.pending || 0) + ' / ' + String(sb.none || 0)],
      ['Win rate (hit / barrier resolved)', pctOr(sb.win_rate)],
      ['Sum / avg pips', num(sb.sum_pips, 2) + ' / ' + num(sb.avg_pips, 2)],
      ['Profit factor', num(sb.profit_factor, 3)],
      ['EA ACK received/displayed/ignored/expired', String(acks.received || 0) + ' / ' + String(acks.displayed || 0) + ' / ' +
        String(acks.ignored || 0) + ' / ' + String(acks.expired || 0)],
    ]);
    html += '<p class="block-title">Calibration drift vs OOS (rolling window ' + String(drift.rolling_window || 0) +
      ', margin ' + num(drift.drift_margin, 3) + ')</p>' + kvRows([
        ['Samples / min resolved', String(drift.n_samples || 0) + ' / ' + String(drift.min_resolved || 0)],
        ['Forward Brier / rolling', num(drift.forward_brier, 4) + ' / ' + num(drift.forward_rolling_brier, 4)],
        ['OOS Brier', num(drift.oos_brier, 4)],
        ['Delta (forward - OOS)', num(drift.delta_brier, 4)],
      ]);
    const chart = forwardDriftSvg(drift);
    if (chart) html += '<p class="block-title">Rolling forward Brier vs OOS</p>' + chart;
    const relRows = (cal.reliability || []).filter((r) => r.count);
    if (relRows.length) {
      html += '<p class="block-title">Forward reliability bins</p>' +
        '<table class="data-table"><thead><tr><th>BIN</th><th>COUNT</th><th>MEAN PRED</th><th>HIT RATE</th></tr></thead><tbody>';
      relRows.forEach((r) => {
        html += '<tr><td>' + fmtNum(r.bin_low, 1) + ' - ' + fmtNum(r.bin_high, 1) + '</td><td>' + String(r.count) + '</td>' +
          '<td>' + num(r.mean_pred, 3) + '</td><td>' + pctOr(r.hit_rate) + '</td></tr>';
      });
      html += '</tbody></table>';
    }
    el.innerHTML = html;
  }

  function renderEvaluation() {
    const tplEl = $('eval-templates');
    const meta = $('eval-templates-meta');
    const gateEl = $('eval-gate');
    const l1Meta = $('eval-l1-meta');
    const chartsEl = $('eval-charts');
    const wfEl = $('eval-walkforward');
    const fwdEl = $('eval-forward');
    const ev = state.evaluation;
    if (gateEl) {
      if (state.evaluationError) {
        gateEl.innerHTML = banner('error', 'Evaluation request failed: ' + errorText(state.evaluationError), 'eval-retry');
      } else if (state.evaluationLoading && !ev) {
        gateEl.innerHTML = skeleton(4);
      } else if (!ev) {
        gateEl.innerHTML = plannedNote('No L1 evaluation yet', 'Press Recompute or wait for the next bar close. Out-of-sample QLIKE/MSE (GJR-GARCH vs EWMA) and HMM likelihood are computed walk-forward.');
      } else {
        const g = ev.garch || {};
        const e = ev.ewma || {};
        const hmm = ev.hmm || {};
        const winsQ = ev.garch_beats_ewma_qlike;
        const winsM = ev.garch_beats_ewma_mse;
        if (l1Meta) l1Meta.textContent = 'as of ' + (ev.as_of_bar_close_utc || '-');
        gateEl.innerHTML = kvRows([
          ['OOS window', String(ev.n_eval || 0) + ' returns, ' + String(ev.n_refits || 0) + ' GJR refits'],
          ['QLIKE GJR-GARCH', g.qlike !== null && g.qlike !== undefined ? fmtNum(g.qlike, 6) : '-'],
          ['QLIKE EWMA', e.qlike !== null && e.qlike !== undefined ? fmtNum(e.qlike, 6) : '-'],
          ['Delta QLIKE (EWMA - GJR)', ev.delta_qlike_ewma_minus_garch !== null && ev.delta_qlike_ewma_minus_garch !== undefined ? fmtNum(ev.delta_qlike_ewma_minus_garch, 6) : '-'],
          ['GJR beats EWMA (QLIKE)', winsQ === null || winsQ === undefined ? '-' : (winsQ ? 'YES' : 'NO')],
          ['MSE GJR-GARCH', g.mse !== null && g.mse !== undefined ? fmtNum(g.mse, 8) : '-'],
          ['MSE EWMA', e.mse !== null && e.mse !== undefined ? fmtNum(e.mse, 8) : '-'],
          ['GJR beats EWMA (MSE)', winsM === null || winsM === undefined ? '-' : (winsM ? 'YES' : 'NO')],
          ['HMM OOS loglik/bar', hmm.oos_loglik_per_bar !== null && hmm.oos_loglik_per_bar !== undefined ? fmtNum(hmm.oos_loglik_per_bar, 4) : '-'],
          ['HMM stable', hmm.available ? (hmm.stable ? 'STABLE' : 'UNSTABLE') : 'not available'],
        ]);
      }
    }
    if (chartsEl) {
      if (!ev || !ev.available) {
        chartsEl.innerHTML = plannedNote('No volatility comparison yet', 'QLIKE/MSE bars appear after the first L1 evaluation on closed bars.');
      } else {
        const g = ev.garch || {};
        const e = ev.ewma || {};
        const qBest = Math.min(Number(g.qlike), Number(e.qlike));
        const qWorst = Math.max(Number(g.qlike), Number(e.qlike));
        const mBest = Math.min(Number(g.mse), Number(e.mse));
        const mWorst = Math.max(Number(g.mse), Number(e.mse));
        function cmpRow(label, value, best, worst, cls) {
          const span = (worst - best) || 1;
          const ratio = Math.max(0, Math.min(1, ((Number(value) || 0) - best) / span));
          const pct = 35 + 65 * ratio;
          return '<div class="prob-row"><span>' + label + '</span>' +
            '<div class="prob-track"><div class="prob-fill ' + cls + '" data-width="' + pct.toFixed(1) + '"></div></div>' +
            '<span class="prob-value">' + fmtNum(value, 6) + '</span></div>';
        }
        chartsEl.innerHTML =
          '<p class="block-title">QLIKE (lower is better)</p>' +
          cmpRow('GJR-GARCH', g.qlike, qBest, qWorst, 'up') +
          cmpRow('EWMA', e.qlike, qBest, qWorst, 'neutral') +
          '<p class="block-title" style="margin-top:var(--sp-2)">MSE (lower is better)</p>' +
          cmpRow('GJR-GARCH', g.mse, mBest, mWorst, 'up') +
          cmpRow('EWMA', e.mse, mBest, mWorst, 'neutral');
        animateFills(chartsEl);
      }
    }
    if (wfEl) {
      const wf = state.walkForward;
      const run = state.evalRun || {};
      const runState = run.state || 'idle';
      const progress = typeof run.progress === 'number' ? run.progress : 0;
      const wfMeta = $('eval-wf-meta');
      let runHtml = '';
      if (runState === 'running') {
        runHtml = '<div class="banner info" role="status">Running walk-forward evaluation: ' + escapeHtml(run.stage || 'working') + ' (' + progress + '%)</div>';
      } else if (runState === 'error') {
        runHtml = banner('error', 'Evaluation failed: ' + escapeHtml(run.error || 'unknown error'), 'eval-retry');
      }
      if (wfMeta) {
        wfMeta.textContent = wf && wf.generated_utc ? ('as of ' + wf.generated_utc) : 'Phase 6';
      }
      if (!wf || !wf.available) {
        wfEl.innerHTML = runHtml + plannedNote(
          'No walk-forward report yet',
          'Press "Run evaluation" to compute the purge+embargo walk-forward report (Brier, log-loss, BSS, ECE, PF, Sharpe, max drawdown, win rate) and the release gate for every template.'
        );
      } else {
        let html = runHtml;
        const active = wf.active;
        const cmp = wf.comparison || [];
        if (wf.stale) {
          const staleReasons = wf.stale_reasons || [];
          html += '<div class="banner warn" role="status"><svg class="icon" aria-hidden="true"><use href="vendor/icons/sprite.svg#i-info"></use></svg>' +
            '<span class="banner-text"><strong>Evaluation stale:</strong> active settings changed after this walk-forward report was generated. ' +
            escapeHtml(staleReasons.length ? staleReasons.join(' ') : 'Run evaluation again to refresh the verdict.') + '</span></div>';
        }
        if (active) {
          const overall = active.overall || {};
          const gate = active.release_gate || {};
          const verdict = active.verdict || gate.verdict || 'INSUFFICIENT_DATA';
          const verdictCls = verdict === 'VALIDATED' ? 'ok' : (verdict === 'REJECTED' ? 'error' : 'warn');
          html += '<div class="panel-head" style="border:0;padding-left:0;padding-right:0"><span>Active template: ' +
            escapeHtml(active.template_id) + ' v' + escapeHtml(active.template_version) + ' (' + escapeHtml(active.baseline_type) + ')</span>' +
            badge(verdict, verdictCls) + '</div>';
          const cur = wf.current_settings || {};
          const ev = wf.evaluated_settings || {};
          html += kvRows([
            ['Evaluated for', (ev.symbol || active.symbol || '-') + ' / ' + (ev.timeframe || active.timeframe || '-')],
            ['Current active setting', (cur.symbol || '-') + ' / ' + (cur.timeframe || '-') + ' / ' + (cur.template_id || '-')],
          ]);
          if (verdict !== 'VALIDATED') {
            const insuff = gate.insufficient_reasons || [];
            const failed = gate.failed_criteria || (gate.criteria || []).filter((c) => !c.passed);
            if (insuff.length || failed.length) {
              const failedTxt = failed.map((c) => {
                const actualTxt = c.actual === null || c.actual === undefined ? '-' : fmtNum(c.actual, 4);
                const ruleTxt = (c.comparator || '') + ' ' + (c.threshold === null || c.threshold === undefined ? '-' : c.threshold);
                return (c.label || c.id) + ' (actual ' + actualTxt + ', rule ' + ruleTxt + ')';
              }).join('; ');
              html += '<div class="banner ' + (verdict === 'REJECTED' ? 'error' : 'warn') + '" role="status"><svg class="icon" aria-hidden="true"><use href="vendor/icons/sprite.svg#i-alert"></use></svg>' +
                '<span class="banner-text"><strong>' + escapeHtml(verdict) + ':</strong> release gate not passed.' +
                (insuff.length ? ' Insufficient data: ' + escapeHtml(insuff.join(' ')) : '') +
                (failedTxt ? ' Failed criteria: ' + escapeHtml(failedTxt) + '.' : '') + '</span></div>';
            }
          }
          const hold = active.holdout || {};
          const holdTxt = hold.evaluated
            ? ('evaluated, PF ' + fmtNum((hold.metrics || {}).profit_factor || 0, 3) + (hold.from_cache ? ' (frozen cache)' : ''))
            : ('not evaluated: ' + (hold.reason || '-'));
          html += kvRows([
            ['OOS samples', String(overall.n_samples || 0)],
            ['OOS trades', String(overall.n_trades || 0)],
            ['Win rate / base rate', fmtPct(overall.win_rate || 0) + ' / ' + fmtPct(overall.base_rate || 0)],
            ['Profit factor', overall.profit_factor !== null && overall.profit_factor !== undefined ? fmtNum(overall.profit_factor, 3) : '-'],
            ['Daily Sharpe (ann.)', fmtNum(overall.sharpe || 0, 3)],
            ['Sortino', fmtNum(overall.sortino || 0, 3)],
            ['Max drawdown', fmtNum(overall.max_drawdown_pct || 0, 2) + '%'],
            ['Avg net trade', fmtNum(overall.avg_trade_pips || 0, 2) + ' pips'],
            ['Brier / base', fmtNum(overall.brier || 0, 4) + ' / ' + fmtNum(overall.brier_base || 0, 4)],
            ['Brier skill score', overall.brier_skill_score !== null && overall.brier_skill_score !== undefined ? fmtNum(overall.brier_skill_score, 4) : '-'],
            ['ECE', overall.ece !== null && overall.ece !== undefined ? fmtNum(overall.ece, 4) : '-'],
            ['Holdout', holdTxt],
            ['Generated', wf.generated_utc || '-'],
          ]);
          const eq = active.equity_curve || [];
          if (eq.length >= 2) {
            html += '<p class="block-title">Equity curve (risk ' +
              fmtNum((active.protocol || {}).risk_per_trade_pct || 0, 2) + '% per trade)</p>' +
              sparklineSvg(eq, 'equity', 'var(--accent)');
          }
          html += '<p class="block-title">Release gate criteria</p>' +
            '<table class="data-table"><thead><tr><th>CRITERION</th><th>SCOPE</th><th>ACTUAL</th><th>RULE</th><th>PASS</th></tr></thead><tbody>';
          const gateCriteria = gate.criteria || [];
          if (!gateCriteria.length) {
            html += '<tr><td colspan="5">No criteria were recorded for this verdict.</td></tr>';
          }
          gateCriteria.forEach((c) => {
            const actualTxt = c.actual === null || c.actual === undefined ? '-' : fmtNum(c.actual, 4);
            const ruleTxt = (c.comparator || '') + ' ' + (c.threshold === null || c.threshold === undefined ? '-' : c.threshold);
            html += '<tr><td>' + escapeHtml(c.label || c.id) + (c.note ? ' (' + escapeHtml(c.note) + ')' : '') + '</td>' +
              '<td>' + escapeHtml(c.scope || '') + '</td><td>' + actualTxt + '</td><td>' + escapeHtml(ruleTxt) + '</td>' +
              '<td>' + (c.passed ? badge('PASS', 'ok') : badge('FAIL', 'error')) + '</td></tr>';
          });
          html += '</tbody></table>';
          const folds = active.folds || [];
          if (folds.length) {
            html += '<p class="block-title">Walk-forward folds (purge ' + String((active.protocol || {}).purge_bars || 0) +
              ' bars, embargo ' + String((active.protocol || {}).embargo_bars || 0) + ' bars)</p>' +
              '<table class="data-table"><thead><tr><th>FOLD</th><th>TEST RANGE</th><th>SAMPLES</th><th>TRADES</th><th>PF</th><th>SHARPE</th><th>MAX DD</th><th>WIN</th><th>BRIER</th><th>ECE</th></tr></thead><tbody>';
            folds.forEach((f) => {
              const m = f.metrics || {};
              html += '<tr><td>' + escapeHtml(String(f.fold)) + '</td>' +
                '<td>' + escapeHtml((f.test_start_utc || '-') + ' .. ' + (f.test_end_utc || '-')) + '</td>' +
                '<td>' + escapeHtml(String(m.n_samples || 0)) + '</td>' +
                '<td>' + escapeHtml(String(m.n_trades || 0)) + '</td>' +
                '<td>' + fmtNum(m.profit_factor || 0, 3) + '</td>' +
                '<td>' + fmtNum(m.sharpe || 0, 3) + '</td>' +
                '<td>' + fmtNum(m.max_drawdown_pct || 0, 2) + '%</td>' +
                '<td>' + fmtPct(m.win_rate || 0) + '</td>' +
                '<td>' + fmtNum(m.brier || 0, 4) + '</td>' +
                '<td>' + fmtNum(m.ece || 0, 4) + '</td></tr>';
            });
            html += '</tbody></table>';
          }
          const ml = active.ml || {};
          if (ml.enabled || ml.trained) {
            const cs = ml.calibration_summary || {};
            const vs = ml.vs_baseline || {};
            const pc = ml.probability_check || {};
            const numTxt = (v, digits) => (v === null || v === undefined ? '-' : fmtNum(v, digits));
            html += '<p class="block-title">Meta-label ML &amp; calibration</p>';
            html += kvRows([
              ['ML trained', ml.trained ? 'yes' : ('no: ' + (ml.reason || 'disabled'))],
              ['Model / implementation', (ml.model_id || '-') + ' / ' + (ml.implementation || '-') + ' / v' + (ml.model_version || '-')],
              ['Configured calibration', (ml.calibration || ml.configured_calibration || '-')],
              ['Calibration samples', cs.n !== undefined ? String(cs.n) : '-'],
              ['ECE raw -> calibrated', numTxt(cs.ece_raw, 4) + ' -> ' + numTxt(cs.ece_calibrated, 4)],
              ['Brier raw -> calibrated', numTxt(cs.brier_raw, 4) + ' -> ' + numTxt(cs.brier_calibrated, 4)],
              ['Meta p vs theta_dir', pc.n !== undefined
                ? ('max ' + numTxt(pc.max, 4) + ' / p90 ' + numTxt(pc.p90, 4) + ' / >= theta ' +
                  fmtPct(pc.share_at_or_above_theta || 0) + ' (n=' + pc.n + ', ' +
                  (pc.can_clear_theta_dir ? 'can clear' : 'never clears') + ' theta_dir=' + numTxt(pc.theta_dir, 2) + ')')
                : '-'],
              ['Features used / dropped', String((ml.features_used || []).length) + ' / ' + ((ml.features_dropped || []).join(', ') || 'none')],
              ['Beats baseline', (vs.beats_baseline ? 'yes' : (vs.beats_baseline === false ? 'no' : '-')) +
                ' (dBrier ' + numTxt(vs.delta_brier, 4) + ', dPF ' + numTxt(vs.delta_pf, 3) + ')'],
            ]);
            if (cs.reliability_calibrated && cs.reliability_calibrated.length) {
              html += '<p class="block-title">Calibration chart (reliability diagram + sample histogram)</p>' + calibrationSvg(cs);
            }
            const abl = active.ablation || ml.ablation || [];
            if (abl.length) {
              html += '<p class="block-title">Feature-group ablation (out-of-sample)</p>' +
                '<table class="data-table"><thead><tr><th>GROUP</th><th>FEATURES</th><th>DELTA BSS</th><th>DELTA PF</th><th>KEPT</th></tr></thead><tbody>';
              abl.forEach((a) => {
                html += '<tr><td>' + escapeHtml(a.group || '-') + '</td><td>' + escapeHtml(String(a.n_features || 0)) + '</td>' +
                  '<td>' + numTxt(a.delta_bss, 4) + '</td><td>' + numTxt(a.delta_pf, 3) + '</td>' +
                  '<td>' + (a.kept ? badge('KEPT', 'ok') : badge('DROPPED', 'warn')) + '</td></tr>';
              });
              html += '</tbody></table>';
            }
            const topReasons = ml.top_reasons || [];
            if (topReasons.length) {
              html += '<p class="block-title">Top model drivers</p><ul class="list-plain">' +
                topReasons.map((r) => '<li>' + escapeHtml(r) + '</li>').join('') + '</ul>';
            }
            const notes = ml.notes || [];
            if (notes.length) {
              html += '<ul class="list-plain">' + notes.map((n) => '<li>' + escapeHtml(n) + '</li>').join('') + '</ul>';
            }
          }
          const warnings = gate.warnings || [];
          if (warnings.length) {
            html += '<p class="block-title">Warnings</p><ul class="list-plain">' +
              warnings.map((w) => '<li>' + escapeHtml(w) + '</li>').join('') + '</ul>';
          }
          html += '<details class="json-details"><summary>Evaluation report JSON</summary>' +
            '<div class="detail-actions"><button class="btn btn-sm" type="button" data-action="eval-copy">Copy JSON</button></div>' +
            '<pre class="json-view">' + escapeHtml(JSON.stringify(active, null, 2)) + '</pre></details>';
        } else {
          html += plannedNote('Active template has no report', 'The active template id is not present in the evaluation results.');
        }
        if (cmp.length) {
          html += '<p class="block-title">Template comparison</p>' +
            '<table class="data-table"><thead><tr><th>TEMPLATE</th><th>BASELINE</th><th>VERDICT</th><th>TRADES</th><th>PF</th><th>SHARPE</th><th>MAX DD</th><th>WIN</th><th>BRIER</th><th>BSS</th><th>ECE</th></tr></thead><tbody>';
          cmp.forEach((row) => {
            const vCls = row.verdict === 'VALIDATED' ? 'ok' : (row.verdict === 'REJECTED' ? 'error' : 'warn');
            html += '<tr><td>' + escapeHtml(row.template_id) + '</td><td>' + escapeHtml(row.baseline_type || '-') + '</td>' +
              '<td>' + badge(row.verdict || 'INSUFFICIENT_DATA', vCls) + '</td>' +
              '<td>' + escapeHtml(String(row.n_trades || 0)) + '</td>' +
              '<td>' + fmtNum(row.profit_factor || 0, 3) + '</td>' +
              '<td>' + fmtNum(row.sharpe || 0, 3) + '</td>' +
              '<td>' + fmtNum(row.max_drawdown_pct || 0, 2) + '%</td>' +
              '<td>' + fmtPct(row.win_rate || 0) + '</td>' +
              '<td>' + fmtNum(row.brier || 0, 4) + '</td>' +
              '<td>' + (row.brier_skill_score !== null && row.brier_skill_score !== undefined ? fmtNum(row.brier_skill_score, 4) : '-') + '</td>' +
              '<td>' + fmtNum(row.ece || 0, 4) + '</td></tr>';
          });
          html += '</tbody></table>';
        }
        const art = wf.artifacts || {};
        const artRows = [];
        Object.keys(art).forEach((tid) => {
          const a = art[tid] || {};
          if (a.folds_csv) artRows.push([tid, a.json + ' | ' + a.folds_csv + ' | ' + a.trades_csv + ' | ' + a.release_gate_csv]);
        });
        if (artRows.length) {
          html += '<p class="block-title">Artifacts (JSON / CSV)</p>' + kvRows(artRows);
        }
        wfEl.innerHTML = html;
        animateFills(wfEl);
      }
    }
    if (fwdEl) renderForward(fwdEl);
    if (!tplEl) return;
    if (state.templatesLoading && !state.templates) {
      tplEl.innerHTML = '<div style="padding:var(--sp-3)">' + skeleton(3) + '</div>';
      return;
    }
    if (state.templatesError) {
      tplEl.innerHTML = '<div style="padding:var(--sp-3)">' + banner('error', 'Templates request failed: ' + errorText(state.templatesError), 'eval-retry') + '</div>';
      return;
    }
    const items = state.templates || [];
    if (!items.length) {
      tplEl.innerHTML = stateBox('No templates found', 'Add a strategy template JSON to config/templates/ and restart the engine.');
      return;
    }
    let validCount = 0;
    let html = '<table class="data-table"><thead><tr><th>ID</th><th>NAME</th><th>VERSION</th><th>BASELINE</th><th>STATUS</th><th>RELEASE</th><th>VALID</th><th>ERROR</th></tr></thead><tbody>';
    items.forEach((t) => {
      if (t.valid) validCount += 1;
      const isActive = t.id === state.templatesActive;
      const rel = t.release_status || 'not_evaluated';
      const relCls = rel === 'validated' ? 'ok' : (rel === 'rejected' ? 'error' : 'warn');
      const staleNote = t.stale && (t.stale_reasons || []).length ? ' title="' + escapeHtml((t.stale_reasons || []).join(' ')) + '"' : '';
      html += '<tr>' +
        '<td>' + escapeHtml(t.id) + (isActive ? ' ' + badge('ACTIVE', 'accent') : '') + '</td>' +
        '<td>' + escapeHtml(t.name) + '</td>' +
        '<td>' + escapeHtml(t.version) + '</td>' +
        '<td>' + escapeHtml(t.baseline_type) + '</td>' +
        '<td>' + escapeHtml(t.status) + '</td>' +
        '<td' + staleNote + '>' + badge(String(rel).toUpperCase(), relCls) + '</td>' +
        '<td>' + (t.valid ? badge('YES', 'ok') : badge('NO', 'error')) + '</td>' +
        '<td>' + escapeHtml(t.error || '-') + '</td>' +
        '</tr>';
    });
    html += '</tbody></table>';
    tplEl.innerHTML = html;
    if (meta) meta.textContent = validCount + ' valid / ' + items.length + ' total';
  }

  // ------------------------------------------------------------ Logs + SSE
  function sortEvents() {
    state.events.sort((a, b) => (a.ts < b.ts ? -1 : (a.ts > b.ts ? 1 : 0)));
  }

  async function loadInitialLogs() {
    if (state.logInitial.loaded || state.logInitial.loading) return;
    state.logInitial.loading = true;
    state.logInitial.error = null;
    if (state.activeTab === 'logs') renderLogs();
    const res = await api('api/v1/logs?limit=500');
    state.logInitial.loading = false;
    if (res.ok) {
      const incoming = res.data.events || [];
      const merged = incoming.concat(state.events);
      const seen = new Set();
      state.events = merged.filter((ev) => {
        const key = (ev.ts || '') + '|' + (ev.type || '') + '|' + (ev.message || '');
        if (seen.has(key)) return false;
        seen.add(key);
        return true;
      });
      if (state.events.length > 2000) state.events = state.events.slice(-2000);
      sortEvents();
      state.logInitial.loaded = true;
      state.logInitial.error = null;
    } else {
      state.logInitial.error = res.error;
    }
    if (state.activeTab === 'logs') renderLogs();
    renderOverviewEvents();
  }

  function updateSseChrome() {
    const chip = $('log-sse-chip');
    const bannerEl = $('log-sse-banner');
    if (chip) {
      chip.dataset.state = state.sseConnected ? 'ok' : 'warn';
      const led = chip.querySelector('.led');
      if (led) led.className = 'led ' + (state.sseConnected ? 'ok' : 'warn');
      const txt = chip.querySelector('[data-chip-text]');
      if (txt) txt.textContent = state.sseConnected ? 'LIVE' : 'RETRYING';
    }
    if (bannerEl) bannerEl.hidden = state.sseConnected;
  }

  function pushEvent(ev) {
    if (!ev || typeof ev !== 'object') return;
    if (state.eventsPaused) {
      state.logBuffer.push(ev);
      if (state.logBuffer.length > 2000) state.logBuffer.shift();
      return;
    }
    const last = state.events[state.events.length - 1];
    if (last && last.ts === ev.ts && last.type === ev.type && last.message === ev.message) return;
    state.events.push(ev);
    if (state.events.length > 2000) state.events.shift();
    if (state.activeTab === 'logs') renderLogs();
    if (state.activeTab === 'overview') renderOverviewEvents();
  }

  function connectSSE() {
    if (state.sse) {
      try { state.sse.close(); } catch (err) { /* ignore */ }
      state.sse = null;
    }
    if (state.sseRetryTimer) {
      clearTimeout(state.sseRetryTimer);
      state.sseRetryTimer = null;
    }
    if (typeof window.EventSource !== 'function') {
      state.sseConnected = false;
      updateSseChrome();
      return;
    }
    let es;
    try {
      es = new EventSource('events');
    } catch (err) {
      state.sseConnected = false;
      updateSseChrome();
      state.sseRetryTimer = setTimeout(connectSSE, 5000);
      return;
    }
    state.sse = es;
    es.onopen = () => {
      if (state.sse !== es) return;
      state.sseConnected = true;
      updateSseChrome();
    };
    es.onmessage = (msg) => {
      if (state.sse !== es) return;
      try {
        const ev = JSON.parse(msg.data);
        pushEvent(ev);
      } catch (err) { /* ignore malformed frame */ }
    };
    es.onerror = () => {
      if (state.sse !== es) return;
      try { es.close(); } catch (err) { /* ignore */ }
      state.sse = null;
      state.sseConnected = false;
      updateSseChrome();
      state.sseRetryTimer = setTimeout(connectSSE, 5000);
    };
  }

  function filteredEvents() {
    const level = $('log-level') ? $('log-level').value : '';
    const q = ($('log-filter') ? $('log-filter').value : '').trim().toLowerCase();
    return state.events.filter((ev) => {
      if (level && ev.level !== level) return false;
      if (q) {
        const hay = ((ev.type || '') + ' ' + (ev.message || '')).toLowerCase();
        if (hay.indexOf(q) < 0) return false;
      }
      return true;
    });
  }

  function renderLogs() {
    const view = $('log-view');
    if (!view) return;
    if (state.logInitial.loading && !state.logInitial.loaded) {
      view.innerHTML = skeleton(12);
      return;
    }
    if (state.logInitial.error && !state.events.length) {
      view.innerHTML = banner('error', 'Logs request failed: ' + errorText(state.logInitial.error), 'logs-retry');
      return;
    }
    const matched = filteredEvents();
    if (!matched.length) {
      view.innerHTML = stateBox('No log entries', 'No log entries match this filter.');
      return;
    }
    const MAX_SHOWN = 200;
    const shown = matched.slice(-MAX_SHOWN);
    let html = '';
    if (matched.length > MAX_SHOWN) {
      html += '<div class="log-line"><span class="log-ts">-</span><span></span><span class="log-type">notice</span>' +
        '<span class="log-msg">Showing the last ' + MAX_SHOWN + ' of ' + matched.length + ' matching entries. Narrow the filter to see older lines.</span></div>';
    }
    shown.forEach((ev) => {
      const lvl = String(ev.level || 'INFO').toUpperCase();
      const ts = ev.ts ? String(ev.ts).slice(11, 23) : '-';
      html += '<div class="log-line">' +
        '<span class="log-ts">' + escapeHtml(ts) + '</span>' +
        '<span class="lvl-' + escapeHtml(lvl.toLowerCase()) + '">' + escapeHtml(lvl) + '</span>' +
        '<span class="log-type">' + escapeHtml(ev.type || '-') + '</span>' +
        '<span class="log-msg">' + escapeHtml(ev.message || '') + '</span>' +
        '</div>';
    });
    view.innerHTML = html;
    const auto = $('log-autoscroll');
    if (!auto || auto.checked) view.scrollTop = view.scrollHeight;
  }

  // ----------------------------------------------------------- tabs / menus
  const TAB_ORDER = ['overview', 'signals', 'settings', 'broker', 'evaluation', 'logs'];

  function switchTab(name) {
    if (TAB_ORDER.indexOf(name) < 0) return;
    state.activeTab = name;
    $$('.tab[data-tab]').forEach((btn) => {
      const on = btn.dataset.tab === name;
      btn.setAttribute('aria-selected', on ? 'true' : 'false');
      btn.tabIndex = on ? 0 : -1;
    });
    $$('[data-panel]').forEach((panel) => {
      panel.hidden = panel.dataset.panel !== name;
    });
    if (name === 'overview') {
      refreshOverview();
    } else if (name === 'signals') {
      if (!state.templates) loadTemplates();
      loadSignals();
      if (state.selectedSignalId && !state.selectedSignal) selectSignal(state.selectedSignalId);
      else renderDetail();
    } else if (name === 'settings') {
      if (!state.settings) loadSettings();
      else renderSettings();
    } else if (name === 'broker') {
      refreshBroker();
    } else if (name === 'evaluation') {
      loadTemplates();
      loadEvaluation();
      renderEvaluation();
    } else if (name === 'logs') {
      updateSseChrome();
      loadInitialLogs();
      renderLogs();
    }
  }

  function closeMenus() {
    $$('.menu-popup').forEach((pop) => { pop.hidden = true; });
    $$('.menu-trigger').forEach((trg) => { trg.setAttribute('aria-expanded', 'false'); });
  }

  function toggleMenu(trigger) {
    const popup = trigger.parentElement ? trigger.parentElement.querySelector('.menu-popup') : null;
    if (!popup) return;
    const willOpen = popup.hidden;
    closeMenus();
    popup.hidden = !willOpen;
    trigger.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
  }

  // --------------------------------------------------------------- actions
  function downloadText(filename, text) {
    const blob = new Blob([text], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    if (a.parentNode) a.parentNode.removeChild(a);
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  async function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      try { await navigator.clipboard.writeText(text); return true; } catch (err) { /* fall through */ }
    }
    try {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand('copy');
      if (ta.parentNode) ta.parentNode.removeChild(ta);
      return ok;
    } catch (err) {
      return false;
    }
  }

  async function runRecompute() {
    const btn = $('btn-recompute');
    if (btn) btn.disabled = true;
    const res = await api('api/v1/engine/recompute', { method: 'POST' });
    if (btn) btn.disabled = false;
    if (!res.ok) {
      showToast('Recompute failed: ' + errorText(res.error), 'error');
      return;
    }
    const doc = res.data;
    state.signal = doc;
    state.signalError = null;
    showToast('Signal computed: ' + doc.action_label + ' (' + doc.status + ')', doc.status === 'OK' ? 'ok' : 'warn');
    await loadStatus();
    if (state.activeTab === 'overview') {
      await refreshOverview();
    } else if (state.activeTab === 'signals') {
      await loadSignals();
      selectSignal(doc.id);
    } else if (state.activeTab === 'broker') {
      renderBroker();
    } else if (state.activeTab === 'evaluation') {
      await loadEvaluation();
      renderEvaluation();
    }
    await loadMarketState();
  }

  function showAbout() {
    const st = state.status;
    const ver = (st && st.service && st.service.version) || '0.1.0';
    const phase = (st && st.service && st.service.phase !== undefined) ? st.service.phase : 0;
    openModal({
      title: 'About PREDICTIVE ENGINE',
      bodyHtml: '<p>Quant signal machine for MetaTrader 5 (signal only; the EA Connector never opens orders).</p>' +
        '<dl class="kv"><dt>Version</dt><dd>' + escapeHtml('v' + ver) + '</dd>' +
        '<dt>Phase</dt><dd>' + escapeHtml('Phase ' + phase + ' - Foundation &amp; Contracts') + '</dd>' +
        '<dt>Schema</dt><dd>' + escapeHtml((st && st.service && st.service.schema_version) || '1.0.0') + '</dd>' +
        '<dt>Data feed</dt><dd>' + escapeHtml((st && st.active && st.active.feed) || 'fixture') + '</dd>' +
        '<dt>API docs</dt><dd><a href="api/docs" target="_blank" rel="noopener">api/docs</a></dd></dl>' +
        '<p style="margin-top:var(--sp-3)">Phase 0 uses a deterministic fixture feed. The strategy stub never emits a directional signal.</p>',
      actions: [{ label: 'Close' }],
    });
  }

  function confirmExit() {
    openModal({
      title: 'Exit PREDICTIVE ENGINE',
      bodyHtml: '<p>This stops the signal engine and shuts down the local API server. Running trades are not touched (the EA never opens orders).</p>',
      actions: [
        { label: 'Cancel' },
        {
          label: 'Shut down',
          kind: 'danger',
          close: false,
          onClick: async () => {
            const res = await api('api/v1/engine/shutdown', { method: 'POST' });
            closeModal();
            openModal({
              title: 'Server shutting down',
              bodyHtml: res.ok
                ? '<p>The engine has stopped and the server is closing. You can close this browser tab.</p>'
                : '<p>Shutdown request failed: ' + escapeHtml(errorText(res.error)) + '</p>',
              actions: [{ label: 'Close' }],
            });
            applyChrome();
            loadStatus();
          },
        },
      ],
    });
  }

  async function exportSignal() {
    const res = await api('api/v1/signal');
    if (!res.ok) {
      const code = res.error && res.error.code;
      if (code === 'NO_SIGNAL') showToast('No signal to export yet. Press Recompute first.', 'warn');
      else showToast('Export failed: ' + errorText(res.error), 'error');
      return;
    }
    const doc = res.data;
    downloadText('signal-' + doc.id + '.json', JSON.stringify(doc, null, 2));
    showToast('Exported signal ' + doc.id, 'ok');
  }

  async function refreshActiveTab() {
    await loadStatus();
    if (state.activeTab === 'overview') await refreshOverview();
    else if (state.activeTab === 'signals') { await loadTemplates(); await loadSignals(); }
    else if (state.activeTab === 'settings') await loadSettings();
    else if (state.activeTab === 'broker') await refreshBroker();
    else if (state.activeTab === 'evaluation') { await loadTemplates(); await loadEvaluation(); renderEvaluation(); }
    else if (state.activeTab === 'logs') { state.logInitial.loaded = false; await loadInitialLogs(); renderLogs(); }
  }

  async function doAction(action) {
    closeMenus();
    switch (action) {
      case 'start': {
        const res = await api('api/v1/engine/start', { method: 'POST' });
        if (res.ok) showToast(res.data.changed ? 'Engine started.' : 'Engine was already running.', 'ok');
        else showToast('Start failed: ' + errorText(res.error), 'error');
        await loadStatus();
        break;
      }
      case 'stop': {
        const res = await api('api/v1/engine/stop', { method: 'POST' });
        if (res.ok) showToast(res.data.changed ? 'Engine stopped.' : 'Engine was already stopped.', 'ok');
        else showToast('Stop failed: ' + errorText(res.error), 'error');
        await loadStatus();
        break;
      }
      case 'recompute':
        await runRecompute();
        break;
      case 'toggle-optional-sources':
        state.showOptionalSources = !state.showOptionalSources;
        renderSettings();
        break;
      case 'export':
        await exportSignal();
        break;
      case 'refresh':
        await refreshActiveTab();
        showToast('Refreshed.', 'ok');
        break;
      case 'exit':
        confirmExit();
        break;
      case 'about':
        showAbout();
        break;
      case 'open-docs':
        window.open('api/docs', '_blank', 'noopener');
        break;
      case 'overview-retry':
        await refreshOverview();
        break;
      case 'signals-retry':
        await loadSignals();
        break;
      case 'settings-retry':
        await loadSettings();
        break;
      case 'settings-apply':
        await applySettings();
        break;
      case 'settings-discard':
        discardSettings();
        break;
      case 'engine-restart':
        confirmRestartEngine();
        break;
      case 'profile-apply':
        await saveCommissionOverride(false);
        break;
      case 'profile-reset':
        await saveCommissionOverride(true);
        break;
      case 'broker-retry':
        await refreshBroker();
        break;
      case 'eval-retry':
        await loadTemplates();
        await loadEvaluation();
        renderEvaluation();
        break;
      case 'eval-run':
        await runEvaluation();
        break;
      case 'logs-retry':
        state.logInitial.loaded = false;
        state.logInitial.error = null;
        await loadInitialLogs();
        renderLogs();
        break;
      case 'signals-clear': {
        ['sig-f-symbol', 'sig-f-timeframe', 'sig-f-status', 'sig-f-action', 'sig-f-template'].forEach((id) => {
          const el = $(id);
          if (el) el.value = '';
        });
        readFilters();
        state.signals.offset = 0;
        await loadSignals();
        break;
      }
      case 'eval-copy': {
        const activeReport = state.walkForward && state.walkForward.active;
        if (!activeReport) break;
        const okEval = await copyText(JSON.stringify(activeReport, null, 2));
        showToast(okEval ? 'Evaluation report JSON copied to clipboard.' : 'Copy failed; select the text manually.', okEval ? 'ok' : 'error');
        break;
      }
      case 'detail-copy': {
        if (!state.selectedSignal) break;
        const ok = await copyText(JSON.stringify(state.selectedSignal, null, 2));
        showToast(ok ? 'Signal JSON copied to clipboard.' : 'Copy failed; select the text manually.', ok ? 'ok' : 'error');
        break;
      }
      case 'detail-download': {
        if (!state.selectedSignal) break;
        const sig = state.selectedSignal;
        downloadText('signal-' + sig.id + '.json', JSON.stringify(sig, null, 2));
        showToast('Downloaded signal ' + sig.id, 'ok');
        break;
      }
      case 'open-signals':
        switchTab('signals');
        break;
      case 'open-logs':
        switchTab('logs');
        break;
      default:
        break;
    }
  }

  // ------------------------------------------------------------------ events
  function bindEvents() {
    document.addEventListener('click', (event) => {
      const target = event.target;
      if (!(target instanceof Element)) return;

      const trigger = target.closest('.menu-trigger');
      if (trigger) {
        toggleMenu(trigger);
        return;
      }
      if (!target.closest('.menu')) closeMenus();

      const tabJump = target.closest('[data-tab-jump]');
      if (tabJump) {
        closeMenus();
        switchTab(tabJump.dataset.tabJump);
        return;
      }
      const tabBtn = target.closest('.tab[data-tab]');
      if (tabBtn) {
        switchTab(tabBtn.dataset.tab);
        return;
      }
      const actionEl = target.closest('[data-action]');
      if (actionEl) {
        if (actionEl.disabled) return;
        doAction(actionEl.dataset.action);
        return;
      }
      const sectionBtn = target.closest('[data-settings-section]');
      if (sectionBtn) {
        state.settingsSection = sectionBtn.dataset.settingsSection;
        $$('[data-settings-section]').forEach((b) => b.classList.toggle('active', b === sectionBtn));
        renderSettings();
        return;
      }
      const detailBtn = target.closest('[data-detail-tab]');
      if (detailBtn) {
        state.detailTab = detailBtn.dataset.detailTab;
        renderDetail();
        return;
      }
      const row = target.closest('tr[data-signal-id]');
      if (row) {
        const id = row.dataset.signalId;
        if (state.activeTab === 'overview') {
          switchTab('signals');
          selectSignal(id);
        } else {
          selectSignal(id);
        }
      }
    });

    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') {
        if (!$('modal').hidden) { closeModal(); return; }
        closeMenus();
        return;
      }
      if ((event.ctrlKey || event.metaKey) && !event.shiftKey && !event.altKey && event.key.toLowerCase() === 'l') {
        event.preventDefault();
        if (state.activeTab !== 'logs') switchTab('logs');
        const input = $('log-filter');
        if (input) input.focus();
        return;
      }
      const fkeys = { F1: 'overview', F2: 'signals', F3: 'settings', F4: 'broker', F5: 'evaluation', F6: 'logs' };
      if (fkeys[event.key]) {
        event.preventDefault();
        switchTab(fkeys[event.key]);
        const btn = document.querySelector('.tab[data-tab="' + fkeys[event.key] + '"]');
        if (btn) btn.focus();
        return;
      }
      // Arrow-key navigation inside the tab strip.
      const active = document.activeElement;
      if (active && active.classList && active.classList.contains('tab') && (event.key === 'ArrowRight' || event.key === 'ArrowLeft')) {
        event.preventDefault();
        const idx = TAB_ORDER.indexOf(state.activeTab);
        const next = (idx + (event.key === 'ArrowRight' ? 1 : TAB_ORDER.length - 1)) % TAB_ORDER.length;
        switchTab(TAB_ORDER[next]);
        const btn = document.querySelector('.tab[data-tab="' + TAB_ORDER[next] + '"]');
        if (btn) btn.focus();
      }
    });

    $('ctx-symbol').addEventListener('change', (event) => {
      const value = event.target.value;
      applyContextChange((cfg) => { cfg.symbol.symbol = value; }, 'symbol ' + value);
    });
    $('ctx-timeframe').addEventListener('change', (event) => {
      const value = event.target.value;
      applyContextChange((cfg) => { cfg.symbol.timeframe = value; }, 'timeframe ' + value);
    });
    $('ctx-template').addEventListener('change', (event) => {
      const value = event.target.value;
      applyContextChange((cfg) => { cfg.strategy.template = value; }, 'template ' + value);
    });
    const settingsBody = $('settings-body');
    if (settingsBody) {
      const onSettingField = (event) => {
        const target = event.target;
        if (target && target.dataset && target.dataset.settingPath) applySettingField(target);
      };
      settingsBody.addEventListener('input', onSettingField);
      settingsBody.addEventListener('change', onSettingField);
    }

    $('sig-filters').addEventListener('submit', (event) => {
      event.preventDefault();
      readFilters();
      state.signals.offset = 0;
      loadSignals();
    });
    $('sig-reset').addEventListener('click', () => doAction('signals-clear'));
    $('sig-prev').addEventListener('click', () => {
      state.signals.offset = Math.max(0, state.signals.offset - state.signals.limit);
      loadSignals();
    });
    $('sig-next').addEventListener('click', () => {
      if (state.signals.offset + state.signals.limit < state.signals.total) {
        state.signals.offset += state.signals.limit;
        loadSignals();
      }
    });

    $('log-level').addEventListener('change', renderLogs);
    $('log-filter').addEventListener('input', renderLogs);
    $('log-pause').addEventListener('click', () => {
      state.eventsPaused = !state.eventsPaused;
      const txt = $('log-pause-text');
      if (state.eventsPaused) {
        if (txt) txt.textContent = 'Resume';
        showToast('Log stream paused. New events are buffered.', 'info');
      } else {
        if (state.logBuffer.length) {
          state.events = state.events.concat(state.logBuffer);
          if (state.events.length > 2000) state.events = state.events.slice(-2000);
          sortEvents();
          state.logBuffer = [];
        }
        if (txt) txt.textContent = 'Pause';
        renderLogs();
        showToast('Log stream resumed.', 'ok');
      }
    });
    $('log-clear').addEventListener('click', () => {
      state.events = [];
      state.logBuffer = [];
      renderLogs();
      renderOverviewEvents();
      showToast('Log view cleared. Server history is unchanged.', 'info');
    });
    $('log-autoscroll').addEventListener('change', renderLogs);

    $('modal-close').addEventListener('click', closeModal);
    $('modal').addEventListener('click', (event) => {
      if (event.target === $('modal')) closeModal();
    });
    window.addEventListener('beforeunload', () => {
      if (state.sse) {
        try { state.sse.close(); } catch (err) { /* ignore */ }
      }
      if (state.sseRetryTimer) clearTimeout(state.sseRetryTimer);
    });
  }

  function init() {
    bindEvents();
    updateClock();
    updateSseChrome();
    connectSSE();
    setInterval(updateClock, 1000);
    setInterval(() => { loadStatus(); }, 5000);
    Promise.all([loadStatus(), loadSettings(), loadTemplates(), loadInitialLogs()]).then(() => {
      syncTitlebar();
      populateSignalFilters();
      switchTab('overview');
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
