'use strict';
/* Generic media job runner: single-page UI. No build step, no dependencies.
 * Everything pipeline-specific comes from /api/state (webapp_pipelines.py on the server). */

// ---------------------------------------------------------------------------
// Constants & small helpers
// ---------------------------------------------------------------------------

const ACTIVE = new Set(['preparing', 'queued', 'running']);
const TERMINAL = new Set(['done', 'failed', 'canceled']);
const STATE_LABEL = {
  created: 'создано', uploading: 'загрузка', preparing: 'подготовка', prepped: 'готово к запуску',
  queued: 'в очереди', running: 'выполняется', done: 'готово', failed: 'ошибка', canceled: 'отменено',
};
const STATE_CLASS = { preparing: 'run', queued: 'run', running: 'run', prepped: 'warn', done: 'ok', failed: 'err' };
const ANSI_RE = /\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)/g;
const VIDEO_RE = /\.(mp4|m4v|mov|webm|mkv|avi|gif)$/i;
const IMAGE_RE = /\.(png|jpe?g|webp|bmp|tiff?|gif|heic|avif)$/i;
const LOG_MAX_LINES = 3000;
const UPLOAD_BATCH_FILES = 20;
const UPLOAD_BATCH_BYTES = 64 * 1024 * 1024;

const enc = encodeURIComponent;
const $ = (sel) => document.querySelector(sel);
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const withBust = (url) => `${url}${url.includes('?') ? '&' : '?'}t=${Date.now()}`;

/** Create an element: h('div', {class: 'x', onclick: fn}, 'text', child, [more]) */
function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [key, val] of Object.entries(attrs || {})) {
    if (val == null || val === false) continue;
    if (key === 'class') el.className = val;
    else if (key.startsWith('on') && typeof val === 'function') el.addEventListener(key.slice(2), val);
    else if (key === 'value') el.value = val;
    else if (val === true) el.setAttribute(key, '');
    else el.setAttribute(key, String(val));
  }
  for (const child of children.flat(Infinity)) {
    if (child == null || child === false) continue;
    el.append(child instanceof Node ? child : String(child));
  }
  return el;
}

function fmtBytes(n) {
  if (n == null || isNaN(n)) return '';
  const units = ['Б', 'КБ', 'МБ', 'ГБ', 'ТБ'];
  let i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return `${i ? n.toFixed(n < 10 ? 1 : 0) : n} ${units[i]}`;
}

function fmtTime(iso) {
  if (!iso) return '—';
  return new Date(iso).toLocaleString('ru-RU', {
    day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit',
  });
}

function fmtDuration(fromIso, toIso) {
  if (!fromIso) return '';
  const sec = Math.max(0, Math.round(((toIso ? new Date(toIso) : new Date()) - new Date(fromIso)) / 1000));
  const hh = Math.floor(sec / 3600), mm = Math.floor((sec % 3600) / 60), ss = sec % 60;
  if (hh) return `${hh} ч ${mm} мин`;
  if (mm) return `${mm} мин ${ss} с`;
  return `${ss} с`;
}

/** replaceChildren() that skips null/false (replaceChildren(null) would insert the text "null"). */
function fill(el, ...children) {
  el.replaceChildren(...children.flat(Infinity).filter((c) => c != null && c !== false));
  return el;
}

function stateBadge(state) {
  return h('span', { class: `badge ${STATE_CLASS[state] || ''}` }, STATE_LABEL[state] || state || '—');
}

function emptyBox(title, text) {
  return h('div', { class: 'empty' }, h('b', {}, title), text ? h('div', {}, text) : null);
}

function toast(msg, kind = 'info', ms) {
  const el = h('div', { class: `toast ${kind}`, onclick: () => el.remove() }, msg);
  $('#toasts').append(el);
  setTimeout(() => el.remove(), ms || (kind === 'error' ? 9000 : 4500));
}

function confirmBox(title, text, okLabel = 'OK', danger = false) {
  const dlg = $('#confirm');
  return new Promise((resolve) => {
    dlg.replaceChildren(h('form', { method: 'dialog' },
      h('h3', {}, title),
      text ? h('p', {}, text) : null,
      h('div', { class: 'row end' },
        h('button', { class: 'btn', value: 'cancel' }, 'Отмена'),
        h('button', { class: danger ? 'btn danger' : 'btn primary', value: 'ok' }, okLabel))));
    dlg.returnValue = '';
    dlg.addEventListener('close', () => resolve(dlg.returnValue === 'ok'), { once: true });
    dlg.showModal();
  });
}

/** Run fn now and then every ms until the returned stop() is called. */
function every(ms, fn) {
  let timer = null;
  let stopped = false;
  const tick = async () => {
    try { await fn(); } catch (e) { console.warn(e); }
    if (!stopped) timer = setTimeout(tick, ms);
  };
  tick();
  return () => { stopped = true; clearTimeout(timer); };
}

function autoGrow(el) {
  el.style.height = 'auto';
  el.style.height = `${Math.min(el.scrollHeight + 2, 420)}px`;
}

// ---------------------------------------------------------------------------
// API
// ---------------------------------------------------------------------------

function goLogin() {
  if (location.pathname !== '/login') location.href = '/login';
}

function errText(data, status) {
  if (data && typeof data === 'object') {
    const d = data.detail ?? data.message ?? data.error;
    if (typeof d === 'string') return d;
    if (Array.isArray(d)) return d.map((x) => x.msg || JSON.stringify(x)).join('; ');
  }
  if (typeof data === 'string' && data.trim() && data.length < 300 && !data.includes('<')) return data.trim();
  return `Ошибка сервера (HTTP ${status})`;
}

async function api(method, url, body) {
  const opt = { method, headers: { Accept: 'application/json' } };
  if (body instanceof FormData) opt.body = body;
  else if (body !== undefined) {
    opt.headers['Content-Type'] = 'application/json';
    opt.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(url, opt);
  } catch {
    const err = new Error('Нет связи с сервером');
    err.network = true;
    throw err;
  }
  if (res.status === 401) goLogin();
  const isJson = (res.headers.get('content-type') || '').includes('application/json');
  const data = isJson ? await res.json().catch(() => null) : await res.text().catch(() => '');
  if (!res.ok) {
    const err = new Error(errText(data, res.status));
    Object.assign(err, { status: res.status, json: isJson, data });
    throw err;
  }
  return data;
}

/** Multipart upload with progress (XHR: fetch has no upload progress). */
function uploadFiles(jobId, name, files, append, onProgress) {
  const bytes = files.reduce((sum, f) => sum + f.size, 0);
  return new Promise((resolve, reject) => {
    const fd = new FormData();
    for (const f of files) fd.append('files', f, f.name);
    const xhr = new XMLHttpRequest();
    xhr.open('POST', `/api/jobs/${enc(jobId)}/upload/${enc(name)}${append ? '?append=true' : ''}`);
    xhr.upload.onprogress = (e) => { if (e.total) onProgress?.((e.loaded / e.total) * bytes); };
    xhr.onload = () => {
      let data = null;
      try { data = JSON.parse(xhr.responseText); } catch { data = xhr.responseText; }
      if (xhr.status === 401) goLogin();
      if (xhr.status >= 200 && xhr.status < 300) resolve(data);
      else reject(new Error(errText(data, xhr.status)));
    };
    xhr.onerror = () => reject(new Error('Загрузка прервана: нет связи с сервером'));
    xhr.send(fd);
  });
}

// ---------------------------------------------------------------------------
// App state & router
// ---------------------------------------------------------------------------

const APP = { state: null, system: null, cleanups: [], viewGen: 0 };

function onCleanup(fn) { APP.cleanups.push(fn); }

/** Returns alive(): false once the user navigated to another view. */
function viewToken() {
  const gen = APP.viewGen;
  return () => gen === APP.viewGen;
}

async function loadState() {
  APP.state = await api('GET', '/api/state');
  return APP.state;
}
const pipelineById = (id) => (APP.state?.pipelines || []).find((p) => p.id === id);
const stageById = (id) => (APP.state?.stages || []).find((s) => s.id === id);

function route() {
  for (const fn of APP.cleanups.splice(0)) {
    try { fn(); } catch (e) { console.warn(e); }
  }
  APP.viewGen++;
  const parts = location.hash.replace(/^#\/?/, '').split('/');
  const name = parts[0] || '';
  const arg = parts[1] ? decodeURIComponent(parts[1]) : null;
  const views = { stages: viewStages, new: viewNew, jobs: viewJobs, job: viewJob };
  if (!views[name] || (name === 'job' && !arg)) {
    location.replace('#/new');
    return;
  }
  const navName = name === 'job' ? 'jobs' : name;
  document.querySelectorAll('.nav a').forEach((a) => a.classList.toggle('active', a.dataset.nav === navName));
  const root = $('#view');
  root.replaceChildren();
  window.scrollTo(0, 0);
  Promise.resolve(views[name](root, arg)).catch((e) => {
    root.append(h('div', { class: 'note err' }, `Ошибка: ${e.message}`));
  });
}

// ---------------------------------------------------------------------------
// Header: GPU, disk, running job, terminate
// ---------------------------------------------------------------------------

async function refreshSystem() {
  const s = await api('GET', '/api/system');
  APP.system = s;
  const gpuEl = $('#sys-gpu');
  if (s.gpu && s.gpu.length) {
    const g = s.gpu[0];
    const many = s.gpu.length > 1 ? ` ×${s.gpu.length}` : '';
    const mem = g.mem_total_mb ? ` · ${(g.mem_used_mb / 1024).toFixed(1)}/${Math.round(g.mem_total_mb / 1024)} ГБ` : '';
    const util = g.util != null ? ` · ${Math.round(g.util)}%` : '';
    gpuEl.textContent = `${g.name}${many}${mem}${util}`;
  } else {
    gpuEl.textContent = 'GPU: нет данных';
  }
  const diskEl = $('#sys-disk');
  if (s.disk) {
    diskEl.textContent = `Диск: ${s.disk.free_gb} ГБ свободно`;
    diskEl.title = `${s.disk.path}: свободно ${s.disk.free_gb} из ${s.disk.total_gb} ГБ`;
  } else {
    diskEl.textContent = 'Диск: —';
  }
  const run = $('#sys-running');
  if (s.running) {
    run.hidden = false;
    run.href = `#/job/${enc(s.running.id)}`;
    run.textContent = `${s.running.title}${s.queued ? ` (+${s.queued} в очереди)` : ''}`;
    run.title = 'Сейчас выполняется';
  } else {
    run.hidden = true;
  }
  $('#logout-form').hidden = !s.auth;
}

async function terminatePod() {
  const ok = await confirmBox(
    'Terminate pod?',
    'Под будет удалён в RunPod. Данные вне сетевого тома пропадут.\nСначала скачайте результаты.',
    'Terminate', true);
  if (!ok) return;
  try {
    const r = await api('POST', '/api/terminate');
    let msg = r.message || (r.ok ? 'Готово' : 'Не удалось');
    if (!r.ok && APP.system && !APP.system.can_terminate) msg += '\n(RUNPOD_API_KEY / RUNPOD_POD_ID не заданы: удалите под в консоли RunPod)';
    toast(msg, r.ok ? 'ok' : 'error', 12000);
  } catch (e) {
    toast(e.message, 'error');
  }
}

// ---------------------------------------------------------------------------
// Live log (SSE) and progress bar
// ---------------------------------------------------------------------------

class Progress {
  constructor() {
    this.bar = h('div', { class: 'bar' });
    this.track = h('div', { class: 'progress indeterminate' }, this.bar);
    this.label = h('div', { class: 'progress-label' });
    this.el = h('div', { hidden: true }, this.track, this.label);
  }

  show(on) { this.el.hidden = !on; }

  set(pct, text) {
    if (pct == null) {
      this.track.classList.add('indeterminate');
      this.bar.style.width = '';
    } else {
      this.track.classList.remove('indeterminate');
      this.bar.style.width = `${Math.max(0, Math.min(100, pct))}%`;
    }
    this.label.textContent = text || '';
  }

  /** Heuristic: use the last "NN%" of the latest log line (tqdm etc.), else indeterminate. */
  fromLine(line) {
    const all = [...String(line).matchAll(/(\d{1,3}(?:\.\d+)?)\s?%/g)];
    const v = all.length ? parseFloat(all[all.length - 1][1]) : NaN;
    if (v >= 0 && v <= 100) this.set(v, `${Math.round(v)}%`);
    else this.set(null, '');
  }
}

class LogView {
  constructor(jobId, opts = {}) {
    this.jobId = jobId;
    this.opts = opts;
    this.placeholder = opts.placeholder || 'Лог пуст';
    this.el = h('pre', { class: 'log empty-log' }, this.placeholder);
    this.lines = [];
    this.cur = '';
    this.cr = false;
    this.es = null;
    this.stopped = true;
    this.failures = 0;
    this.renderQueued = false;
    this.retryTimer = null;
  }

  get running() { return !!this.es; }

  start() {
    this.stopped = false;
    this.connect();
    return this;
  }

  stop() {
    this.stopped = true;
    clearTimeout(this.retryTimer);
    if (this.es) { this.es.close(); this.es = null; }
  }

  connect() {
    if (this.stopped || this.es) return;
    const es = new EventSource(`/api/jobs/${enc(this.jobId)}/events`);
    this.es = es;
    const ok = () => { this.failures = 0; };
    es.addEventListener('phase', () => { ok(); this.reset(); });
    es.addEventListener('log', (e) => { ok(); this.feed(JSON.parse(e.data)); });
    es.addEventListener('state', (e) => { ok(); this.opts.onState?.(JSON.parse(e.data)); });
    es.addEventListener('end', (e) => {
      es.close();
      if (this.es === es) this.es = null;
      this.opts.onEnd?.(JSON.parse(e.data));
      // The stream ends when the job is idle; reconnect if the caller expects activity soon.
      if (!this.stopped && this.opts.keepAlive?.()) this.retry(1500);
    });
    es.onerror = () => {
      // CONNECTING: the browser retries by itself (the server resends the log from the start).
      if (es.readyState === EventSource.CLOSED) {
        if (this.es === es) this.es = null;
        if (++this.failures < 6) this.retry(3000 * this.failures);
      }
    };
  }

  retry(ms) {
    clearTimeout(this.retryTimer);
    this.retryTimer = setTimeout(() => this.connect(), ms);
  }

  /** Reconnect now (e.g. a fast phase finished before the first stream saw it start). */
  refresh() {
    if (this.stopped || this.es) return;
    clearTimeout(this.retryTimer);
    this.connect();
  }

  reset() {
    this.lines = [];
    this.cur = '';
    this.cr = false;
    this.scheduleRender();
  }

  /** Terminal-like feed: "\r" rewinds the current line (progress bars), "\n" ends it. */
  feed(text) {
    text = text.replace(ANSI_RE, '');
    for (const tok of text.split(/(\r\n|\r|\n)/)) {
      if (tok === '\n' || tok === '\r\n') {
        this.lines.push(this.cur);
        this.cur = '';
        this.cr = false;
      } else if (tok === '\r') {
        this.cr = true;
      } else if (tok) {
        if (this.cr) { this.cur = ''; this.cr = false; }
        this.cur += tok;
      }
    }
    if (this.lines.length > LOG_MAX_LINES) this.lines.splice(0, this.lines.length - LOG_MAX_LINES);
    this.scheduleRender();
    this.opts.onLine?.(this.lastLine());
  }

  lastLine() {
    return this.cur || this.lines[this.lines.length - 1] || '';
  }

  scheduleRender() {
    if (this.renderQueued) return;
    this.renderQueued = true;
    requestAnimationFrame(() => {
      this.renderQueued = false;
      const el = this.el;
      const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
      const text = this.lines.join('\n') + (this.lines.length && this.cur ? '\n' : '') + this.cur;
      el.textContent = text || this.placeholder;
      el.classList.toggle('empty-log', !text);
      if (atBottom) el.scrollTop = el.scrollHeight;
    });
  }
}

// ---------------------------------------------------------------------------
// View: Этапы
// ---------------------------------------------------------------------------

async function viewStages(root) {
  const alive = viewToken();
  root.append(h('div', { class: 'page-head' },
    h('h1', {}, 'Этапы'),
    h('p', { class: 'muted' }, 'Зависимости для сценариев. Установки и задания выполняются по очереди, по одному.')));
  const grid = h('div', { class: 'cards' });
  root.append(grid);
  const cards = new Map();

  async function refresh() {
    const st = await loadState();
    if (!alive()) return;
    if (!st.stages.length) {
      cards.clear();
      grid.replaceChildren(emptyBox('Нет этапов', 'Этапы описываются в bin/webapp_pipelines.py (STAGES).'));
      return;
    }
    if (grid.querySelector('.empty')) grid.replaceChildren();
    for (const s of st.stages) {
      let card = cards.get(s.id);
      if (!card) {
        card = stageCard(s, refresh);
        cards.set(s.id, card);
        grid.append(card.el);
      }
      card.update(s);
    }
  }

  onCleanup(every(4000, refresh));
  onCleanup(() => cards.forEach((c) => c.destroy()));
}

function stageCard(initial, refresh) {
  let cur = initial;
  let busy = false;
  let logView = null;
  let logJob = null;
  const title = h('h3');
  const badge = h('span', { class: 'badge' });
  const size = h('div', { class: 'small muted' });
  const status = h('div', { class: 'stage-status small' });
  const btn = h('button', { class: 'btn primary', type: 'button', onclick: install });
  const logBox = h('div', { class: 'stage-log' });
  const el = h('div', { class: 'card' },
    h('div', { class: 'card-head' }, title, badge), size, status, h('div', { class: 'row' }, btn), logBox);

  async function install() {
    if (cur.installed && !(await confirmBox('Переустановить?', `Этап «${cur.title}» уже установлен. Запустить установку ещё раз?`, 'Переустановить'))) return;
    busy = true;
    update(cur);
    try {
      const r = await api('POST', `/api/stages/${enc(cur.id)}/install`);
      toast(r.already ? 'Установка уже идёт' : 'Установка поставлена в очередь', 'ok');
      cur = { ...cur, job: { id: r.job_id, state: 'queued' } };
    } catch (e) {
      toast(e.message, 'error');
    } finally {
      busy = false;
      update(cur);
      refresh().catch(() => {});
    }
  }

  function update(s) {
    cur = s;
    const job = s.job;
    const active = !!job && ACTIVE.has(job.state);
    title.textContent = s.title;
    badge.textContent = s.installed ? 'установлено' : 'не установлено';
    badge.className = `badge ${s.installed ? 'ok' : ''}`;
    size.textContent = s.size_gb != null ? `≈ ${s.size_gb} ГБ` : '';
    btn.textContent = active ? 'Устанавливается…' : (s.installed ? 'Переустановить' : 'Установить');
    btn.className = `btn ${s.installed ? '' : 'primary'}`;
    btn.disabled = busy || active;
    status.replaceChildren();
    if (job) {
      status.append('Последняя установка:', stateBadge(job.state), h('a', { href: `#/job/${enc(job.id)}` }, 'подробнее'));
    }
    // Live log while installing (and after a failure, to see why).
    if (job && (active || job.state === 'failed') && logJob !== job.id) {
      logView?.stop();
      logJob = job.id;
      logView = new LogView(job.id, { keepAlive: () => cur.job?.id === logJob && ACTIVE.has(cur.job.state) });
      logBox.replaceChildren(logView.el);
      logView.start();
    }
  }

  return { el, update, destroy: () => logView?.stop() };
}

// ---------------------------------------------------------------------------
// View: Задания
// ---------------------------------------------------------------------------

async function viewJobs(root) {
  const alive = viewToken();
  root.append(h('div', { class: 'page-head' }, h('h1', {}, 'Задания')));
  const list = h('div', { class: 'job-list' });
  root.append(list);

  async function refresh() {
    const jobs = await api('GET', '/api/jobs');
    if (!alive()) return;
    if (!jobs.length) {
      list.replaceChildren(emptyBox('Нет заданий', h('a', { href: '#/new' }, 'Создать новое задание')));
      return;
    }
    list.replaceChildren(...jobs.map((j) => h('a', { class: 'job-row', href: `#/job/${enc(j.id)}` },
      h('div', { class: 'job-main' },
        h('div', { class: 'job-title' }, j.title || j.id),
        h('div', { class: 'small muted job-sub' },
          `${j.kind === 'install' ? 'Установка' : 'Запуск'} · ${fmtTime(j.created_at)} · `, h('span', { class: 'mono' }, j.id))),
      stateBadge(j.state))));
  }

  onCleanup(every(4000, refresh));
}

// ---------------------------------------------------------------------------
// View: job page
// ---------------------------------------------------------------------------

async function viewJob(root, id) {
  const alive = viewToken();
  let job = null;
  let actionsKey = null;
  let outputsKey = null;

  const title = h('h1', {}, '…');
  const badges = h('span', { class: 'row' });
  const meta = h('div', { class: 'job-meta' });
  const progress = new Progress();
  const errBox = h('div');
  const actions = h('div', { class: 'actions' });
  const logLinks = h('span', { class: 'small log-links' });
  const outBox = h('div', {}, h('p', { class: 'muted' }, '…'));
  const outPanel = h('section', { class: 'panel' }, h('h2', {}, 'Результаты'), outBox);
  const logView = new LogView(id, {
    keepAlive: () => alive() && !!job && ACTIVE.has(job.state),
    onState: () => { refresh().catch(() => {}); },
    onLine: (line) => { if (job?.state === 'running' || job?.state === 'preparing') progress.fromLine(line); },
  });

  root.append(
    h('div', { class: 'page-head' },
      h('div', { class: 'small' }, h('a', { href: '#/jobs' }, '← Все задания')),
      h('div', { class: 'job-head' }, title, badges),
      meta),
    progress.el, errBox, actions,
    h('section', { class: 'panel' }, h('div', { class: 'section-head' }, h('h2', {}, 'Лог'), logLinks), logView.el),
    outPanel);
  onCleanup(() => logView.stop());

  async function refresh() {
    let s;
    try {
      s = await api('GET', `/api/jobs/${enc(id)}/status`);
    } catch (e) {
      if (e.status === 404 && alive()) {
        logView.stop();
        root.replaceChildren(emptyBox('Задание не найдено', h('a', { href: '#/jobs' }, 'К списку заданий')));
      }
      throw e;
    }
    if (!alive()) return;
    const prev = job;
    job = s;

    title.textContent = s.title || s.id;
    fill(badges, stateBadge(s.state),
      s.cancel_requested && ACTIVE.has(s.state) ? h('span', { class: 'badge warn' }, 'отменяется…') : null);
    const pipe = s.pipeline_id ? pipelineById(s.pipeline_id) : null;
    fill(meta,
      h('span', {}, s.kind === 'install' ? `Установка этапа ${s.stage}` : `Сценарий: ${pipe ? pipe.title : s.pipeline_id}`),
      h('span', { class: 'mono' }, s.id),
      h('span', {}, `Создано: ${fmtTime(s.created_at)}`),
      s.started_at ? h('span', {}, `Старт: ${fmtTime(s.started_at)}`) : null,
      s.finished_at ? h('span', {}, `Конец: ${fmtTime(s.finished_at)}`) : null,
      s.started_at ? h('span', {}, `Длительность: ${fmtDuration(s.started_at, s.finished_at)}`) : null);

    progress.show(ACTIVE.has(s.state));
    if (s.queue_position) progress.set(null, `В очереди: №${s.queue_position}`);
    else if (!prev || prev.state !== s.state) progress.set(null, '');

    fill(errBox, s.state === 'failed' && s.error ? h('pre', { class: 'error-box' }, s.error) : null);

    const key = [s.state, s.cancel_requested, s.prepped_at].join('|');
    if (key !== actionsKey) {
      actionsKey = key;
      actions.replaceChildren(...jobActions(s));
    }
    logLinks.replaceChildren(...(s.logs || []).map((p) => h('a', {
      href: `/files/${enc(s.id)}/logs/${p}.log`, target: '_blank', rel: 'noopener',
    }, `${p}.log`)));
    if (!logView.running && ACTIVE.has(s.state)) logView.start();

    outPanel.hidden = s.kind !== 'run';
    const okey = `${s.state}|${s.finished_at}`;
    if (s.kind === 'run' && okey !== outputsKey) {
      outputsKey = okey;
      const list = await api('GET', `/api/jobs/${enc(id)}/outputs`);
      if (alive()) outBox.replaceChildren(renderOutputs(list, s));
    }
  }

  function jobActions(s) {
    const items = [h('a', { class: 'btn', href: `/api/jobs/${enc(s.id)}/zip`, download: `${s.id}.zip` }, 'Скачать всё (zip)')];
    if (s.kind === 'run' && ['created', 'uploading', 'prepped'].includes(s.state)) {
      items.push(h('a', { class: 'btn primary', href: `#/new/${enc(s.id)}` },
        s.state === 'prepped' ? 'Продолжить: разметка и запуск' : 'Продолжить настройку'));
    }
    if (s.kind === 'run' && TERMINAL.has(s.state) && s.prepped_at) {
      items.push(h('button', { class: 'btn', type: 'button', onclick: rerun }, 'Запустить снова'));
    }
    if (!TERMINAL.has(s.state)) {
      items.push(h('button', { class: 'btn danger', type: 'button', onclick: cancel, disabled: !!s.cancel_requested }, 'Отмена'));
    }
    if (!ACTIVE.has(s.state)) {
      items.push(h('button', { class: 'btn danger', type: 'button', onclick: remove }, 'Удалить'));
    }
    return items;
  }

  async function cancel() {
    if (!(await confirmBox('Отменить задание?', ACTIVE.has(job?.state) ? 'Процесс получит SIGTERM, через 10 с — SIGKILL.' : ''))) return;
    try {
      const r = await api('POST', `/api/jobs/${enc(id)}/cancel`);
      toast(r.message || (r.ok ? 'Отменено' : 'Не удалось отменить'), r.ok ? 'ok' : 'error');
    } catch (e) { toast(e.message, 'error'); }
    refresh().catch(() => {});
  }

  async function rerun() {
    try {
      await api('POST', `/api/jobs/${enc(id)}/run`);
      toast('Задание поставлено в очередь', 'ok');
    } catch (e) { toast(e.message, 'error'); }
    refresh().catch(() => {});
  }

  async function remove() {
    if (!(await confirmBox('Удалить задание?', `Папка задания ${id} со всеми входными файлами и результатами будет удалена с диска.`, 'Удалить', true))) return;
    try {
      await api('DELETE', `/api/jobs/${enc(id)}`);
      toast('Задание удалено', 'ok');
      location.hash = '#/jobs';
    } catch (e) { toast(e.message, 'error'); }
  }

  if (!APP.state) await loadState().catch(() => {});
  logView.start();
  onCleanup(every(3000, refresh));
}

function renderOutputs(list, s) {
  if (!list.length) {
    let text = 'Пока нет результатов.';
    if (s.state === 'done') text = 'Сценарий не вернул файлов.';
    else if (ACTIVE.has(s.state)) text = 'Появятся после завершения.';
    return h('p', { class: 'muted' }, text);
  }
  const videos = list.filter((o) => o.type === 'video');
  const images = list.filter((o) => o.type === 'image');
  const files = list.filter((o) => o.type !== 'video' && o.type !== 'image');
  const frag = document.createDocumentFragment();
  if (videos.length) {
    frag.append(h('div', { class: 'outputs-videos' }, videos.map((o) => h('figure', { class: 'out-item' },
      h('video', { src: o.url, controls: true, preload: 'metadata', playsinline: true }),
      h('figcaption', { title: o.name }, h('a', { href: `${o.url}?download=1` }, o.name), ` · ${fmtBytes(o.size)}`)))));
  }
  if (images.length) {
    frag.append(h('div', { class: 'outputs-images' }, images.map((o) => h('figure', { class: 'out-item' },
      h('a', { href: o.url, target: '_blank', rel: 'noopener' }, h('img', { src: o.url, loading: 'lazy', alt: o.name })),
      h('figcaption', { title: o.name }, o.name)))));
  }
  if (files.length) {
    frag.append(h('ul', { class: 'out-files' }, files.map((o) => h('li', {},
      h('a', { href: `${o.url}?download=1` }, o.name), ` · ${fmtBytes(o.size)}`))));
  }
  return frag;
}

// ---------------------------------------------------------------------------
// View: Новое задание (wizard). Its state lives in W and survives view switches.
// ---------------------------------------------------------------------------

function newWizard(keep) {
  return {
    pipelineId: keep?.pipelineId ?? null,
    params: keep?.params ? { ...keep.params } : null,
    files: {},          // input name -> File[] picked in this browser
    remote: {},         // input name -> file names already on the server for jobId
    uploadedSig: {},    // input name -> signature of the local files uploaded to jobId
    jobId: null,
    jobSig: null,       // pipeline + params the job was created with
    locked: false,      // resumed job: pipeline and params are fixed
    step: 'form',       // 'form' | 'ready' (prepped: picker + run)
    prep: null,         // {picker, frame_url, has_points, has_mask}
    busy: false,
    busyText: '',
    progress: null,
    prepPending: false,
    message: null,      // {text, kind} persistent status line
  };
}

let W = newWizard();
let WUI = null; // DOM handles of the wizard currently on screen

const fileSig = (files) => files.map((f) => `${f.name}:${f.size}:${f.lastModified}`).join('|');
const paramSig = () => JSON.stringify([W.pipelineId, W.params]);

function defaultParams(p) {
  const out = {};
  for (const o of p?.options || []) out[o.name] = o.default ?? null;
  return out;
}

function fileMatches(file, type) {
  if (type === 'video') return file.type.startsWith('video/') || VIDEO_RE.test(file.name);
  return file.type.startsWith('image/') || IMAGE_RE.test(file.name);
}

function setBusy(on, text = '', progress = null) {
  Object.assign(W, { busy: on, busyText: text, progress });
  WUI?.sync();
}

function invalidatePrep() {
  if (W.step === 'ready') {
    W.step = 'form';
    W.message = { text: 'Файлы или параметры изменены: нажмите «Подготовить» ещё раз.', kind: 'warn' };
  }
  WUI?.sync();
}

function resetWizard() {
  const pid = W.pipelineId;
  W = newWizard({ pipelineId: pid });
  W.params = defaultParams(pipelineById(pid));
  route();
}

async function resumeWizard(id) {
  if (W.busy) {
    toast('Дождитесь окончания текущей подготовки', 'error');
    return;
  }
  try {
    await loadState();
    const s = await api('GET', `/api/jobs/${enc(id)}/status`);
    if (s.kind !== 'run' || !pipelineById(s.pipeline_id)) throw new Error('Это задание нельзя продолжить в мастере');
    W = newWizard({ pipelineId: s.pipeline_id, params: s.params || {} });
    Object.assign(W, { jobId: s.id, locked: true, remote: s.inputs || {} });
    if (s.state === 'prepped') {
      W.step = 'ready';
      W.prep = { picker: s.picker, frame_url: s.frame_url, has_points: s.has_points, has_mask: s.has_mask };
    }
  } catch (e) {
    toast(e.message, 'error');
  }
}

async function viewNew(root, resumeId) {
  const alive = viewToken();
  if (resumeId) {
    await resumeWizard(resumeId);
    if (alive()) location.replace('#/new');
    return;
  }
  root.append(h('div', { class: 'page-head' }, h('h1', {}, 'Новое задание')));
  const st = await loadState();
  if (!alive()) return;
  if (!st.pipelines.length) {
    root.append(emptyBox('Нет сценариев', 'Сценарии описываются в bin/webapp_pipelines.py (PIPELINES).'));
    return;
  }
  if (!pipelineById(W.pipelineId)) W = newWizard({ pipelineId: st.pipelines[0].id });
  if (!W.params) W.params = defaultParams(pipelineById(W.pipelineId));
  const box = h('div', { class: 'wizard' });
  root.append(box);
  renderWizard(box);
  onCleanup(() => { WUI?.destroy(); WUI = null; });
}

function renderWizard(box) {
  WUI?.destroy();
  const p = pipelineById(W.pipelineId);
  const ui = { controls: [], zones: [], logView: null, tool: null };
  ui.destroy = () => { ui.logView?.stop(); };
  ui.sync = () => syncWizard(ui);
  WUI = ui;

  // 1. pipeline
  const select = h('select', {
    onchange: () => {
      W = newWizard({ pipelineId: select.value });
      W.params = defaultParams(pipelineById(W.pipelineId));
      renderWizard(box);
    },
  }, APP.state.pipelines.map((x) => h('option', { value: x.id }, x.title)));
  select.value = W.pipelineId;
  ui.select = select;
  const stage = p.stage ? stageById(p.stage) : null;
  let stageNote = null;
  if (p.stage && !stage) stageNote = h('div', { class: 'note warn' }, `Этап «${p.stage}» не описан в STAGES.`);
  else if (stage && !stage.installed) {
    stageNote = h('div', { class: 'note warn' }, `Этап «${stage.title}» не установлен. `,
      h('a', { href: '#/stages' }, 'Установить на вкладке «Этапы»'), '.');
  }
  const lockedNote = W.locked ? h('div', { class: 'note' }, 'Продолжение задания ',
    h('a', { class: 'mono', href: `#/job/${enc(W.jobId)}` }, W.jobId),
    '. Сценарий и параметры зафиксированы. ',
    h('button', { class: 'btn small', type: 'button', onclick: () => { if (!W.busy) resetWizard(); } }, 'Начать новое задание')) : null;
  const sec1 = h('section', { class: 'panel' }, h('h2', {}, '1. Сценарий'),
    h('div', { class: 'field' }, select),
    p.description ? h('p', { class: 'muted' }, p.description) : null,
    stageNote, lockedNote);

  // 2. inputs
  const sec2 = h('section', { class: 'panel' }, h('h2', {}, '2. Входные файлы'));
  if (!p.inputs.length) sec2.append(h('p', { class: 'muted' }, 'Сценарий не требует файлов.'));
  for (const inp of p.inputs) sec2.append(dropZone(inp, ui));

  // 3. options
  const sec3 = h('section', { class: 'panel' }, h('h2', {}, '3. Параметры'));
  if (!p.options.length) sec3.append(h('p', { class: 'muted' }, 'Нет параметров.'));
  else sec3.append(h('div', { class: 'options-grid' }, p.options.map((o) => optionField(o, ui))));

  // 4. prepare
  ui.prepBtn = h('button', { class: 'btn primary big', type: 'button', onclick: doPrepare }, 'Подготовить');
  ui.status = h('div', { class: 'small' });
  ui.progress = new Progress();
  ui.logBox = h('div');
  const sec4 = h('section', { class: 'panel' }, h('div', { class: 'row' }, ui.prepBtn, ui.status), ui.progress.el, ui.logBox);

  // 5. picker + run (filled after a successful prep)
  ui.readyBox = h('section', { class: 'panel', hidden: true });

  box.replaceChildren(sec1, sec2, sec3, sec4, ui.readyBox);
  ui.sync();
  if (W.busy && W.prepPending) showPrepLog(ui);
  if (W.step === 'ready') renderReady(ui);
}

function syncWizard(ui) {
  if (WUI !== ui) return;
  ui.select.disabled = W.busy || W.locked;
  ui.controls.forEach((c) => { c.disabled = W.busy || W.locked; });
  ui.zones.forEach((z) => z.classList.toggle('disabled', W.busy));
  ui.prepBtn.disabled = W.busy;
  ui.prepBtn.textContent = W.busy ? 'Подготовка…' : (W.step === 'ready' || W.jobId ? 'Подготовить заново' : 'Подготовить');
  if (W.busy) {
    ui.status.className = 'small muted';
    ui.status.textContent = W.busyText;
  } else {
    ui.status.className = `small ${W.message?.kind === 'error' ? 'login-error' : 'muted'}`;
    ui.status.textContent = W.message?.text || '';
  }
  ui.progress.show(W.busy);
  if (W.busy) ui.progress.set(W.progress, W.progress != null ? `${Math.round(W.progress)}%` : '');
  ui.readyBox.hidden = W.step !== 'ready' || W.busy;
}

function dropZone(inp, ui) {
  const multiple = inp.type === 'images';
  const list = h('ul', { class: 'file-list' });
  const fileInput = h('input', {
    type: 'file', accept: inp.type === 'video' ? 'video/*' : 'image/*', multiple, hidden: true,
    onchange: () => { setFiles(fileInput.files); fileInput.value = ''; },
  });
  const what = { video: 'видео', image: 'изображение', images: 'изображения (можно несколько)' }[inp.type] || 'файл';
  const zone = h('div', {
    class: 'drop', tabindex: '0', role: 'button',
    onclick: () => { if (!W.busy) fileInput.click(); },
    onkeydown: (e) => { if ((e.key === 'Enter' || e.key === ' ') && !W.busy) { e.preventDefault(); fileInput.click(); } },
    ondragover: (e) => { e.preventDefault(); zone.classList.add('over'); },
    ondragleave: () => zone.classList.remove('over'),
    ondrop: (e) => { e.preventDefault(); zone.classList.remove('over'); setFiles(e.dataTransfer.files); },
  }, h('div', { class: 'drop-hint' }, `Перетащите ${what} сюда или нажмите, чтобы выбрать`), list);
  ui.zones.push(zone);

  function setFiles(fileList) {
    if (W.busy) return;
    const all = Array.from(fileList || []);
    let files = all.filter((f) => fileMatches(f, inp.type));
    if (files.length < all.length) toast(`Пропущено файлов неподходящего типа: ${all.length - files.length}`, 'error');
    if (!files.length) return;
    if (multiple) files.sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: 'base' }));
    else files = files.slice(0, 1);
    W.files[inp.name] = files;
    invalidatePrep();
    render();
    scheduleAutoPrepare();
  }

  function thumb(src, isVideo) {
    return isVideo
      ? h('video', { src, muted: '', preload: 'metadata', class: 'thumb' })
      : h('img', { src, class: 'thumb', alt: '' });
  }

  function render() {
    const local = W.files[inp.name] || [];
    const remote = W.remote[inp.name] || [];
    list.replaceChildren();
    if (local.length) {
      local.slice(0, 8).forEach((f) => {
        const isVideo = inp.type === 'video' || (f.type || '').startsWith('video/');
        list.append(h('li', { title: f.name }, thumb(URL.createObjectURL(f), isVideo),
          h('span', {}, `${f.name} · ${fmtBytes(f.size)}`)));
      });
      if (local.length > 8) list.append(h('li', { class: 'more' }, `… и ещё ${local.length - 8}`));
      const total = local.reduce((sum, f) => sum + f.size, 0);
      list.append(h('li', { class: 'more' }, `Выбрано: ${local.length} · ${fmtBytes(total)} `,
        h('button', {
          class: 'btn small', type: 'button',
          onclick: (e) => { e.stopPropagation(); if (W.busy) return; delete W.files[inp.name]; invalidatePrep(); render(); },
        }, 'Убрать')));
    } else if (remote.length) {
      remote.slice(0, 8).forEach((rel) => {
        const path = rel.includes('/') ? rel : (inp.type === 'images' ? `inputs/${inp.name}/${rel}` : `inputs/${rel}`);
        const isVideo = inp.type === 'video' || /\.(mp4|mov|webm|mkv|avi)$/i.test(rel);
        list.append(h('li', { title: rel }, thumb(`/files/${enc(W.jobId)}/${path}`, isVideo),
          h('span', {}, rel.split('/').pop())));
      });
      if (remote.length > 8) list.append(h('li', { class: 'more' }, `… и ещё ${remote.length - 8}`));
    }
  }

  render();
  return h('div', { class: 'field' },
    h('span', { class: 'lbl' }, inp.label || inp.name, inp.required ? h('span', { class: 'req' }, ' *') : null),
    zone, fileInput);
}

function optionField(o, ui) {
  const value = W.params[o.name] ?? o.default ?? null;
  const set = (v) => { W.params[o.name] = v; invalidatePrep(); };
  const label = o.label || o.name;
  let control;
  let wide = false;
  if (Array.isArray(o.choices) && o.choices.length) {
    control = h('select', { onchange: () => set(o.choices[control.selectedIndex]) },
      o.choices.map((c) => h('option', {}, String(c))));
    control.selectedIndex = Math.max(0, o.choices.findIndex((c) => String(c) === String(value)));
  } else if (o.type === 'bool') {
    control = h('input', { type: 'checkbox', onchange: () => set(control.checked) });
    control.checked = !!value;
    ui.controls.push(control);
    return h('div', { class: 'field' }, h('label', { class: 'check' }, control, label));
  } else if (o.type === 'int' || o.type === 'float') {
    control = h('input', {
      type: 'number', step: o.type === 'int' ? '1' : 'any', inputmode: o.type === 'int' ? 'numeric' : 'decimal',
      value: value ?? '',
      oninput: () => {
        const n = Number(control.value);
        set(control.value === '' ? null : (Number.isFinite(n) ? n : control.value));
      },
    });
  } else {
    wide = true;
    control = h('textarea', { rows: '2', oninput: () => { set(control.value); autoGrow(control); } });
    control.value = value ?? '';
    requestAnimationFrame(() => autoGrow(control));
  }
  ui.controls.push(control);
  const hint = o.default != null && o.type !== 'text' ? h('div', { class: 'small muted' }, `по умолчанию: ${o.default}`) : null;
  return h('div', { class: `field${wide ? ' wide' : ''}` }, h('label', {}, h('span', { class: 'lbl' }, label), control), hint);
}

function makeBatches(files) {
  const batches = [];
  let cur = [];
  let bytes = 0;
  for (const f of files) {
    if (cur.length && (cur.length >= UPLOAD_BATCH_FILES || bytes + f.size > UPLOAD_BATCH_BYTES)) {
      batches.push(cur);
      cur = [];
      bytes = 0;
    }
    cur.push(f);
    bytes += f.size;
  }
  if (cur.length) batches.push(cur);
  return batches;
}

function showPrepLog(ui) {
  if (!ui || !W.jobId) return;
  ui.logView?.stop();
  ui.logView = new LogView(W.jobId, {
    keepAlive: () => W.prepPending,
    placeholder: 'Ожидание лога подготовки…',
    onLine: (line) => { if (WUI === ui && W.prepPending) ui.progress.fromLine(line); },
  });
  ui.logBox.replaceChildren(h('div', { class: 'small muted', style: 'margin:10px 0 4px' }, 'Лог подготовки'), ui.logView.el);
  ui.logView.start();
}

/** POST /prep waits for the whole prep. If a proxy cuts the request (RunPod: ~100 s), poll the status. */
async function prepRequest(jobId) {
  try {
    return await api('POST', `/api/jobs/${enc(jobId)}/prep`);
  } catch (e) {
    if (e.json || (e.status && e.status < 500)) throw e; // a real answer from the app
    for (;;) {
      await sleep(3000);
      let s;
      try { s = await api('GET', `/api/jobs/${enc(jobId)}/status`); } catch (err) {
        if (err.network) continue;
        throw err;
      }
      if (s.state === 'preparing') continue;
      if (s.state === 'prepped') return { ok: true, picker: s.picker, frame_url: s.frame_url };
      return { ok: false, state: s.state, error: s.error };
    }
  }
}

let autoPrepareTimer = null;
/** After files are picked, upload + prepare automatically once all required inputs exist. */
function scheduleAutoPrepare() {
  clearTimeout(autoPrepareTimer);
  autoPrepareTimer = setTimeout(() => {
    if (W.busy || W.prepPending) return;
    const p = pipelineById(W.pipelineId);
    if (!p) return;
    const ready = p.inputs.every((inp) => !inp.required
      || (W.files[inp.name] || []).length || (W.remote[inp.name] || []).length);
    if (ready) doPrepare();
  }, 600);
}

async function doPrepare() {
  if (W.busy) return;
  const p = pipelineById(W.pipelineId);
  const reuse = !!W.jobId && (W.locked || paramSig() === W.jobSig);
  for (const inp of p.inputs) {
    const local = (W.files[inp.name] || []).length > 0;
    const remote = reuse && (W.remote[inp.name] || []).length > 0;
    if (inp.required && !local && !remote) {
      toast(`Добавьте файл: ${inp.label || inp.name}`, 'error');
      return;
    }
  }
  W.message = null;
  setBusy(true, reuse ? 'Подготовка…' : 'Создаю задание…');
  try {
    if (!reuse) {
      const r = await api('POST', '/api/jobs', { pipeline_id: W.pipelineId, params: W.params });
      Object.assign(W, { jobId: r.id, jobSig: paramSig(), uploadedSig: {}, remote: {}, step: 'form', prep: null });
    }
    const jobId = W.jobId;

    const todo = p.inputs.filter((inp) => (W.files[inp.name] || []).length && fileSig(W.files[inp.name]) !== W.uploadedSig[inp.name]);
    const total = todo.reduce((sum, inp) => sum + W.files[inp.name].reduce((a, f) => a + f.size, 0), 0);
    let sent = 0;
    for (const inp of todo) {
      const files = W.files[inp.name];
      const batches = inp.type === 'images' ? makeBatches(files) : [files.slice(0, 1)];
      for (let i = 0; i < batches.length; i++) {
        const label = inp.label || inp.name;
        await uploadFiles(jobId, inp.name, batches[i], i > 0, (loaded) => {
          const done = sent + loaded;
          setBusy(true, `Загрузка «${label}»: ${fmtBytes(done)} из ${fmtBytes(total)}`, total ? (done / total) * 100 : null);
        });
        sent += batches[i].reduce((a, f) => a + f.size, 0);
      }
      W.uploadedSig[inp.name] = fileSig(files);
      W.remote[inp.name] = files.map((f) => f.name);
    }

    setBusy(true, 'Подготовка… (лог ниже)');
    W.prepPending = true;
    showPrepLog(WUI);
    const res = await prepRequest(jobId);
    W.prepPending = false;
    WUI?.logView?.refresh(); // show the complete prep log even if prep was too fast to follow
    if (res.ok) {
      W.step = 'ready';
      W.prep = { picker: res.picker, frame_url: res.frame_url };
      W.message = { text: 'Подготовка завершена.', kind: 'ok' };
    } else {
      W.step = 'form';
      W.message = res.state === 'canceled'
        ? { text: 'Подготовка отменена.', kind: 'warn' }
        : { text: 'Подготовка завершилась с ошибкой: см. лог.', kind: 'error' };
    }
  } catch (e) {
    W.message = { text: e.message, kind: 'error' };
    toast(e.message, 'error');
  } finally {
    W.prepPending = false;
    setBusy(false);
    if (WUI && W.step === 'ready') renderReady(WUI);
  }
}

function renderReady(ui) {
  if (!ui || WUI !== ui) return;
  const prep = W.prep || {};
  const picker = prep.picker || pipelineById(W.pipelineId)?.picker || 'none';
  const box = ui.readyBox;
  box.replaceChildren(h('h2', {}, '4. Разметка и запуск'));
  ui.tool = null;
  if (picker === 'point' && prep.frame_url) {
    ui.tool = new PointPicker(W.jobId, prep.frame_url, prep.has_points);
    box.append(ui.tool.el);
  } else if (picker === 'mask' && prep.frame_url) {
    ui.tool = new MaskPainter(W.jobId, prep.frame_url, prep.has_mask);
    box.append(ui.tool.el);
  } else if (picker !== 'none') {
    box.append(h('div', { class: 'note warn' }, 'Сценарий не вернул кадр для разметки. Можно запустить без разметки.'));
  } else {
    box.append(h('p', { class: 'muted' }, 'Подготовка завершена, разметка не нужна.'));
  }
  const runBtn = h('button', {
    class: 'btn primary big', type: 'button',
    onclick: async () => {
      runBtn.disabled = true;
      try {
        if (ui.tool) await ui.tool.beforeRun();
        await api('POST', `/api/jobs/${enc(W.jobId)}/run`);
        const id = W.jobId;
        W = newWizard({ pipelineId: W.pipelineId, params: W.locked ? null : W.params });
        toast('Задание запущено', 'ok');
        location.hash = `#/job/${enc(id)}`;
      } catch (e) {
        toast(e.message, 'error');
        runBtn.disabled = false;
      }
    },
  }, '▶ Запустить');
  box.append(h('div', { class: 'row', style: 'margin-top:14px' }, runBtn,
    h('a', { class: 'small', href: `#/job/${enc(W.jobId)}` }, `Задание ${W.jobId}`)));
  ui.sync();
}

// ---------------------------------------------------------------------------
// Point picker: click = positive (green), Shift+click = negative (red); image pixels
// ---------------------------------------------------------------------------

class PointPicker {
  constructor(jobId, frameUrl, loadSaved) {
    this.jobId = jobId;
    this.points = [];
    this.negMode = false;
    this.dirty = true;
    this.img = h('img', { src: withBust(frameUrl), alt: 'Кадр', draggable: 'false' });
    this.layer = h('div', { class: 'pp-layer' });
    this.wrap = h('div', { class: 'stage-wrap pp-wrap', onclick: (e) => this.add(e) }, this.img, this.layer);
    this.count = h('span', { class: 'hint' });
    this.negBtn = h('button', {
      class: 'btn small', type: 'button', title: 'Для телефона: следующие точки будут отрицательными',
      onclick: () => { this.negMode = !this.negMode; this.negBtn.classList.toggle('on', this.negMode); },
    }, 'Отрицательные');
    const err = (e) => toast(e.message, 'error');
    this.el = h('div', {},
      h('p', { class: 'small muted' }, 'Клик: положительная точка (зелёная). Shift+клик: отрицательная (красная). На телефоне включите «Отрицательные».'),
      h('div', { class: 'tool-bar' },
        h('button', { class: 'btn small', type: 'button', onclick: () => this.undo() }, 'Отменить последнюю'),
        h('button', { class: 'btn small', type: 'button', onclick: () => this.clear() }, 'Очистить'),
        this.negBtn,
        h('button', { class: 'btn small primary', type: 'button', onclick: () => this.save(true).catch(err) }, 'Готово'),
        this.count),
      this.wrap);
    this.img.addEventListener('load', () => this.draw());
    this.img.addEventListener('error', () => this.el.prepend(h('div', { class: 'note err' }, 'Не удалось загрузить кадр.')));
    if (loadSaved) this.loadSaved();
    this.draw();
  }

  async loadSaved() {
    try {
      const r = await fetch(`/files/${enc(this.jobId)}/points.json`, { cache: 'no-store' });
      const pts = r.ok ? await r.json() : null;
      if (Array.isArray(pts)) {
        this.points = pts;
        this.dirty = false;
        this.draw();
      }
    } catch { /* no saved points */ }
  }

  add(e) {
    const img = this.img;
    if (!img.naturalWidth || !img.clientWidth) return;
    const rect = img.getBoundingClientRect();
    const sx = img.naturalWidth / img.clientWidth;
    const sy = img.naturalHeight / img.clientHeight;
    const x = Math.min(img.naturalWidth - 1, Math.max(0, Math.round((e.clientX - rect.left) * sx)));
    const y = Math.min(img.naturalHeight - 1, Math.max(0, Math.round((e.clientY - rect.top) * sy)));
    this.points.push({ x, y, neg: e.shiftKey || this.negMode });
    this.dirty = true;
    this.draw();
  }

  draw() {
    const nw = this.img.naturalWidth;
    const nh = this.img.naturalHeight;
    this.layer.replaceChildren(...(nw ? this.points.map((p, i) => h('span', {
      class: `pt ${p.neg ? 'neg' : 'pos'}`,
      style: `left:${(p.x / nw) * 100}%;top:${(p.y / nh) * 100}%`,
      title: `${i + 1}: ${p.x}, ${p.y}`,
    })) : []));
    const pos = this.points.filter((p) => !p.neg).length;
    this.count.textContent = `Точек: ${this.points.length} (+${pos} / −${this.points.length - pos})${this.dirty ? '' : ' · сохранено'}`;
  }

  undo() { this.points.pop(); this.dirty = true; this.draw(); }

  clear() { this.points = []; this.dirty = true; this.draw(); }

  async save(manual) {
    await api('POST', `/api/jobs/${enc(this.jobId)}/points`, { points: this.points });
    this.dirty = false;
    this.draw();
    if (manual) toast(`Точки сохранены: ${this.points.length}`, 'ok');
  }

  async beforeRun() { await this.save(false); }
}

// ---------------------------------------------------------------------------
// Mask painter: brush / eraser; exported PNG = natural size, black bg, white strokes
// ---------------------------------------------------------------------------

class MaskPainter {
  constructor(jobId, frameUrl, loadSaved) {
    this.jobId = jobId;
    this.size = 40;
    this.erase = false;
    this.dirty = false;
    this.saved = false;
    this.drawing = false;
    this.last = null;
    this.img = h('img', { src: withBust(frameUrl), alt: 'Изображение', draggable: 'false' });
    this.canvas = h('canvas', { class: 'mp-canvas', width: '1', height: '1' });
    this.cursor = h('div', { class: 'mp-cursor', hidden: true });
    this.wrap = h('div', { class: 'stage-wrap' }, this.img, this.canvas, this.cursor);
    this.ctx = this.canvas.getContext('2d');
    this.state = h('span', { class: 'hint' });
    const sizeLabel = h('span', { class: 'hint' }, `${this.size}px`);
    const slider = h('input', {
      type: 'range', min: '2', max: '300', value: String(this.size),
      oninput: () => { this.size = Number(slider.value); sizeLabel.textContent = `${this.size}px`; },
    });
    this.eraseBtn = h('button', {
      class: 'btn small', type: 'button',
      onclick: () => { this.erase = !this.erase; this.eraseBtn.classList.toggle('on', this.erase); },
    }, 'Ластик');
    const err = (e) => toast(e.message, 'error');
    this.el = h('div', {},
      h('p', { class: 'small muted' }, 'Закрасьте нужную область. В маске она будет белой на чёрном фоне, в исходном разрешении изображения.'),
      h('div', { class: 'tool-bar' },
        h('label', { class: 'row' }, h('span', { class: 'hint' }, 'Кисть'), slider, sizeLabel),
        this.eraseBtn,
        h('button', { class: 'btn small', type: 'button', onclick: () => this.clear() }, 'Очистить'),
        h('button', { class: 'btn small primary', type: 'button', onclick: () => this.save(true).catch(err) }, 'Сохранить маску'),
        this.state),
      this.wrap);

    this.img.addEventListener('load', () => {
      this.canvas.width = this.img.naturalWidth;
      this.canvas.height = this.img.naturalHeight;
      if (loadSaved) this.loadSaved();
    });
    this.img.addEventListener('error', () => this.el.prepend(h('div', { class: 'note err' }, 'Не удалось загрузить изображение.')));
    const c = this.canvas;
    c.addEventListener('pointerdown', (e) => {
      if (e.pointerType === 'mouse' && e.button !== 0) return;
      e.preventDefault();
      c.setPointerCapture(e.pointerId);
      this.drawing = true;
      this.last = this.pos(e);
      this.stroke(this.last, this.last);
    });
    c.addEventListener('pointermove', (e) => {
      this.moveCursor(e);
      if (!this.drawing) return;
      const p = this.pos(e);
      this.stroke(this.last, p);
      this.last = p;
    });
    const end = () => { this.drawing = false; this.last = null; };
    c.addEventListener('pointerup', end);
    c.addEventListener('pointercancel', end);
    c.addEventListener('pointerleave', () => { this.cursor.hidden = true; });
    this.updateState();
  }

  pos(e) {
    const r = this.canvas.getBoundingClientRect();
    return {
      x: (e.clientX - r.left) * (this.canvas.width / r.width),
      y: (e.clientY - r.top) * (this.canvas.height / r.height),
      scale: this.canvas.width / r.width,
    };
  }

  moveCursor(e) {
    if (e.pointerType !== 'mouse') { this.cursor.hidden = true; return; }
    const r = this.wrap.getBoundingClientRect();
    Object.assign(this.cursor.style, {
      left: `${e.clientX - r.left}px`, top: `${e.clientY - r.top}px`, width: `${this.size}px`, height: `${this.size}px`,
    });
    this.cursor.hidden = false;
  }

  stroke(a, b) {
    const ctx = this.ctx;
    ctx.globalCompositeOperation = this.erase ? 'destination-out' : 'source-over';
    ctx.strokeStyle = '#ff2d55';
    ctx.lineWidth = this.size * a.scale; // slider is in screen pixels
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    ctx.beginPath();
    ctx.moveTo(a.x, a.y);
    ctx.lineTo(b.x + 0.01, b.y); // a zero-length segment would draw nothing
    ctx.stroke();
    if (!this.dirty) { this.dirty = true; this.updateState(); }
  }

  clear() {
    this.ctx.clearRect(0, 0, this.canvas.width, this.canvas.height);
    this.dirty = true;
    this.updateState();
  }

  updateState() {
    this.state.textContent = this.dirty ? 'не сохранено' : (this.saved ? 'сохранено' : '');
  }

  async loadSaved() {
    const img = new Image();
    img.src = `/files/${enc(this.jobId)}/mask.png?t=${Date.now()}`;
    try { await img.decode(); } catch { return; }
    const w = this.canvas.width;
    const ht = this.canvas.height;
    const tmp = document.createElement('canvas');
    tmp.width = w;
    tmp.height = ht;
    const t = tmp.getContext('2d');
    t.drawImage(img, 0, 0, w, ht);
    const data = t.getImageData(0, 0, w, ht);
    const d = data.data;
    for (let i = 0; i < d.length; i += 4) {
      const on = d[i] > 127;
      d[i] = 255; d[i + 1] = 45; d[i + 2] = 85; d[i + 3] = on ? 255 : 0;
    }
    this.ctx.putImageData(data, 0, 0);
    this.saved = true;
    this.dirty = false;
    this.updateState();
  }

  toBlob() {
    const w = this.canvas.width;
    const ht = this.canvas.height;
    const src = this.ctx.getImageData(0, 0, w, ht).data;
    const out = document.createElement('canvas');
    out.width = w;
    out.height = ht;
    const o = out.getContext('2d');
    const img = o.createImageData(w, ht);
    const d = img.data;
    for (let i = 0; i < d.length; i += 4) {
      const v = src[i + 3] >= 128 ? 255 : 0; // binary mask: painted -> white
      d[i] = v; d[i + 1] = v; d[i + 2] = v; d[i + 3] = 255;
    }
    o.putImageData(img, 0, 0);
    return new Promise((resolve, reject) => out.toBlob((b) => (b ? resolve(b) : reject(new Error('Не удалось создать PNG'))), 'image/png'));
  }

  async save(manual) {
    if (this.canvas.width <= 1) throw new Error('Изображение ещё не загрузилось');
    const fd = new FormData();
    fd.append('file', await this.toBlob(), 'mask.png');
    await api('POST', `/api/jobs/${enc(this.jobId)}/mask`, fd);
    this.dirty = false;
    this.saved = true;
    this.updateState();
    if (manual) toast('Маска сохранена', 'ok');
  }

  async beforeRun() {
    if (this.dirty) await this.save(false);
  }
}

// ---------------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------------

window.addEventListener('hashchange', route);
$('#btn-terminate').addEventListener('click', terminatePod);
every(10000, refreshSystem);
route();
