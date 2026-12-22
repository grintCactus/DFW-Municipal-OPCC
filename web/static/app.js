// An OPCC usually carries a contingency; 10% is the common default (user,
// 2026-11-21). Applied to the worksheet subtotal.
const DEFAULT_CONTINGENCY = 10;
// Contingency percentages are picked from a list, not typed (user,
// 2026-11-21) for a contingency line's share of the other lines.
const LINE_CONTINGENCY_PCTS = [5, 10, 15, 20, 25];
const MOBILIZATION_PCTS = [4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15];
/* DFW Municipal OPCC front end.
 *
 * Plain DOM, no framework and no build step: a local tool started with
 * `.venv/bin/python web/run.py`, offline, no CDN.
 *
 * One page, top to bottom: status bar, takeoff + confirmation grid, project
 * details, results, export. State lives in `S`; the confirmation grid is the
 * single source of truth for what gets priced, and the server re-classifies
 * every line from its raw text on every request.
 */
'use strict';

const S = {
  lines: [],          // {row_id, item_no, description, unit, quantity, include,
                      //  amount, cls, issues, confidence}
  parse: null,
  options: null,
  status: null,
  build: null,        // the server's build stamp when this page loaded
  buildStale: false,  // the server was updated since (the reload notice)
  result: null,       // last /api/estimate response
  resultReq: null,    // the request that produced it
  bidders: { mode: 'auto', suggestion: null },
  match: null,        // where the matching with earlier bids stands (matchTakeoff)
  seq: 0,
  stale: false,
  // the OPCC worksheet: the estimator's own prices -- OUTPUT ONLY, never part
  // of an estimate request
  ws: { lines: {}, contingency: DEFAULT_CONTINGENCY, contTouched: false, refs: null, similar: null, refsReq: null, filter: false,
        open: {}, name: '', round: 'tenth', prepared_by: '', project_no: '', basis: 'p70',
        refsLoading: false, refsError: '', refsPromise: null, refsPendingReq: null },
};

const $ = (s, r) => (r || document).querySelector(s);
const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));

/* --------------------------------------------------------- online version */

// The online version: the server marks the page <html data-public="1">
// (web/public_mode.py). Nothing is kept on the server there.
const PUBLIC = document.documentElement.getAttribute('data-public') === '1';

function el(tag, attrs, children) {
  const n = document.createElement(tag);
  if (attrs) for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'class') n.className = v;
    else if (k === 'text') n.textContent = v;
    else if (k === 'html') n.innerHTML = v;
    else if (k.startsWith('on')) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? '' : v);
  }
  for (const c of [].concat(children || [])) {
    if (c === null || c === undefined || c === false) continue;
    n.appendChild(typeof c === 'object' ? c : document.createTextNode(String(c)));
  }
  return n;
}

// a wrapping text box as tall as its text
function growDesc(t) {
  if (!t) return;
  t.style.height = 'auto';
  t.style.height = (t.scrollHeight + 2) + 'px';
}
let growTimer = null;
window.addEventListener('resize', () => {
  clearTimeout(growTimer);
  growTimer = setTimeout(() => document.querySelectorAll('#review-body textarea.desc').forEach(growDesc), 120);
});

/* ------------------------------------------------------------- formatting */

const isNum = v => v !== null && v !== undefined && v !== '' && !isNaN(v);
const money = (v, nd) => !isNum(v) ? '—'
  : '$' + Number(v).toLocaleString('en-US',
      { minimumFractionDigits: nd || 0, maximumFractionDigits: nd || 0 });

function rate(v) {
  if (!isNum(v)) return '—';
  const a = Math.abs(v);
  const nd = a < 1000 ? 2 : 0;
  return '$' + Number(v).toLocaleString('en-US',
    { minimumFractionDigits: nd, maximumFractionDigits: nd });
}

function short$(v) {
  if (!isNum(v)) return '—';
  const a = Math.abs(v);
  if (a >= 1e6) return '$' + (v / 1e6).toFixed(a >= 1e7 ? 1 : 2) + 'M';
  if (a >= 1e3) return '$' + Math.round(v / 1e3).toLocaleString('en-US') + 'k';
  return money(v);
}

const qtyFmt = v => !isNum(v) ? '' :
  Number(v).toLocaleString('en-US', { maximumFractionDigits: 2 });
const pct = (v, nd) => !isNum(v) ? '—'
  : (100 * v).toFixed(nd === undefined ? 0 : nd) + '%';

function parseNum(s) {
  if (s === null || s === undefined) return null;
  const t = String(s).replace(/[$,\s]/g, '');
  if (!t || !/^-?\d*\.?\d+$/.test(t)) return null;
  const f = parseFloat(t);
  // Match the server's generous arithmetic limit, including worksheet prices.
  return isFinite(f) && Math.abs(f) <= 1e100 ? f : null;
}

/* ------------------------------------------------------------------- http */

// This opening of the page: a random number, in this page's memory only, sent
// with every request. The server keeps what DeepSeek answers for it and for
// nothing else, so a line is not asked twice while the page stays open, and a
// page opened again, in another tab or on another computer starts anew (the
// owner, 2026-12-17).
const OPENING = window.crypto.randomUUID ? window.crypto.randomUUID()
  : Array.from(window.crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, '0')).join('');

async function api(path, opts) {
  opts = Object.assign({}, opts);
  opts.headers = Object.assign({ 'X-Opening': OPENING }, opts.headers);
  const r = await fetch(path, opts);
  noteBuild(r.headers.get('X-App-Build'));
  const ct = r.headers.get('content-type') || '';
  if (!r.ok) {
    let msg = r.status + ' ' + r.statusText;
    let body = null;
    if (ct.includes('json')) {
      try { body = await r.json(); msg = body.detail || body.error || msg; } catch (e) { /* keep */ }
    }
    if (r.status >= 500 && r.status !== 503) {
      // the details stay out of the page (About this tool / the server log)
      msg = 'Something went wrong on the server (error ' + r.status + '). Try again; '
        + 'if it keeps happening, reload the page.';
    }
    if (r.status === 401 && body && body.login) {
      window.location.href = body.login + '?next=' + encodeURIComponent(window.location.pathname);
    }
    const err = new Error(msg);
    err.status = r.status;
    err.body = body;
    throw err;
  }
  return ct.includes('json') ? r.json() : r.text();
}

// The reload notice (the owner, 2026-11-29: a tab left open across an update
// kept the old page, which asked for fewer of "your prices" than the new one).
// Every server reply carries the server's build stamp (X-App-Build); the
// first one this page sees is its own. When a later reply carries another,
// the page and the server no longer match: say so, once, with a reload button.
function noteBuild(b) {
  if (!b) return;
  if (!S.build) { S.build = b; return; }
  if (b !== S.build && !S.buildStale) {
    S.buildStale = true;
    showReloadBar();
  }
}

function showReloadBar() {
  if ($('#reload-bar')) return;
  const bar = el('div', { id: 'reload-bar', class: 'reload-bar', role: 'alert' }, [
    el('span', { text: 'This page is out of date: the estimator was updated after you opened it. '
      + 'Reload the page, then read your takeoff again (nothing entered on this page is kept).' }),
    el('button', { type: 'button', class: 'btn primary sm', text: 'Reload now',
      onclick: () => window.location.reload() }),
  ]);
  document.body.insertBefore(bar, document.body.firstChild);
}

// A tab coming back into view checks the server once (at most once a minute),
// so the notice is up before the next takeoff is read.
let lastBuildCheck = 0;
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState !== 'visible' || S.buildStale) return;
  if (Date.now() - lastBuildCheck < 60000) return;
  lastBuildCheck = Date.now();
  api('/api/status').catch(() => {});
});

const postJSON = (path, body) => api(path, {
  method: 'POST', headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body),
});

function toast(msg, kind, ms) {
  const t = el('div', { class: 'toast ' + (kind || 'info'), text: msg });
  $('#toasts').appendChild(t);
  setTimeout(() => t.remove(), ms || (kind === 'err' ? 9000 : 4200));
}

function notice(kind, title, body) {
  return el('div', { class: 'notice ' + kind }, [
    el('span', { class: 'ic', text: kind === 'severe' ? '✕'
      : kind === 'caution' ? '!' : kind === 'ok' ? '✓' : 'i' }),
    el('div', { class: 'body-txt' }, [
      title ? el('h4', { text: title }) : null,
      body ? (typeof body === 'object' ? body : el('div', { text: body })) : null,
    ]),
  ]);
}

// A warning you tick once read (user, 2026-11-21): a short title, what to
// do, and the lines it is about. Ticked, it turns gray and steps back;
// nothing is blocked either way. The tick holds while the warning says the
// same thing (S.acks, keyed on its code and title).
function ackKey(a) { return (a.code || '') + '|' + (a.title || a.text || ''); }

function ackNotice(a) {
  const key = ackKey(a);
  const done = !!(S.acks && S.acks[key]);
  const items = (a.items || []).map(t => el('li', { text: t }));
  if (a.more) items.push(el('li', { class: 'dim', text: 'And ' + a.more + ' more' }));
  const box = el('div', { class: 'notice ack ' + (done ? 'acked' : a.level), 'data-ack': a.code || '' }, [
    el('label', { class: 'ackchk', title: 'Tick once you have read and checked this' },
      el('input', { type: 'checkbox', checked: done, 'aria-label': 'Checked: ' + (a.title || a.text || ''),
        onchange: e => { S.acks = S.acks || {}; S.acks[key] = e.target.checked;
          box.className = 'notice ack ' + (e.target.checked ? 'acked' : a.level); } })),
    el('span', { class: 'ic', text: a.level === 'severe' ? '\u2715' : '!' }),
    el('div', { class: 'body-txt' }, [
      el('div', {}, [el('b', { text: a.title || a.text || '' }),
        a.action ? document.createTextNode(' ' + a.action) : null]),
      items.length ? el('ul', { class: 'ackitems' }, items) : null,
    ]),
  ]);
  return box;
}

async function withBusy(btn, fn) {
  const old = btn.innerHTML;
  btn.disabled = true;
  btn.innerHTML = '<span class="spinner"></span> working…';
  try { await fn(); }
  catch (e) { toast(String(e.message || e), 'err'); }
  finally { btn.disabled = false; btn.innerHTML = old; refreshEstimateButton(); }
}

function debounce(fn, ms) {
  let t = null;
  return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}

/* ------------------------------------------- rebuild a block, keep focus */

// The grid, the owner-set box and the worksheet are rebuilt wholesale on a
// change. A text field's change event fires when the estimator leaves it --
// usually by clicking or tabbing straight into the next field -- so a rebuild
// run inside that event replaced the field being clicked and swallowed the
// click (QA 2026-11-20). Rebuilds triggered by a change therefore wait until
// the click is over (pointer up) and the next turn of the event loop; every
// field that a rebuild replaces carries data-fk, and the focused one is found
// again in the new block with its text and caret.
const focusKey = (...p) => p.join(':');

function focusState() {
  const a = document.activeElement;
  if (!a || !a.dataset || !a.dataset.fk) return null;
  let sel = null;
  try { sel = [a.selectionStart, a.selectionEnd]; } catch (e) { /* not text */ }
  return { fk: a.dataset.fk, value: a.value, sel, el: a };
}

function restoreFocus(st) {
  if (!st || (st.el && st.el.isConnected && document.activeElement === st.el)) return;
  const cell = document.querySelector('[data-fk="' + CSS.escape(st.fk) + '"]');
  if (!cell) return;
  if ((cell.tagName === 'INPUT' || cell.tagName === 'TEXTAREA') && cell.value !== st.value) {
    cell.value = st.value;
    if (cell.tagName === 'TEXTAREA') growDesc(cell);
  }
  cell.focus({ preventScroll: true });
  if (st.sel && st.sel[0] !== null) {
    try { cell.setSelectionRange(st.sel[0], st.sel[1]); } catch (e) { /* ok */ }
  }
}

let pointerIsDown = false;
const afterQueue = [];
function flushAfter() {
  setTimeout(() => {
    const fns = afterQueue.splice(0);
    if (!fns.length) return;
    const st = focusState();
    fns.forEach(fn => fn());
    restoreFocus(st);
  }, 0);
}
function afterInput(fn) {
  if (!afterQueue.includes(fn)) afterQueue.push(fn);
  if (!pointerIsDown) flushAfter();
  else setTimeout(() => { if (afterQueue.length) { pointerIsDown = false; flushAfter(); } }, 1500);
}
document.addEventListener('pointerdown', () => { pointerIsDown = true; }, true);
['pointerup', 'pointercancel'].forEach(t => document.addEventListener(t, () => {
  pointerIsDown = false;
  if (afterQueue.length) flushAfter();
}, true));

/* ============================================================ STATUS BAR */

/* ================================================================= THEME */

// System (the default) follows the OS live; Light / Dark are stored once the
// user picks one. Every storage access is guarded: blocked storage only
// means the choice is not remembered.
const THEME_KEY = 'bid-estimator-theme';
const darkQuery = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
let themeMemo = null;    // the choice when storage is blocked

function themeMode() {
  try {
    const m = window.localStorage.getItem(THEME_KEY);
    if (m === 'light' || m === 'dark') return m;
    return themeMemo || 'system';
  } catch (e) { return themeMemo || 'system'; }
}

function applyTheme(mode) {
  const dark = mode === 'dark' || (mode === 'system' && !!(darkQuery && darkQuery.matches));
  document.documentElement.setAttribute('data-theme', dark ? 'dark' : 'light');
  document.documentElement.setAttribute('data-theme-mode', mode);
  $$('#theme-toggle button').forEach(b => {
    b.setAttribute('aria-pressed', String(b.dataset.mode === mode));
    if (b.dataset.mode === 'system') {
      b.textContent = 'System (' + (darkQuery && darkQuery.matches ? 'dark' : 'light') + ')';
    }
  });
}

function setTheme(mode) {
  themeMemo = mode;
  try {
    if (mode === 'system') window.localStorage.removeItem(THEME_KEY);
    else window.localStorage.setItem(THEME_KEY, mode);
  } catch (e) { /* not remembered; still applied */ }
  applyTheme(mode);
}

function initTheme() {
  $$('#theme-toggle button').forEach(b => b.addEventListener('click', () => setTheme(b.dataset.mode)));
  if (darkQuery) {
    const follow = () => { if (themeMode() === 'system') applyTheme('system'); };
    if (darkQuery.addEventListener) darkQuery.addEventListener('change', follow);
    else if (darkQuery.addListener) darkQuery.addListener(follow);
  }
  applyTheme(themeMode());
}

// The status bar says one plain thing (how recent the prices are, or that
// the page is still loading); the technical details -- data build, estimator
// version and rule, load time, parser, OCR, the Claude reader -- are under
// "About this tool" at the foot of the page (user, 2026-11-20: "no one needs
// to see that").
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

function monthYear(iso) {
  const m = /^(\d{4})-(\d{2})/.exec(String(iso || ''));
  return m ? MONTHS[parseInt(m[2], 10) - 1] + ' ' + m[1] : '';
}

function renderStatusBar() {
  const st = S.status;
  const bar = $('#status-items');
  bar.innerHTML = '';
  if (!st) {
    bar.appendChild(el('span', { class: 'sitem', html: '<span class="spinner"></span> Connecting…' }));
    return;
  }
  const eng = st.engine || {};
  const data = st.data || {};
  if (!st.ready) {
    bar.appendChild(el('span', { class: 'sitem' }, [
      el('span', { class: eng.error ? 'dot bad' : 'spinner' }),
      document.createTextNode(eng.error
        ? ' The price history could not be loaded — see “About this tool” at the foot of the page.'
        : ' Loading the price history — a few seconds…'),
    ]));
  } else {
    const thru = monthYear(data.latest_letting);
    bar.appendChild(el('span', { class: 'sitem', text: thru
      ? 'Prices from public bids through ' + thru : 'Prices from public bids' }));
  }
  if (st.upstream && st.upstream.parser_available === false) {
    bar.appendChild(el('span', { class: 'sitem warnnote',
      text: 'Reading takeoffs works in a reduced mode — see “About this tool”.' }));
  }
  renderClaudeButton();
}

// "About this tool": what the status bar used to show, for debugging.
function aboutRows() {
  const st = S.status || {};
  const eng = st.engine || {};
  const est = st.estimator || {};
  const data = st.data || {};
  const up = st.upstream || {};
  const ocr = st.ocr || {};
  const pdfOcr = up.pdf_ocr_engines || [];
  return [
    ['Data', st.ready ? 'built ' + (data.master_panel_mtime || '?') + '; ' + (data.lettings || '?')
      + ' city lettings, the latest of ' + (data.latest_letting || '?')
      : (eng.error ? 'failed to load: ' + eng.error : 'loading (' + (eng.step || 'starting') + ')')],
    ['Estimator', 'web/estimate_low_bid.py md5 ' + (est.md5 || '?') + (est.rule ? ' · ' + est.rule : '')],
    ['Source files', Object.entries(est.md5_all || {}).map(([k, v]) => k + ' ' + v).join('; ') || '—'],
    st.city ? ['Matching', !st.city.matching ? 'lines cannot be matched with earlier bids: ' + (st.city.missing || 'loading')
      : st.city.can_read ? 'DeepSeek compares the lines with earlier bids'
        : 'no DeepSeek key here: only a line that a city has bid before in the same words gets a price'] : null,
    ['Loaded', isNum(eng.load_s) ? Number(eng.load_s).toFixed(1) + ' s; memory '
      + (eng.rss_mb || '?') + ' MB, peak ' + (eng.peak_rss_mb || '?') + ' MB' : '—'],
    ['Parser', up.parser_available ? 'shared/parse_bidtabs.py ' + (up.parser_version || '')
      : 'UNAVAILABLE: ' + (up.parser_error || '?')],
    ['OCR', pdfOcr.length ? 'scanned PDFs read offline (' + pdfOcr.join(', ') + ')'
      + (ocr.real ? '; images too' : '') : (up.pdf_ocr_error || ocr.error || 'not installed')],
    ['Mode', PUBLIC ? 'online: uploads are processed in memory and not stored; the description and unit of each line go to DeepSeek'
      : 'local: the description and unit of each line go to DeepSeek; nothing else leaves this machine'],
    ['Version', 'page ' + (st.version || '?')],
  ].filter(Boolean);
}

function openAbout() {
  const host = $('#modal-host');
  function close() { host.innerHTML = ''; document.removeEventListener('keydown', onKey); }
  function onKey(e) { if (e.key === 'Escape') close(); }
  document.addEventListener('keydown', onKey);
  const back = el('div', { class: 'modal-back', onclick: e => { if (e.target === back) close(); } },
    el('div', { class: 'modal', role: 'dialog', 'aria-label': 'About this tool' }, [
      el('header', {}, [el('h3', { text: 'About this tool' }),
        el('button', { class: 'btn sm close', text: 'Close', onclick: close })]),
      el('div', { class: 'mbody' }, [
        el('p', { class: 'muted-note', text: 'The expected low bid and the recommended OPCC come from '
          + 'public bid tabulations only. These are the technical details behind the page, for '
          + 'checking and debugging.' }),
        el('dl', { class: 'kv about' }, aboutRows().flatMap(([k, v]) =>
          [el('dt', { text: k }), el('dd', { text: v })])),
      ]),
    ]));
  host.innerHTML = '';
  host.appendChild(back);
}

async function pollStatus() {
  try {
    S.status = await api('/api/status');
  } catch (e) {
    S.status = null;
  }
  renderStatusBar();
  if (S.status && S.status.ready) {
    if (!S.options) await loadOptions();
    return;
  }
  setTimeout(pollStatus, S.status && S.status.engine && S.status.engine.error ? 15000 : 800);
}

async function loadOptions() {
  try {
    S.options = await api('/api/options');
  } catch (e) {
    toast('Could not load options: ' + e.message, 'err');
    return;
  }
  const bd = $('#in-biddate');
  if (!bd.value) bd.value = S.options.today;
  fillLists();
  renderDiscountPreview();
  if (!S.status.upstream.parser_available) {
    toast('shared/parse_bidtabs.py did not import; units and wordings are read by a '
      + 'simple fallback.', 'err', 14000);
  }
  if (S.lines.length) { await classifyAll(); }
  refreshEstimateButton();
}

/* ================================================================ INPUT */

const SAMPLE = [
  '101\tMobilization\tLS\t1',
  '102\tTemporary Erosion Control\tLS\t1',
  '103\tUnclassified Channel Excavation\tCY\t4,200',
  '104\tGrouted Rock Riprap, 18 inch\tSY\t2,600',
  '105\tGabion Mattress, 12 inch\tSY\t880',
  '106\t8 inch PVC SDR-26 Sanitary Sewer Pipe\tLF\t1,450',
  '107\tBlock Sod, Bermuda\tSY\t9,500',
  '108\tTrench Safety System\tLF\t1,450',
  '109\tSubmersible Pump, 15 HP\tEA\t2',
].join('\n');   // no contingency line: the worksheet adds yours (user, 2026-11-21: it would count twice)

function initInput() {
  $$('#input-tabs button').forEach(b => b.addEventListener('click', () => {
    $$('#input-tabs button').forEach(x => x.setAttribute('aria-selected', String(x === b)));
    $$('#sec-input .tabpane').forEach(p =>
      p.classList.toggle('active', p.id === 'pane-' + b.dataset.pane));
  }));
  $('#btn-sample').addEventListener('click', () => { $('#paste-text').value = SAMPLE; });
  $('#btn-parse-text').addEventListener('click', async () => {
    const text = $('#paste-text').value;
    // even an empty paste gets the server's plain "Couldn't read this"
    await withBusy($('#btn-parse-text'), async () => {
      const p = await postJSON('/api/takeoff/text', { text });
      await acceptParse(p);
    });
  });
  const dz = $('#dropzone'), fi = $('#file-input');
  dz.addEventListener('click', () => fi.click());
  dz.addEventListener('dragover', e => { e.preventDefault(); dz.classList.add('over'); });
  dz.addEventListener('dragleave', () => dz.classList.remove('over'));
  dz.addEventListener('drop', e => {
    e.preventDefault(); dz.classList.remove('over');
    if (e.dataTransfer.files[0]) uploadTakeoff(e.dataTransfer.files[0]);
  });
  fi.addEventListener('change', () => { if (fi.files[0]) uploadTakeoff(fi.files[0]); fi.value = ''; });

  $('#btn-add-row').addEventListener('click', () => addRow());

  // Enter / arrows move down the same column, like a spreadsheet; Enter on
  // the last row adds one; Alt+Up / Alt+Down move the line itself.
  $('#review-table').addEventListener('keydown', e => {
    const t = e.target;
    if (!t.classList || !t.classList.contains('cellinput')) return;
    if (e.key !== 'Enter' && e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
    if (t.tagName === 'TEXTAREA' && !e.altKey && e.key !== 'Enter') {
      const atStart = t.selectionStart === 0 && t.selectionEnd === 0;
      const atEnd = t.selectionStart === t.value.length && t.selectionEnd === t.value.length;
      if ((e.key === 'ArrowUp' && !atStart) || (e.key === 'ArrowDown' && !atEnd)) return;
    }
    e.preventDefault();
    const i = parseInt(t.dataset.i, 10);
    if (e.altKey && e.key !== 'Enter') {
      const l = S.lines[i];
      t.blur();
      if (l) moveLineBy(l, e.key === 'ArrowUp' ? -1 : 1);
      const back = l && $('#review-body tr[data-row="' + CSS.escape(l.row_id) + '"] [data-col="'
        + t.dataset.col + '"]');
      if (back) back.focus();
      return;
    }
    const col = t.dataset.col;
    const next = i + (e.key === 'ArrowUp' ? -1 : 1);
    t.blur();
    const target = $('#review-body [data-col="' + col + '"][data-i="' + next + '"]');
    if (target) { target.focus(); if (target.select) target.select(); }
    else if (e.key === 'Enter' && next === S.lines.length) addRow();
  });

  // bid tabulation (staging only)
  const bz = $('#bidtab-drop'), bi = $('#bidtab-input');
  bz.addEventListener('click', () => bi.click());
  bz.addEventListener('dragover', e => { e.preventDefault(); bz.classList.add('over'); });
  bz.addEventListener('dragleave', () => bz.classList.remove('over'));
  bz.addEventListener('drop', e => {
    e.preventDefault(); bz.classList.remove('over');
    if (e.dataTransfer.files[0]) uploadBidtab(e.dataTransfer.files[0]);
  });
  bi.addEventListener('change', () => { if (bi.files[0]) uploadBidtab(bi.files[0]); bi.value = ''; });
}

/* ----------------------------------------- optional: read a PDF with Claude */

// Opt-in, per document: nothing is sent until the user presses a button in
// the dialog for that file, and the server refuses without ?consent=yes.
function claudeStatus() { return (S.status && S.status.claude_reader) || {}; }
const CLAUDE_DEMO_OFF = 'Not available in this online demo. On your own computer it can read '
  + 'difficult PDFs with Claude (see the README).';

function renderClaudeButton() {
  const cr = claudeStatus();
  const btn = $('#btn-claude'), note = $('#claude-note');
  if (!btn) return;
  btn.classList.toggle('off', !cr.available);
  note.textContent = cr.available
    ? 'Optional, for scans and messy PDFs: ' + cr.label + '. Asks first; sends only that PDF.'
    : PUBLIC ? CLAUDE_DEMO_OFF
    : 'Off \u2014 to turn it on see web/README.md, \u201cSetting up Claude reading\u201d '
      + '(brew install anthropics/tap/ant, then ant auth login; or ANTHROPIC_API_KEY from the '
      + 'Console; or sign in to the claude CLI).';
}

/* AI mode: the one place for reading with AI (user, 2026-11-21: "leave a
   window here"; it replaces "Read a PDF with Claude", and files still go in
   through the one drop area). Not built yet: the button opens the panel
   that says what it will do; nothing is read or sent. The Claude PDF reader
   behind the old button stays in the code for when this is built. */
function initAiMode() {
  const btn = $('#btn-ai-mode'), panel = $('#ai-mode-panel');
  if (!btn || !panel) return;
  btn.addEventListener('click', () => {
    const open = panel.hidden;
    panel.hidden = !open;
    btn.setAttribute('aria-expanded', String(open));
  });
}

function initClaude() {
  const btn = $('#btn-claude'), fi = $('#claude-input');
  if (!btn) return;
  btn.addEventListener('click', () => {
    const cr = claudeStatus();
    if (!cr.available) {
      const st = $('#file-status');
      st.innerHTML = '';
      if (PUBLIC) {
        st.appendChild(notice('info', 'Reading with Claude', CLAUDE_DEMO_OFF));
        return;
      }
      st.appendChild(notice('info', 'Reading with Claude is not set up', (cr.reason || '')
        + ' Two ways: an Anthropic API credential (brew install anthropics/tap/ant, then '
        + 'ant auth login; or set ANTHROPIC_API_KEY from the Console), or the claude CLI signed '
        + 'in with your Claude plan. Details: web/README.md, \u201cSetting up Claude reading\u201d.'));
      return;
    }
    fi.click();
  });
  fi.addEventListener('change', () => { if (fi.files[0]) claudePreview(fi.files[0]); fi.value = ''; });
}

async function claudeCall(path, file, consent) {
  const fd = new FormData();
  fd.append('file', file);
  return api(path + (consent ? '?consent=yes' : ''), { method: 'POST', body: fd });
}

async function claudePreview(file) {
  if (!/\.pdf$/i.test(file.name)) { toast('Only PDF files can be read with Claude.', 'err'); return; }
  let pv;
  try { pv = await claudeCall('/api/claude/preview', file, false); }
  catch (e) { toast('Could not open ' + file.name + ': ' + e.message, 'err'); return; }
  openClaudeDialog(file, pv);
}

function claudeEstimateText(pv, counted) {
  const e = pv.estimate || {};
  const k = v => (v < 10000 ? (v / 1000).toFixed(1) : Math.round(v / 1000)) + 'k';
  const tok = r => k(r[0]) + '\u2013' + k(r[1]);
  if (pv.backend === 'cli') {
    return 'About ' + tok(e.input_tokens) + ' input and ' + tok(e.output_tokens)
      + ' output tokens from the page count, counted against your Claude plan\u2019s usage limits '
      + '(no per-token bill).';
  }
  if (counted) {
    return counted.input_tokens.toLocaleString() + ' input tokens (counted by the API) + about '
      + tok(counted.output_tokens) + ' output tokens \u2248 ' + money(counted.usd[0], 2) + '\u2013'
      + money(counted.usd[1], 2) + ' at ' + pv.model + ' list prices (' + counted.price_date + ').';
  }
  return 'About ' + money(e.usd[0], 2) + '\u2013' + money(e.usd[1], 2) + ' (' + tok(e.input_tokens)
    + ' input, ' + tok(e.output_tokens) + ' output tokens, from the page count; '
    + 'press \u201cCount tokens\u201d for the exact input).';
}

function openClaudeDialog(file, pv) {
  const host = $('#modal-host');
  const est = el('dd', { text: claudeEstimateText(pv, null) });
  const msg = el('div', {});
  const readBtn = el('button', { class: 'btn primary', text: 'Read with Claude' });
  const countBtn = pv.can_count ? el('button', { class: 'btn', text: 'Count tokens (sends the PDF; free)' }) : null;
  const cancel = el('button', { class: 'btn ghost', text: 'Cancel' });
  function close() { host.innerHTML = ''; document.removeEventListener('keydown', onKey); }
  function onKey(e) { if (e.key === 'Escape') close(); }
  document.addEventListener('keydown', onKey);
  cancel.addEventListener('click', close);
  if (countBtn) countBtn.addEventListener('click', () => withBusy(countBtn, async () => {
    msg.innerHTML = '';
    try {
      const c = await claudeCall('/api/claude/count', file, true);
      est.textContent = claudeEstimateText(pv, c);
    } catch (e) { msg.appendChild(notice('caution', 'Token count failed', claudeErr(e))); }
  }));
  readBtn.addEventListener('click', () => withBusy(readBtn, async () => {
    msg.innerHTML = '';
    msg.appendChild(el('div', { class: 'dim' }, [el('span', { class: 'spinner' }),
      document.createTextNode(' Claude is reading ' + Number(pv.pages) + ' page(s)'
        + (pv.requests > 1 ? ' in ' + Number(pv.requests) + ' parts' : '')
        + '\u2026 this takes a minute or two.')]));
    try {
      const r = await claudeCall('/api/claude/read', file, true);
      close();
      $('#file-status').innerHTML = '';
      await acceptParse(r.parse);
    } catch (e) {
      msg.innerHTML = '';
      msg.appendChild(notice('severe', 'Claude could not read it', claudeErr(e)));
    }
  }));
  host.appendChild(el('div', { class: 'modal-back', onclick: e => { if (e.target === host.firstChild) close(); } },
    el('div', { class: 'modal' }, [
      el('header', {}, [el('h3', { text: 'Read with Claude: ' + pv.file_name }),
        el('button', { class: 'btn sm close', text: 'Close', onclick: close })]),
      el('div', { class: 'mbody' }, [
        el('dl', { class: 'kv' }, [
          el('dt', { text: 'File' }), el('dd', { text: pv.file_name + ' \u00b7 '
            + (pv.bytes / 1048576).toFixed(1) + ' MB' }),
          el('dt', { text: 'Pages' }), el('dd', { text: pv.pages + (pv.requests > 1
            ? ' (sent in ' + pv.requests + ' parts)' : '') }),
          el('dt', { text: 'Reads with' }), el('dd', { text: pv.label + ' \u00b7 ' + pv.model }),
          el('dt', { text: 'Cost' }), est,
        ]),
        notice('info', 'Privacy', pv.consent + ' ' + pv.privacy),
        el('div', { class: 'muted-note', text: 'Claude only transcribes item numbers, descriptions, '
          + 'units and quantities \u2014 no prices. Every line lands in the grid tagged '
          + '\u201cread by Claude\u201d, with the checks it failed, for you to confirm.' }),
        msg,
        el('div', { class: 'row-actions', style: 'margin-top:10px' }, [readBtn, countBtn, cancel]),
      ]),
    ])));
}

function claudeErr(e) {
  const d = (e && e.body) || {};
  const hint = {
    consent_required: 'The server needs your consent for this document.',
    unavailable: PUBLIC ? CLAUDE_DEMO_OFF
      : 'Reading with Claude is not set up (web/README.md, \u201cSetting up Claude reading\u201d).',
    rate_limited: 'Anthropic is rate limiting this account; try again in a minute.',
    refused: 'Claude declined this document; nothing was added.',
    bad_output: 'The answer was not usable; nothing was added. Try again, or paste the rows.',
    truncated: 'The answer was cut off; nothing was added.',
    timeout: 'No answer in time; try again.',
    auth: 'The credential was rejected.',
  }[d.code] || '';
  return String((e && e.message) || e) + (hint ? ' ' + hint : '');
}

function newLine(l) {
  return {
    row_id: l.row_id || ('r' + (++S.seq)),
    item_no: l.item_no || '',
    description: l.description || '',
    unit: l.unit || '',
    quantity: isNum(l.quantity) ? Number(l.quantity) : null,
    include: true,
    amount: null,
    amount_src: null,     // 'file' | 'user'
    file_amount: isNum(l.amount) ? Number(l.amount) : null,
    file_unit_price: isNum(l.unit_price) ? Number(l.unit_price) : null,
    assumed_total: null,
    cls: null,
    issues: l.issues || [],
    confidence: l.confidence || 'ok',
    origin: l.origin || '',        // 'claude' when the Claude reader read it
    page: l.page || null,
    assumed: Array.isArray(l.assumed) ? l.assumed.slice() : [],   // 'unit' | 'quantity'
  };
}

// The estimator typed over a value the reader assumed (a lump sum's LS / 1):
// it is theirs now, and the "assumed -- check" note goes with it.
function confirmAssumed(l, field) {
  if (!l.assumed || !l.assumed.includes(field)) return;
  l.assumed = l.assumed.filter(f => f !== field);
  if (!l.assumed.length) {
    l.issues = (l.issues || []).filter(i => !/^assumed/.test(i));
    if (!l.issues.length) l.confidence = 'ok';
  }
}

// A line the estimate cannot price yet: no quantity (and no owner-set amount
// that stands in for one). It is left out of the request, and the page says
// so, until the quantity is filled in.
function missingQuantity(l) {
  // a contingency line is a share of the rest or a fixed sum: no quantity
  // needed (estimateRequest sends 1 LS when it has none)
  if (isContingencyLine(l) || isMobilizationLine(l)) return false;
  return !(l.quantity > 0) && !(l.amount > 0) && !(l.amount_pct > 0);
}

async function uploadTakeoff(file) {
  const st = $('#file-status');
  st.innerHTML = '';
  st.appendChild(notice('info', null, 'Reading ' + file.name + '…'));
  const fd = new FormData();
  fd.append('file', file);
  try {
    const p = await api('/api/takeoff/file', { method: 'POST', body: fd });
    st.innerHTML = '';
    await acceptParse(p);
  } catch (e) {
    st.innerHTML = '';
    st.appendChild(notice('severe', 'Couldn\u2019t read ' + file.name, String(e.message || e)));
  }
}

async function acceptParse(p) {
  // Row numbers start over when the user reads a different takeoff.
  if (!S.parse || JSON.stringify(S.parse.lines) !== JSON.stringify(p.lines)
      || JSON.stringify(S.parse.project) !== JSON.stringify(p.project)) {
    S.ws.lines = {};
    S.ws.open = {};
    S.ws.basis = 'p70';
  }
  S.parse = p;
  // the takeoff template's project block (user, 2026-11-21): typed once, it
  // heads the worksheet and the exported OPCC
  const pj = p.project || {};
  if (pj.name) S.ws.name = pj.name;
  if (pj.project_no) S.ws.project_no = pj.project_no;
  if (pj.prepared_by) S.ws.prepared_by = pj.prepared_by;
  S.seq = 0;
  S.lines = (p.lines || []).map(l => newLine(Object.assign({}, l, { row_id: null })));
  S.bidders.mode = 'auto';
  clearResult();
  renderParseNotes();
  renderGrid();
  if (!S.lines.length) {
    toast('Couldn\u2019t read this \u2014 see the note above the grid.', 'err');
    document.getElementById('parse-notes').scrollIntoView({ block: 'nearest' });
    return;
  }
  toast('Read ' + S.lines.length + ' line item(s)' + (p.n_unread ? '; ' + p.n_unread + ' line'
    + (p.n_unread === 1 ? '' : 's') + ' could not be read (see the note above the grid)' : '')
    + '. Check the “Earlier bids” column.', 'ok');
  await classifyAll();
  document.getElementById('sec-input').scrollIntoView({ behavior: 'smooth' });
}

function renderParseNotes() {
  const host = $('#parse-notes');
  host.innerHTML = '';
  const p = S.parse;
  if (!p) return;
  if (p.unreadable) {
    host.appendChild(notice('severe', 'Couldn\u2019t read this', el('div', {}, [
      el('div', { text: p.unreadable.reason || 'No line items could be read.' }),
      p.unreadable.hint ? el('div', { class: 'muted-note', style: 'margin-top:4px',
        text: p.unreadable.hint }) : null,
    ])));
  }
  if (p.n_unread) host.appendChild(unreadNote(p));
  if (p.mock) {
    host.appendChild(notice('severe', 'These items are MOCK data, not read from your file',
      'The OCR engine (shared/ocr_extract.py) has not been delivered, so the image reader '
      + 'returned a stand-in. Nothing here may be priced. Paste the items as text instead.'));
  }
  if (p.notes && p.notes.length && !p.unreadable) {
    host.appendChild(el('details', { class: 'fold howcalc' }, [
      el('summary', { text: 'How \u201c' + String(p.source || 'input').slice(0, 80)
        + '\u201d was read (' + p.method + ')' }),
      el('ul', { class: 'tight howbody' }, p.notes.map(n => el('li', { text: n }))),
    ]));
  }
  const fold = $('#skipped-fold');
  fold.innerHTML = '';
  fold.hidden = !p.n_skipped;
  if (p.n_skipped) {
    fold.appendChild(el('summary', { text: 'Headings and totals (' + p.n_skipped
      + ') \u2014 not read as pay items' }));
    fold.appendChild(el('table', { class: 'mini' }, [
      el('thead', {}, el('tr', {}, [el('th', { text: 'Row' }), el('th', { text: 'Why' }),
        el('th', { text: 'Text' }), el('th', {})])),
      el('tbody', {}, (p.skipped || []).map(s => el('tr', {}, [
        el('td', { text: s.row || '\u2014' }), el('td', { text: s.reason }),
        el('td', { class: 'dim rawtext', text: clipText(s.raw, 120) }),
        el('td', {}, addToGridButton(s.raw)),
      ]))),
    ]));
  }
}

// at most n characters (whole code points), with an ellipsis when cut
function clipText(v, n) {
  const a = Array.from(String(v === null || v === undefined ? '' : v));
  return a.length > n ? a.slice(0, n - 1).join('') + '\u2026' : a.join('');
}

function addToGridButton(raw) {
  return el('button', { class: 'btn ghost sm', type: 'button', text: 'Add to the grid',
    title: 'Add this text as a line, to fix it in the grid',
    onclick: () => {
      addRow();
      const l = S.lines[S.lines.length - 1];
      l.description = String(raw || '').replace(/\s*\|\s*/g, ' ').trim().slice(0, 300);
      renderGrid();
      classifyOne(l);
    } });
}

// "N lines could not be read": what the reader could not take as a pay item
// (garbled text, symbols or numbers only, words with no unit or quantity),
// shown as written -- plain text, cut to 120 characters, wrapped anywhere --
// above the grid, folded. Nothing in it is estimated.
function unreadNote(p) {
  const n = p.n_unread;
  const list = p.unread || [];
  return el('details', { class: 'fold unread', id: 'unread-note' }, [
    el('summary', { text: n + ' line' + (n === 1 ? '' : 's') + ' could not be read' }),
    el('div', { class: 'muted-note', text: 'Shown as written; they are not in the estimate. '
      + 'If one is a pay item, add it to the grid and fill in its unit and quantity.' }),
    el('ul', { class: 'unread-list' }, list.map(s => el('li', {}, [
      el('span', { class: 'rawtext', text: clipText(s.raw, 120) }),
      el('span', { class: 'why', text: (s.row ? 'Line ' + s.row + ' \u00b7 ' : '') + s.reason }),
      addToGridButton(s.raw),
    ]))),
    n > list.length ? el('div', { class: 'muted-note', text: 'And ' + (n - list.length) + ' more' }) : null,
  ]);
}

/* ------------------------------------------------------ what a line is */

function bidDate() { return $('#in-biddate').value || null; }

function linePayload(l) {
  return { row_id: l.row_id, description: l.description, unit: l.unit, quantity: l.quantity,
    file_amount: l.file_amount, file_unit_price: l.file_unit_price, confidence: l.confidence, issues: l.issues };
}

// An uploaded takeoff's amount / unit-price column is used for owner-set
// allowance lines only (the server decides: cls.import_amount), and never
// over an amount the user typed.
function adoptImportAmount(l) {
  const c = l.cls;
  if (!c || l.amount_src === 'user') return;
  if (c.owner_set_like && c.import_amount > 0) {
    l.amount = c.import_amount;
    l.amount_src = 'file';
    l.amount_pct = null;
  } else if (l.amount_src === 'file') {
    l.amount = null;
    l.amount_src = null;
  }
  // a contingency allowance is a share of the other lines (user, 2026-11-21:
  // "a contingency should be a percentage"): 10% unless the user or the file gave $
  if (isContingencyLine(l) && !(l.amount > 0) && !isNum(l.amount_pct)) l.amount_pct = DEFAULT_CONTINGENCY;
  if (!isContingencyLine(l) && l.amount_src !== 'user') l.amount_pct = null;
}

// A contingency allowance in the takeoff, as the server marks it
// (ignore_rule.py): an allowance worded as a contingency that holds one sum.
// It is not priced from history: its amount is a share of the other lines,
// picked from a list, or the owner's fixed amount.
function isContingencyLine(l) {
  return !!(l && l.cls && l.cls.is_contingency);
}

function isMobilizationLine(l) {
  const c = l?.cls;
  return !!c && c.mobilization && !c.owner_set_like && !(l.amount > 0 || l.amount_pct > 0);
}

function mobilizationPercent(l) {
  if (!isMobilizationLine(l)) return null;
  const pct = Number(l.mobilization_pct);
  return MOBILIZATION_PCTS.includes(pct) ? pct : 5;
}

function mobilizationControl(l) {
  const current = mobilizationPercent(l);
  const options = MOBILIZATION_PCTS.map(p => el('option', {
    value: String(p), selected: p === current, text: p + '%',
  }));
  return el('div', { class: 'cpctcell' }, [
    el('select', { class: 'cpct', 'data-col': 'mobilization_pct', 'data-fk': focusKey('o', l.row_id, 'mobilization_pct'),
      'aria-label': 'Mobilization percentage for ' + rowName(l),
      onchange: e => {
        l.mobilization_pct = Number(e.target.value);
        markStale();
        afterInput(renderGrid);
      },
    }, options),
    el('span', { class: 'dim', text: 'of other construction items before contingency' }),
  ]);
}

// The same line in an estimate, as the server marks it.
function isContingencyResult(l) {
  return !!(l && l.is_contingency);
}

// A worksheet line with nothing to look up: a contingency, or any owner-set
// line given as a share of the other lines (the server's below_subtotal). No
// references, accuracy or price picks -- what it is and its amount.
function shareOrContingency(l) {
  return !!(l && l.below_subtotal);
}

// A contingency line's amount, from a list: a share of the other lines, or
// the owner's fixed amount when the bid form prints one (then a $ box).
function contingencyControl(l) {
  const fixed = l.amount > 0 || !!l.cont_fixed;
  const cur = Number(l.amount_pct);
  const pcts = LINE_CONTINGENCY_PCTS.slice();
  if (cur > 0 && !pcts.includes(cur)) { pcts.push(cur); pcts.sort((a, b) => a - b); }
  const none = !fixed && !(cur > 0);
  const done = () => { markStale(); afterInput(renderGrid); suggestBidders(); };
  const sel = el('select', { class: 'cpct', 'data-fk': focusKey('o', l.row_id, 'cpct'),
    'aria-label': 'Contingency' + (l.item_no ? ', item ' + l.item_no : ''),
    title: 'Contingency: a share of the subtotal (every other line’s expected low bid), or the owner’s '
      + 'fixed amount from the bid form. Taken at face value, outside the competition discount.',
    onchange: e => {
      const v = e.target.value;
      if (!v) return;
      l.cont_fixed = v === 'fixed';
      l.amount_pct = l.cont_fixed ? null : Number(v);
      if (!l.cont_fixed) l.amount = null;
      l.amount_src = 'user';
      done();
    } }, (none ? [el('option', { value: '', text: 'Pick…', selected: true })] : [])
      .concat(pcts.map(p => el('option', { value: String(p), selected: !fixed && cur === p, text: p + '%' })))
      .concat([el('option', { value: 'fixed', text: 'Fixed $', selected: fixed })]));
  if (!fixed) return el('div', { class: 'cpctcell' }, [sel,
    el('span', { class: 'dim', text: 'of the subtotal' })]);
  return el('div', { class: 'cpctcell' }, [sel, el('input', { type: 'text',
    class: 'cellinput num' + (l.amount > 0 ? '' : ' hintfill'), placeholder: 'Owner’s $',
    value: l.amount > 0 ? qtyFmt(l.amount) : '', 'data-fk': focusKey('o', l.row_id, 'amount'),
    inputmode: 'decimal', 'aria-label': 'Fixed contingency amount for ' + rowName(l),
    title: 'The owner’s fixed contingency amount, from the bid form',
    onchange: e => {
      const v = parseNum(e.target.value);
      l.amount = v > 0 ? v : null;
      l.amount_src = 'user';
      e.target.value = l.amount > 0 ? qtyFmt(l.amount) : '';
      done();
    } })]);
}

// "10%" or "10 %" -> {pct: 10}; "50,000" -> {amount: 50000}; anything else -> {}
function parseAmountOrPct(text) {
  const t = String(text || '').trim();
  const m = t.match(/^(\d+(?:\.\d+)?)\s*%$/);
  if (m) { const p = Number(m[1]); return p > 0 && p <= 100 ? { pct: p } : {}; }
  const v = parseNum(t);
  return v > 0 ? { amount: v } : {};
}

function amountCellText(l) {
  if (l.amount > 0) return qtyFmt(l.amount);
  if (isNum(l.amount_pct) && l.amount_pct > 0) return l.amount_pct + '%';
  return '';
}

function updateOwnerAmount(l, text) {
  const parsed = parseAmountOrPct(text);
  l.amount = parsed.amount || null;
  l.amount_pct = parsed.pct || null;
  l.amount_src = 'user';
  markStale();
  refreshEstimateButton();
}

function requiresTakeoffPrice(l) {
  const c = l.cls || {};
  return !!(c.mobilization || c.needs_price || c.owner_set_like);
}

// One category for every line the model does not price (owner, 2026-11-29:
// "left out of the model, and I fill them in before estimating; my price
// comes first"): a lump sum, a line without a unit or without an earlier bid
// of the same item (the server's cls.needs_price), and owner-set money.
// Mobilization keeps its percentage and a contingency its share. null when
// the model prices the line.
function yourPriceReason(l) {
  const c = l.cls || {};
  if (isMobilizationLine(l) || isContingencyLine(l)) return null;
  if (c.owner_set_like) return 'owner-set amount';
  if (c.needs_price === 'lump_sum' || c.mobilization) return 'lump sum';
  return { no_unit: 'no unit', no_history: 'no earlier bid of this item',
    not_matched: 'not matched with earlier bids' }[c.needs_price] || null;
}

// The same list in words, for the hints.
const YOUR_PRICE_KINDS = 'lump sums, lines without a unit or an earlier bid of the same item, owner-set amounts';

function hasYourPrice(l) { return l.assumed_total > 0 || l.amount > 0 || l.amount_pct > 0; }

function needsAssumedTotal(l) {
  return requiresTakeoffPrice(l) && !l.cls.owner_set_like && !isMobilizationLine(l)
    && !(l.amount > 0 || l.amount_pct > 0);
}

function missingTakeoffPrice(l) {
  if (!requiresTakeoffPrice(l) || isMobilizationLine(l)) return false;
  if (needsAssumedTotal(l)) return !(l.assumed_total > 0);
  return !(l.amount > 0 || l.amount_pct > 0);
}

async function classifyAll(lines = S.lines) {
  if (!S.options || !lines.length) { renderGrid(); return; }
  const versions = new Map();
  for (const l of lines) {
    classifyPending.delete(l);
    l.classificationVersion = (l.classificationVersion || 0) + 1;
    versions.set(l, l.classificationVersion);
    l.classifying = true;
    l.classificationFailed = false;
  }
  refreshEstimateButton();
  let results = new Map();
  let error;
  try {
    const r = await postJSON('/api/classify', { lines: lines.map(linePayload), bid_date: bidDate() });
    results = new Map(r.lines.map(c => [c.row_id, c]));
  } catch (e) { error = e; }

  const active = new Set(S.lines);
  let updated = false, failed = false;
  for (const [l, version] of versions) {
    // A later edit or replacement takeoff owns this row now.
    if (!active.has(l) || l.classificationVersion !== version) continue;
    updated = true;
    l.cls = results.get(l.row_id) || null;
    l.classifying = false;
    l.classificationFailed = !l.cls;
    if (!l.cls) { failed = true; continue; }
    adoptImportAmount(l);
    if (!needsAssumedTotal(l) && !unmatched(l)) l.assumed_total = null;
    if (!isMobilizationLine(l)) l.mobilization_pct = null;
  }
  if (!updated) return;
  if (failed) toast('Could not check all items. Edit the affected item or read the takeoff again.'
    + (error ? ' ' + error.message : ''), 'err');
  matchTakeoff();
  renderGrid();
  suggestBidders();
}

// The lines edited since the last classify request; one debounced request
// takes all of them. (One shared debounce per call used to drop every edited
// line but the last when the estimator moved quickly from row to row.)
const classifyPending = new Set();
const classifyFlush = debounce(() => {
  const ls = S.lines.filter(l => classifyPending.has(l));
  classifyPending.clear();
  if (ls.length) classifyAll(ls);
}, 350);

function classifyOne(l) {
  // Invalidate in-flight results immediately, including during the debounce.
  l.classificationVersion = (l.classificationVersion || 0) + 1;
  l.classifying = true;
  l.classificationFailed = false;
  refreshEstimateButton();
  classifyPending.add(l);
  classifyFlush();
}

/* ------------------------------------------- matching with earlier bids */

// A line is priced from the earlier city bids of the same item. DeepSeek
// compares every line with the most similar ones, which takes some seconds for
// a schedule. The server asks in the background; the page asks how far it is
// and Estimate waits for it. Where there is no key for DeepSeek, a line that no
// city has bid before in the same words is the user's to price.
const MATCH_QUIET_MS = 1500, MATCH_POLL_MS = 1000;
const MATCH_OFF = ['no_model', 'no_library'];     // nothing on this server can read
let matchTimer = null, matchRound = 0;

function unmatched(l) { return !!(l.cls && l.cls.same_item && !l.cls.same_item.complete); }
function openMatches() { return S.lines.filter(l => l.include && !l.classifying && unmatched(l)); }
function matching() { return !!S.match && ['waiting', 'reading'].includes(S.match.state); }

// After the takeoff has changed. A line that is being typed is not read yet.
function matchTakeoff(retry) {
  clearTimeout(matchTimer);
  const round = ++matchRound;
  if (!openMatches().length) S.match = null;
  else if (!S.match || !MATCH_OFF.includes(S.match.state)) {
    S.match = { state: 'waiting' };
    matchTimer = setTimeout(() => askMatch(round, retry), retry ? 0 : MATCH_QUIET_MS);
  }
  refreshEstimateButton();
}

async function askMatch(round, retry) {
  const asked = new Map(openMatches().map(l => [l.row_id, [l, l.classificationVersion]]));
  if (!asked.size) { matchTakeoff(); return; }
  let r;
  try {
    r = await postJSON('/api/match', { lines: Array.from(asked.values(), ([l]) => linePayload(l)),
      bid_date: bidDate(), retry: !!retry });
  } catch (e) {
    r = { state: 'error', message: 'The lines could not be matched with earlier bids ('
      + String(e.message).replace(/\.$/, '') + '). Try again, or enter your price for the lines that are still open.',
      lines: Array.from(asked.values(), ([l]) => ({ row_id: l.row_id, needs_price: l.cls.needs_price
        || (isMobilizationLine(l) || l.cls.owner_set_like ? null : 'not_matched') })) };
  }
  if (round !== matchRound) return;         // the takeoff has changed since
  let changed = false;
  for (const x of r.lines) {
    const [l, version] = asked.get(x.row_id) || [];
    if (!l || l.classificationVersion !== version) continue;
    const { row_id, ...found } = x;
    changed = changed || JSON.stringify(Object.keys(found).map(k => l.cls[k])) !== JSON.stringify(Object.values(found));
    Object.assign(l.cls, found);
    if (!needsAssumedTotal(l) && !unmatched(l)) l.assumed_total = null;
  }
  S.match = r;
  if (matching()) matchTimer = setTimeout(() => askMatch(round), MATCH_POLL_MS);
  else suggestBidders();
  if (changed) afterInput(renderGrid);
  refreshEstimateButton();
}

// How far the matching is; Estimate waits for it.
function matchProgress() {
  const all = S.lines.filter(l => l.include && l.cls).length;
  return 'Matching with earlier city bids: ' + (all - openMatches().length) + ' of ' + all + ' lines done.';
}

// Why lines stay unmatched, above the takeoff.
function renderMatchNote() {
  const m = matching() ? null : S.match, note = $('#match-note');
  const text = (m && m.message) || '';
  if (note.dataset.text === text) return;
  note.dataset.text = text;
  note.hidden = !text;
  note.replaceChildren(document.createTextNode(text + ' '), ...(m && m.state === 'error'
    ? [el('button', { class: 'btn sm', type: 'button', text: 'Try again', onclick: () => matchTakeoff(true) })] : []));
}

/* ---------------------------------------------------------------- the grid */

// The grid is rebuilt wholesale on every change, and classification is
// async, so a rebuild can land while the estimator types somewhere else. The
// focused cell's own text and caret are carried across every rebuild
// (focusState / restoreFocus, keyed on each cell's data-fk).
function renderGrid() {
  const focus = focusState();
  const has = S.lines.length > 0;
  $('#grid-head').hidden = !has;
  $('#grid-wrap').hidden = !has;
  $('#addrow-bar').hidden = !has;
  const body = $('#review-body');
  body.innerHTML = '';
  S.lines.forEach((l, i) => body.appendChild(gridRow(l, i)));
  renderGridLegend(body);
  body.querySelectorAll('textarea.desc').forEach(growDesc);
  const n = S.lines.filter(l => l.include).length;
  const noq = S.lines.filter(l => l.include && missingQuantity(l)).length;
  const unc = S.lines.filter(l => l.include && yourPriceReason(l) && !hasYourPrice(l)).length;
  const chk = S.lines.filter(l => l.include && l.cls && l.cls.intake && l.cls.intake.low
    && !isContingencyLine(l)).length;
  const byc = S.lines.filter(l => l.origin === 'claude').length;
  $('#review-count').textContent = n + ' of ' + S.lines.length + ' lines included'
    + (chk ? ' · ' + chk + ' to check' : '')
    + (noq ? ' · ' + noq + ' with no quantity (left out of the estimate until filled in)' : '')
    + (unc ? ' · ' + unc + ' still need your price' : '')
    + (byc ? ' · ' + byc + ' read by Claude' : '');
  renderPricingInputs();
  restoreFocus(focus);
  syncProjectContingency();
  refreshEstimateButton();
}

function renderGridLegend(body) {
  const labels = [
    ['unc', 'Your price', 'The model does not price this line (' + YOUR_PRICE_KINDS
      + '). Enter your line total in Pricing inputs before estimating.'],
    ['lowc', 'Mobilization %', 'Set the mobilization percentage in Pricing inputs.'],
    ['check', 'Check', 'Review the stated issue in this line before estimating.'],
    ['no', 'Unit issue', 'Check the unit against the original schedule.'],
    ['allow', 'Owner-set', "The owner's amount, used at face value."],
    ['info', 'Your input', 'A line amount you supplied.'],
    ['claude', 'Read by Claude', 'Read from a PDF by Claude; check it against the document.'],
  ].filter(([kind]) => body.querySelector('.badge.' + kind));
  $('#grid-legend-heading').hidden = !labels.length;
  $('#grid-legend').replaceChildren(...labels.map(([kind, label, meaning]) => el('li', {}, [
    el('span', { class: 'badge ' + kind, text: label }),
    el('span', { class: 'legend-meaning', text: meaning }),
  ])));
}

function claudeBadge(l) {
  return el('span', { class: 'badge claude',
    title: 'Transcribed by Claude from the PDF' + (l.page ? ' (page ' + l.page + ')' : '')
      + '. Check it against the document.' + ((l.issues || []).length ? '\n' + l.issues.join('\n') : ''),
    text: 'Read by Claude' + (l.page ? ' · p.' + l.page : '') });
}

// What prices a line: the earlier projects that bid the same item.
function sameItem(l) {
  const c = l.cls, x = c.same_item, n = x.projects;
  const text = isMobilizationLine(l) ? 'Mobilization'
    : n ? 'Same item in ' + n + ' earlier project' + (n === 1 ? '' : 's')
    : !x.complete ? (matching() ? 'Looking for earlier bids…' : 'Not matched with earlier bids')
    : x.state === 'lump sum' ? 'Lump sum' : x.state === 'allowance' ? 'Allowance'
    : c.unit ? 'No earlier bid of this item' : 'Needs a unit';
  return el('div', {}, [
    el('span', { class: 'fam', text, title: 'Read as: ' + c.desc_norm
      + (n && c.accuracy.tooltip ? '\n' + c.accuracy.tooltip : '') }),
    el('span', { class: 'unitn', text: c.unit || 'no unit' }),
  ]);
}

const CHECKS = { no_quantity: 'no quantity', no_unit: 'no unit', unknown_unit: 'unit?', odd_quantity: 'quantity?',
  assumed: 'unit assumed (LS)', reader_unsure: 'reader unsure' };

function clsCell(l) {
  const c = l.cls;
  if (!c) return el('span', { class: 'dim', text: l.description ? 'Checking…' : '—' });
  // a contingency: no unit, checks or earlier bids, only what it is (user,
  // 2026-11-21)
  if (isContingencyLine(l)) return el('div', { class: 'clscell' }, [
    el('div', {}, el('span', { class: 'fam', text: 'Contingency',
      title: 'Set the contingency percentage or enter the owner’s fixed amount in Pricing inputs.' })),
    l.origin === 'claude' ? el('div', { class: 'badges' }, claudeBadge(l)) : null,
  ]);
  const badges = [];
  // the model does not price it: your price, a reminder until it is in
  if (yourPriceReason(l) && !(c.owner_set_like && l.amount > 0)) {
    const given = hasYourPrice(l);
    badges.push(el('span', { class: 'badge ' + (given ? 'info' : 'unc'),
      title: given ? 'Your price is in. The model leaves this line to you.'
        : 'The model does not price this line. Enter your line total in Pricing inputs.',
      text: 'Your price' }));
  }
  if (isMobilizationLine(l)) badges.push(el('span', { class: 'badge lowc',
    title: 'Review the mobilization percentage in Pricing inputs.', text: 'Mobilization %' }));
  if (l.amount > 0) badges.push(el('span', { class: 'badge allow',
    title: 'Owner-set money, taken at face value and kept out of the competition discount'
      + (l.amount_src === 'file' ? ' (amount read from the uploaded file)' : ''),
    text: 'Owner-set' + (l.amount_src === 'file' ? ' (file)' : '') }));
  const check = c.intake || {}, reasons = check.reasons || [];
  if (!reasons.some(x => x.code === 'no_unit' || x.code === 'unknown_unit')) {
    (c.issues || []).filter(x => /unit/.test(x)).forEach(x =>
      badges.push(el('span', { class: 'badge no', text: x })));
  }
  if (l.origin === 'claude') badges.push(claudeBadge(l));
  if (check.low) badges.push(el('span', { class: 'badge check',
    title: 'Low confidence — check this line: ' + reasons.map(x => x.text).join('; '),
    text: 'Check: ' + reasons.map(x => CHECKS[x.code] || x.code).join(', ') }));
  return el('div', { class: 'clscell' }, [
    sameItem(l),
    badges.length ? el('div', { class: 'badges' }, badges) : null,
  ]);
}

function capText(l) {
  const a = printedCapAmount(l);
  const cap = l.printed_cap;
  return 'The bid form caps this at ' + cap.text + ' of the '
    + (cap.basis === 'rest' ? 'rest of the bid' : 'total bid')
    + (a !== null ? ' = ' + money(a) + ' with your other amounts' : '')
    + '. Bidders usually price it at or just under the printed cap.';
}

// A printed cap on a mobilization line ("5% Max"): the amount it allows,
// from the user's own amounts on every other line. "of the total bid":
// c / (1 - c) x the rest; "of the rest": c x the rest.
function printedCapAmount(l) {
  const cap = l.printed_cap;
  if (!cap || !S.result) return null;
  let rest = 0;
  (S.result.lines || []).forEach(o => {
    if (o.row_id === l.row_id) return;
    const a = wsAmount(o, wsLine(o));
    if (a !== null) rest += a;
  });
  if (!(rest > 0)) return null;
  const c = Number(cap.pct);
  return cap.basis === 'rest' ? c * rest : c / (1 - c) * rest;
}

// A null summary leaves the optional owner-set entry available on ordinary lines.
function pricingGridSummary(l) {
  const kind = pricingInputKind(l);
  if (!kind) return null;
  if (kind === 'mobilization') return mobilizationPercent(l) + '%';
  let total;
  if (kind === 'assumption') total = l.assumed_total;
  else if (l.amount > 0) total = l.amount;
  else if (l.amount_pct > 0) return l.amount_pct + '%';
  if (total > 0) return '$' + qtyFmt(total);
  if (!l.include) return 'Excluded';
  return missingTakeoffPrice(l) ? 'Amount required' : 'Enter below';
}

function gridRow(l, i) {
  const cont = isContingencyLine(l);
  const mob = isMobilizationLine(l);
  const share = cont || mob;
  const low = l.cls && l.cls.intake && l.cls.intake.low && !cont;
  const tr = el('tr', { class: (l.include ? '' : 'excluded') + (low ? ' checkrow' : ''),
    'data-row': l.row_id });
  tr.appendChild(el('td', { class: 'tight' }, el('input', {
    type: 'checkbox', checked: l.include, title: 'Include this line in the estimate',
    'data-fk': focusKey('g', l.row_id, 'include'),
    onchange: e => { l.include = e.target.checked; matchTakeoff(); afterInput(renderGrid);
      markStale(); suggestBidders(); },
  })));
  tr.appendChild(el('td', { class: 'tight' }, el('input', {
    class: 'cellinput', type: 'text', value: l.item_no, 'data-col': 'item_no', 'data-i': i,
    'data-fk': focusKey('g', l.row_id, 'item_no'),
    oninput: e => { l.item_no = e.target.value; markStale(); },
    onchange: () => afterInput(renderGrid),
  })));
  // a long description wraps onto as many lines as it needs (user,
  // 2026-11-21: "you must wrap"); Enter moves on, it never adds a line break
  tr.appendChild(el('td', { class: 'tight descc' }, el('textarea', {
    class: 'cellinput desc', rows: 1, text: l.description || '', spellcheck: 'false',
    'data-col': 'description', 'data-i': i, 'data-fk': focusKey('g', l.row_id, 'description'),
    oninput: e => {
      growDesc(e.target);
      l.description = e.target.value.replace(/\s*\n\s*/g, ' ');
      markStale(); classifyOne(l);
    },
  })));
  const assumedU = (l.assumed || []).includes('unit'), assumedQ = (l.assumed || []).includes('quantity');
  const needU = !l.unit && !share, needQ = !(l.quantity > 0) && !share;
  tr.appendChild(el('td', { class: 'tight' }, el('input', {
    class: 'cellinput' + (needU ? ' flag' : (l.unit && assumedU ? ' assumed' : '')), type: 'text', value: l.unit,
    'data-col': 'unit', 'data-i': i, placeholder: share ? '' : 'needs input', 'data-fk': focusKey('g', l.row_id, 'unit'),
    title: l.unit && assumedU ? 'Assumed (a lump-sum wording with no unit) \u2014 check it' : needU ? 'Needs a unit' : '',
    'aria-invalid': needU ? 'true' : null,
    oninput: e => { l.unit = e.target.value; confirmAssumed(l, 'unit'); e.target.classList.remove('assumed');
      markStale(); classifyOne(l); },
  })));
  tr.appendChild(el('td', { class: 'tight' }, el('input', {
    class: 'cellinput num' + (needQ ? ' flag' : (l.quantity > 0 && assumedQ ? ' assumed' : '')), type: 'text',
    value: qtyFmt(l.quantity), 'data-col': 'quantity', 'data-i': i, placeholder: share ? '' : 'needs input',
    'data-fk': focusKey('g', l.row_id, 'quantity'),
    title: l.quantity > 0 && assumedQ ? 'Assumed 1 (a lump sum) \u2014 check it' : needQ
      ? 'Needs a quantity: the line is left out of the estimate until it has one' : '',
    'aria-invalid': needQ ? 'true' : null,
    onchange: e => {
      l.quantity = parseNum(e.target.value);
      confirmAssumed(l, 'quantity');
      e.target.value = qtyFmt(l.quantity);
      e.target.classList.toggle('flag', !(l.quantity > 0) && !share);
      // the quantity is part of the line's checks (no quantity, a lump sum
      // with a quantity other than 1): classify it again; the grid is rebuilt
      // after the click that ended the edit, not during it
      markStale(); afterInput(renderGrid); classifyOne(l); suggestBidders();
    },
  })));
  tr.appendChild(el('td', {}, clsCell(l)));
  const summary = pricingGridSummary(l);
  tr.appendChild(el('td', { class: 'tight' }, summary !== null ? el('span', {
    text: summary, title: l.include ? 'Edit this item in Pricing inputs below.' : 'Excluded from the estimate.',
  }) : el('input', {
    class: 'cellinput num', type: 'text',
    value: amountCellText(l), 'data-col': 'amount', 'data-i': i,
    'data-fk': focusKey('g', l.row_id, 'amount'),
    title: 'Owner-set money only: the owner’s amount, taken at face value and kept out '
      + 'of the competition discount, or a share of the subtotal such as "10%". Leave '
      + 'blank for a line bidders price.',
    oninput: e => updateOwnerAmount(l, e.target.value),
    onchange: e => {
      updateOwnerAmount(l, e.target.value);
      e.target.value = amountCellText(l);
      markStale(); afterInput(renderGrid); suggestBidders();
      afterInput(() => renderTopAlerts(S.result));
    },
  })));
  tr.appendChild(el('td', {}, el('div', { class: 'row-actions nowrap' }, [
    el('button', { class: 'btn ghost sm danger', text: '✕', title: 'Delete row', 'aria-label': 'Delete row',
      onclick: () => { S.lines = S.lines.filter(x => x !== l); matchTakeoff(); renderGrid();
        markStale(); suggestBidders(); } }),
  ])));
  const amountLabel = cont ? 'Contingency' : mob ? 'Mobilization percentage'
    : needsAssumedTotal(l) ? 'Assumed line total ($)' : 'Owner-set amount';
  ['Include', 'Item', 'Description', 'Unit', 'Quantity', 'Earlier bids', amountLabel].forEach((label, index) => {
    const cell = tr.cells[index];
    cell.dataset.label = label;
    const field = cell.querySelector(':scope > input, :scope > textarea');
    if (field) field.setAttribute('aria-label', label);
  });
  return tr;
}

/* ---------------------------------------------- reorder rows by dragging */

// Press on a row -- not on a field, a list, a link or a button -- and drag
// it: the row lifts and follows the pointer, the rows it passes slide out of
// its way at once, and on release it glides into the gap. It is an insert,
// not a swap: every other row keeps its order. A press that does not move
// more than DRAG_PX is a click (on the worksheet: the references). Touch: a
// long press starts the drag, so a plain swipe still scrolls the page.
// Keyboard: Alt+Up / Alt+Down. Only transforms change during a drag, one
// requestAnimationFrame per frame; prefers-reduced-motion moves instantly.
// (User requests, 2026-11-20.)
const DRAG_PX = 6, LONG_PRESS_MS = 350, SLIDE_MS = 180;
const reduceMotion = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : null;
const NO_DRAG = 'input, select, textarea, button, a, label, details, summary';

// The pure insert: the item at `from` goes into the gap `gap` (0..n, counted
// in the original list); every other item keeps its relative order.
function moveTo(arr, from, gap) {
  const out = arr.slice();
  const [x] = out.splice(from, 1);
  out.splice(gap > from ? gap - 1 : gap, 0, x);
  return out;
}

function announce(msg) {
  const n = $('#sr-live');
  if (!n) return;
  n.textContent = '';
  setTimeout(() => { n.textContent = msg; }, 30);
}

function makeSortable(tbody, cfg) {
  let d = null;                 // the press / drag in progress
  let justDragged = false;
  const motion = () => !(reduceMotion && reduceMotion.matches);

  function setT(g, y, lift) {
    const t = y || lift ? 'translateY(' + y + 'px)' + (lift && motion() ? ' scale(1.02)' : '') : '';
    g.els.forEach(e => { e.style.transform = t; });
  }
  function begin() {
    const rows = cfg.rows();
    const top0 = tbody.getBoundingClientRect().top;
    const gs = rows.map(tr => ({ key: cfg.key(tr), els: cfg.group(tr).filter(Boolean), shift: 0 }));
    gs.forEach(g => {                       // one read of every row, then writes only
      const r0 = g.els[0].getBoundingClientRect();
      let bottom = r0.bottom;
      g.els.forEach(e => { const r = e.getBoundingClientRect(); if (r.height) bottom = Math.max(bottom, r.bottom); });
      g.top = r0.top - top0;
      g.h = bottom - r0.top;
    });
    const i = gs.findIndex(g => g.key === d.key);
    if (i < 0) { d = null; return; }
    Object.assign(d, { started: true, gs, i, g: gs[i], target: i });
    if (window.getSelection) { try { window.getSelection().removeAllRanges(); } catch (e) { /* ok */ } }
    tbody.classList.add('sorting');
    if (!motion()) tbody.classList.add('nomotion');
    d.g.els.forEach(e => e.classList.add('lifted'));
    document.documentElement.classList.add('rowdrag');
    setT(d.g, 0, true);
  }
  function autoscroll() {
    const edge = 56, vh = window.innerHeight;
    let v = 0;
    if (d.cy < edge) v = -Math.ceil((edge - d.cy) / 3);
    else if (d.cy > vh - edge) v = Math.ceil((d.cy - (vh - edge)) / 3);
    d.scrollV = v;
    if (!v) return;
    const box = tbody.closest('.tablewrap');
    if (box && box.scrollHeight > box.clientHeight + 1
        && ((v < 0 && box.scrollTop > 0) || (v > 0 && box.scrollTop + box.clientHeight < box.scrollHeight - 1))) {
      box.scrollTop += v;
    } else window.scrollBy(0, v);
  }
  function frame() {
    if (!d || !d.started) return;
    d.raf = 0;
    autoscroll();
    const dy = (d.cy - tbody.getBoundingClientRect().top) - d.yStart;
    setT(d.g, dy, true);
    const center = d.g.top + d.g.h / 2 + dy;
    let target = 0;
    d.gs.forEach((g, k) => { if (k !== d.i && g.top + g.h / 2 < center) target += 1; });
    if (target !== d.target) {               // the rows passed slide now
      d.target = target;
      d.gs.forEach((g, k) => {
        if (k === d.i) return;
        const s = (d.i < k && k <= target) ? -d.g.h : (target <= k && k < d.i) ? d.g.h : 0;
        if (s !== g.shift) { g.shift = s; setT(g, s, false); }
      });
    }
    if (d.scrollV) d.raf = requestAnimationFrame(frame);
  }
  function finish(commit) {
    const { g, gs, i: from } = d;
    const to = commit ? d.target : from;
    cancelAnimationFrame(d.raf);
    let y = 0;                               // where the row settles
    if (to > from) for (let k = from + 1; k <= to; k++) y += gs[k].h;
    else for (let k = to; k < from; k++) y -= gs[k].h;
    const keys = gs.map(x => x.key);
    const order = to !== from ? moveTo(keys, from, to > from ? to + 1 : to) : null;
    if (!order) gs.forEach(x => { if (x !== g && x.shift) { x.shift = 0; setT(x, 0, false); } });
    const done = () => {
      tbody.classList.remove('sorting', 'settling', 'nomotion');
      gs.forEach(x => x.els.forEach(e => { e.style.transform = ''; e.classList.remove('lifted'); }));
      document.documentElement.classList.remove('rowdrag');
      if (order) cfg.commit(order, keys[from], to);
    };
    if (motion()) {
      tbody.classList.add('settling');
      setT(g, y, false);
      setTimeout(done, SLIDE_MS + 30);
    } else done();
  }

  tbody.addEventListener('pointerdown', e => {
    if (d || (e.pointerType === 'mouse' && e.button !== 0)) return;
    const tr = e.target.closest(cfg.rowSel);
    if (!tr || !tbody.contains(tr) || e.target.closest(NO_DRAG)) return;
    d = { key: cfg.key(tr), id: e.pointerId, x0: e.clientX, y0: e.clientY, cy: e.clientY,
      yStart: e.clientY - tbody.getBoundingClientRect().top, started: false, raf: 0,
      touch: e.pointerType !== 'mouse' };
    if (d.touch) {
      d.timer = setTimeout(() => {
        if (!d || d.started) return;
        begin();
        if (d && navigator.vibrate) { try { navigator.vibrate(10); } catch (err) { /* ok */ } }
      }, LONG_PRESS_MS);
    }
  });
  window.addEventListener('pointermove', e => {
    if (!d || e.pointerId !== d.id) return;
    d.cy = e.clientY;
    if (!d.started) {
      if (Math.abs(e.clientY - d.y0) <= DRAG_PX && Math.abs(e.clientX - d.x0) <= DRAG_PX) return;
      if (d.touch) { clearTimeout(d.timer); d = null; return; }   // a swipe: it scrolls
      begin();
      if (!d) return;
    }
    if (!d.raf) d.raf = requestAnimationFrame(frame);
  }, { passive: true });
  const end = (commit) => e => {
    if (!d || e.pointerId !== d.id) return;
    clearTimeout(d.timer);
    if (d.started) {
      justDragged = true;
      setTimeout(() => { justDragged = false; }, 0);
      finish(commit);
    }
    d = null;
  };
  window.addEventListener('pointerup', end(true));
  window.addEventListener('pointercancel', end(false));
  document.addEventListener('keydown', e => {
    if (d && d.started && e.key === 'Escape') { e.preventDefault(); finish(false); d = null; }
  });
  // the click that ends a drag is not a click on the row
  tbody.addEventListener('click', e => { if (justDragged) { e.stopPropagation(); e.preventDefault(); } }, true);
  // a drag begun by a long press: the page must not scroll under the finger
  tbody.addEventListener('touchmove', e => { if (d && d.started) e.preventDefault(); }, { passive: false });
  tbody.addEventListener('selectstart', e => { if (d && d.started) e.preventDefault(); });
  tbody.addEventListener('contextmenu', e => { if (d && d.touch) e.preventDefault(); });
}

// A new order of the takeoff's lines (row ids). The results, the worksheet,
// the exports and saved worksheets follow it without pricing again.
function reorderLines(keys) {
  const by = new Map(S.lines.map(l => [l.row_id, l]));
  const seen = new Set(keys);
  S.lines = keys.map(k => by.get(k)).filter(Boolean).concat(S.lines.filter(l => !seen.has(l.row_id)));
  renderGrid();
  followOrder();
}

// A new order of the worksheet's lines: they take the takeoff's slots of
// the priced lines, in that order; lines not in the estimate keep theirs.
function reorderFromWorksheet(keys) {
  const inRes = new Set(keys);
  const by = new Map(S.lines.map(l => [l.row_id, l]));
  const queue = keys.map(k => by.get(k)).filter(Boolean);
  S.lines = S.lines.map(l => (inRes.has(l.row_id) ? queue.shift() : l)).filter(Boolean).concat(queue);
  renderGrid();
  followOrder();
}

function followOrder() {
  if (!S.result) return;
  const pos = new Map(S.lines.map((l, i) => [l.row_id, i]));
  const at = x => (pos.has(x.row_id) ? pos.get(x.row_id) : 1e9);
  const ord = (a, b) => at(a) - at(b);
  (S.result.lines || []).sort(ord);
  if (S.resultReq && Array.isArray(S.resultReq.items)) S.resultReq.items.sort(ord);
  renderWorksheet(S.result);
}

function rowName(l) { return ((l.item_no ? l.item_no + ' ' : '') + (l.description || 'new row')).trim(); }

// Alt+Up / Alt+Down on a line of the takeoff grid
function moveLineBy(l, step) {
  const i = S.lines.indexOf(l);
  const j = i + step;
  if (i < 0 || j < 0 || j >= S.lines.length) return;
  S.lines = moveTo(S.lines, i, step > 0 ? j + 1 : j);
  renderGrid();
  followOrder();
  announce(rowName(l) + ' moved to position ' + (j + 1) + ' of ' + S.lines.length + '.');
}

// "Renumber items": 1, 2, 3 ... in the order shown -- or on from the first
// line's own number (101, 102 ...). Only when asked; prices do not change.
function renumberItems() {
  if (!S.lines.length) return;
  const m = /^\s*(\d+)\s*$/.exec(String(S.lines[0].item_no || ''));
  const start = m ? parseInt(m[1], 10) : 1;
  const map = new Map();
  S.lines.forEach((l, k) => { l.item_no = String(start + k); map.set(l.row_id, l.item_no); });
  if (S.result) {
    (S.result.lines || []).forEach(x => { if (map.has(x.row_id)) x.item_no = map.get(x.row_id); });
    if (S.resultReq && Array.isArray(S.resultReq.items)) {
      S.resultReq.items.forEach(x => { if (map.has(x.row_id)) x.item_no = map.get(x.row_id); });
    }
    renderResult();
  }
  renderGrid();
  toast('Items renumbered ' + start + '–' + (start + S.lines.length - 1) + ' in the order shown.', 'ok');
}

// "+ Add row", under the last row: a new line at the end, in view, ready
function addRow(col) {
  let id;
  do { id = 'r' + (++S.seq); } while (S.lines.some(x => x.row_id === id));
  S.lines.push(newLine({ row_id: id }));
  renderGrid(); markStale();
  const row = $('#review-body tr[data-row="' + CSS.escape(id) + '"]');
  if (!row) return;
  row.scrollIntoView({ block: 'nearest', behavior: motion0() ? 'smooth' : 'auto' });
  const cell = $('[data-col="' + (col || 'description') + '"]', row);
  if (cell) cell.focus();
}

function motion0() { return !(reduceMotion && reduceMotion.matches); }

function initSortable() {
  makeSortable($('#review-body'), {
    rowSel: 'tr[data-row]',
    rows: () => $$('#review-body tr[data-row]'),
    key: tr => tr.dataset.row,
    group: tr => [tr],
    commit: (order, key, to) => {
      reorderLines(order);
      const l = S.lines.find(x => x.row_id === key);
      if (l) announce(rowName(l) + ' moved to position ' + (to + 1) + ' of ' + S.lines.length + '.');
    },
  });
  makeSortable($('#result-body'), {
    rowSel: 'tr[data-line]',
    rows: () => $$('#result-body tr[data-line]'),
    key: tr => tr.dataset.line,
    group: tr => [tr, $('#result-body tr[data-detail="' + CSS.escape(tr.dataset.line) + '"]')],
    commit: (order, key, to) => {
      reorderFromWorksheet(order);
      const l = S.lines.find(x => x.row_id === key);
      if (l) announce(rowName(l) + ' moved to position ' + (to + 1) + '.');
    },
  });
  // Alt+Up / Alt+Down on a worksheet line (the row itself or a field in it)
  $('#result-table').addEventListener('keydown', e => {
    if (!e.altKey || (e.key !== 'ArrowUp' && e.key !== 'ArrowDown')) return;
    const tr = e.target.closest && e.target.closest('tr[data-line]');
    if (!tr || !S.result) return;
    e.preventDefault();
    const keys = (S.result.lines || []).map(x => x.row_id);
    const i = keys.indexOf(tr.dataset.line);
    const j = i + (e.key === 'ArrowUp' ? -1 : 1);
    if (i < 0 || j < 0 || j >= keys.length) return;
    reorderFromWorksheet(moveTo(keys, i, e.key === 'ArrowUp' ? j : j + 1));
    const back = $('#result-body tr[data-line="' + CSS.escape(tr.dataset.line) + '"]');
    if (back) back.focus();
    const l = S.lines.find(x => x.row_id === tr.dataset.line);
    if (l) announce(rowName(l) + ' moved to position ' + (j + 1) + '.');
  });
  $('#btn-renumber').addEventListener('click', renumberItems);
}

/* ======================================================= PROJECT DETAILS */

function initProject() {
  $('#in-owner').addEventListener('input', onOwnerInput);
  $('#in-owner').addEventListener('change', () => { onOwnerInput(); markStale(); });
  $('#in-worktype').addEventListener('input', onWorkTypeInput);
  $('#in-worktype').addEventListener('change', () => { onWorkTypeInput(); markStale(); suggestBidders(); });
  $('#in-biddate').addEventListener('change', () => { markStale(); classifyAll(); });
  $('#in-contingency').addEventListener('change', e => {
    S.ws.contingency = Number(e.target.value);
    S.ws.contTouched = true;
    if (S.result) afterInput(renderWsTotalsNow);
  });
  $('#in-bidders').addEventListener('input', () => {
    const input = $('#in-bidders');
    S.bidders.mode = input.value.trim() || input.validity.badInput ? 'user' : 'auto';
    renderBiddersHint();
    renderDiscountPreview();
    markStale();
    refreshEstimateButton();
  });
  $('#btn-bidders-reset').addEventListener('click', () => {
    S.bidders.mode = 'auto';
    if (S.bidders.suggestion) $('#in-bidders').value = S.bidders.suggestion.n;
    renderBiddersHint();
    renderDiscountPreview();
    markStale();
    refreshEstimateButton();
  });
  $('#btn-estimate').addEventListener('click', () => withBusy($('#btn-estimate'), runEstimate));
  $('#btn-reestimate').addEventListener('click', () => withBusy($('#btn-reestimate'), runEstimate));
}

function syncProjectContingency() {
  const scheduled = S.lines.some(l => l.include && isContingencyLine(l));
  const input = $('#in-contingency');
  const pct = S.ws.contTouched ? S.ws.contingency : (scheduled ? 0 : DEFAULT_CONTINGENCY);
  if (!S.result) S.ws.contingency = pct;
  if (!Array.from(input.options).some(option => Number(option.value) === pct)) {
    input.add(new Option(pct + '%', String(pct)));
  }
  input.value = String(pct);
  $('#contingency-label').textContent = scheduled ? 'Additional construction contingency' : 'Construction contingency';
  $('#contingency-note').textContent = scheduled
    ? 'The takeoff already includes a contingency. This percentage adds to it.'
    : 'Added to the worksheet subtotal.';
}

/* ---------------------------------------- owner / work type: type-ahead */

const OWNER_OTHER = 'Other — not in the list';
const WT_OTHER = 'Other / not listed';

function normName(x) { return String(x || '').toLowerCase().replace(/[^a-z0-9]+/g, ''); }

// Dice similarity on letter pairs, for "Did you mean ...?"
function similarity(a, b) {
  a = normName(a); b = normName(b);
  if (!a || !b) return 0;
  if (a === b) return 1;
  const pairs = s => { const out = []; for (let i = 0; i < s.length - 1; i++) out.push(s.slice(i, i + 2)); return out; };
  const pa = pairs(a), pb = pairs(b);
  if (!pa.length || !pb.length) return 0;
  let hit = 0;
  const pool = pb.slice();
  pa.forEach(p => { const k = pool.indexOf(p); if (k >= 0) { hit++; pool.splice(k, 1); } });
  return 2 * hit / (pa.length + pb.length);
}

// {id, text, known, suggestion} for a typed / picked value of a list
function resolveChoice(value, list) {
  const v = String(value || '').trim();
  if (!v) return { id: '', text: '', known: false, suggestion: null };
  const n = normName(v);
  const hit = list.find(e => normName(e.label) === n || normName(e.id) === n
    || (e.ids || []).some(i => normName(i) === n));
  if (hit) return { id: hit.id, text: hit.label, known: true, suggestion: null };
  let best = null, bs = 0;
  list.forEach(e => {
    const sc = Math.max(similarity(v, e.label), normName(e.label).startsWith(n) && n.length >= 3 ? 0.9 : 0);
    if (sc > bs) { bs = sc; best = e; }
  });
  return { id: '', text: v, known: false, suggestion: bs >= 0.6 ? best : null };
}

function ownerList() { return (S.options || {}).owners || []; }
function workTypeList() { return (S.options || {}).work_types || []; }

function renderChoiceNote(input, note, list, other, defaultText, unknownText) {
  const r = resolveChoice(input.value, list);
  // Unchanged value and list: leave the note alone. The change event that
  // fires when the field loses focus -- e.g. on the press of "Did you mean
  // ...?" itself -- used to rebuild the note and swallow that click.
  const key = list.length + '\u0001' + input.value;
  if (note.dataset.key === key) return r;
  note.dataset.key = key;
  note.innerHTML = '';
  if (!input.value.trim()) { note.textContent = defaultText; return r; }
  if (r.known) {
    const e = list.find(x => x.id === r.id);
    note.textContent = e ? e.label + ': ' + e.lettings + ' past job' + (e.lettings === 1 ? '' : 's')
      + ' in the price history' + ((e.ids || []).length > 1 ? ' (' + e.ids.length + ' sources merged)' : '') + '.'
      : '';
    return r;
  }
  note.appendChild(el('span', { class: 'warnnote', text: unknownText }));
  if (r.suggestion) {
    note.appendChild(document.createTextNode(' '));
    note.appendChild(el('button', { class: 'btn ghost sm', type: 'button',
      text: 'Did you mean ' + r.suggestion.label + '?',
      onclick: () => { input.value = r.suggestion.label; input.dispatchEvent(new Event('change')); } }));
  }
  return r;
}

function onOwnerInput() {
  const inp = $('#in-owner');
  if (inp.value === OWNER_OTHER) { inp.value = ''; inp.placeholder = 'type the owner’s name'; inp.focus(); }
  renderChoiceNote(inp, $('#owner-note'), ownerList(), OWNER_OTHER,
    'Choose from the list or type an owner.',
    'Not in the price history.');
}

function onWorkTypeInput() {
  const inp = $('#in-worktype');
  if (inp.value === WT_OTHER) { inp.value = ''; inp.placeholder = 'type the work type'; inp.focus(); }
  renderChoiceNote(inp, $('#worktype-note'), workTypeList(), WT_OTHER,
    'Choose from the list or type a work type.',
    'Not in the price history — the suggested bidder count uses the size only.');
}

function fillLists() {
  const fill = (dl, rows, other) => {
    dl.innerHTML = '';
    rows.forEach(r => dl.appendChild(el('option', { value: r.label,
      label: r.lettings + ' past job' + (r.lettings === 1 ? '' : 's') + ' on record' })));
    dl.appendChild(el('option', { value: other }));
  };
  fill($('#owner-list'), ownerList(), OWNER_OTHER);
  fill($('#worktype-list'), workTypeList(), WT_OTHER);
  onOwnerInput();
  onWorkTypeInput();
}

function biddersValue() {
  const v = Number($('#in-bidders').value);
  return Number.isInteger(v) && v >= 1 && v <= 60 ? v : null;
}

const BIDDERS_HINT = 'Enter a whole number of bidders from 1 to 60, or clear the field to use the suggestion.';
function invalidBidders() { return S.bidders.mode === 'user' && biddersValue() === null; }

function renderDiscountPreview() {
  const box = $('#discount-preview');
  box.innerHTML = '';
  const rows = (S.options || {}).discount || [];
  const n = biddersValue();
  if (!rows.length || !n) return;
  let kind = 'ok', msg;
  if (n <= 1) {
    kind = 'caution';
    msg = 'One bid is not a competition: no discount is applied (f = 1.00).';
  } else {
    const row = rows.reduce((a, b) => Math.abs(b.n_bidders - n) < Math.abs(a.n_bidders - n) ? b : a);
    const low = 'the low bid is typically ' + row.f.toFixed(2) + ' × the median bid (' + row.lettings + ' past jobs';
    if (n > row.n_bidders) {
      // round 18: more bidders than any past job is priced off the top count
      kind = 'caution';
      msg = 'More bidders than any past job in the table: priced as ' + row.n_bidders + ' bidders, where ' + low + ').';
    } else {
      msg = 'With ' + n + ' bidders ' + low
        + (row.n_bidders !== n ? ' with ' + row.n_bidders + ' bidders, the nearest count' : '') + ').';
    }
  }
  box.appendChild(el('div', { class: 'disc ' + kind, text: msg }));
}

const suggestBidders = debounce(async () => {
  if (!S.options || !S.lines.some(l => l.include && l.description)) return;
  const req = estimateRequest('auto');
  if (!req.items.length) return;       // every line still needs a quantity
  try {
    const sug = await postJSON('/api/bidders/suggest', req);
    S.bidders.suggestion = sug;
    if (S.bidders.mode === 'auto') $('#in-bidders').value = sug.n;
  } catch (e) {
    S.bidders.suggestion = null;
  }
  renderBiddersHint();
  renderDiscountPreview();
  refreshEstimateButton();
}, 450);

function renderBiddersHint() {
  const h = $('#bidders-hint');
  const s = S.bidders.suggestion;
  $('#btn-bidders-reset').hidden = !(S.bidders.mode === 'user' && s);
  $('#in-bidders').setAttribute('aria-invalid', String(invalidBidders()));
  if (invalidBidders()) {
    h.textContent = BIDDERS_HINT;
    return;
  }
  if (!s) {
    h.textContent = 'Prefilled from earlier jobs once the takeoff is read. Edit it if you know better.';
    return;
  }
  const src = s.cell === 'default' ? 'too few similar earlier jobs, so the usual 4'
    : 'the typical number on ' + s.history_lettings + ' earlier ' + s.cell_label + ', bid before ' + s.before;
  h.innerHTML = '';
  h.appendChild(el('span', { text: (S.bidders.mode === 'user' ? 'You entered '
    + biddersValue() + '. The suggestion is ' + s.n + ': ' : 'Suggested ' + s.n + ': ')
    + src + '. ' }));
  h.appendChild(el('span', { class: 'help', text: '?', title: 'The median bidder count of earlier '
    + 'city lettings of the same work type and size class (this schedule’s own model total, '
    + short$(s.size_total) + ' → ' + s.size_class + '); with fewer than 10 of them, of the same '
    + 'size class, then of all; else 4. ' + (s.note || '') }));
}

function pricingInputKind(l) {
  if (isMobilizationLine(l)) return 'mobilization';
  if (isContingencyLine(l)) return 'contingency';
  if (needsAssumedTotal(l)) return 'assumption';
  if (l.cls?.owner_set_like || l.amount > 0 || l.amount_pct > 0) return 'owner';
  return null;
}

// Use the takeoff order so the engineer can finish the inputs in one pass.
function renderPricingInputs() {
  const rows = [];
  for (const l of S.lines) {
    if (!l.include) continue;
    const kind = pricingInputKind(l);
    if (!kind) continue;
    const unit = l.cls?.bid_form_unit || l.unit || l.cls?.unit || '';
    const quantity = l.quantity > 0 ? [qtyFmt(l.quantity), unit].filter(Boolean).join(' ') : '';
    let detail, control;
    if (kind === 'mobilization') {
      detail = 'Mobilization percentage';
      control = mobilizationControl(l);
    } else if (kind === 'contingency') {
      detail = 'Owner-set contingency';
      control = contingencyControl(l);
    } else if (kind === 'owner') {
      detail = 'Your price · owner-set amount or percentage' + (l.amount_src === 'file' ? ' from the bid form' : '');
      control = ownerPricingInput(l);
    } else {
      detail = 'Your price · ' + (yourPriceReason(l) || 'line total') + ' · line total ($)';
      control = takeoffPriceInput(l);
    }
    rows.push(el('div', { class: 'pricing-row', 'data-pricing-row': l.row_id }, [
      el('div', {}, [
        el('div', { class: 'item-name', text: rowName(l) }),
        el('div', { class: 'dim', text: [detail, quantity].filter(Boolean).join(' · ') }),
      ]),
      control,
    ]));
  }
  $('#pricing-rows').replaceChildren(...rows);
  $('#pricing-inputs').hidden = !rows.length;
}

function ownerPricingInput(l) {
  return el('input', {
    type: 'text', class: 'num', placeholder: 'Amount $ or %',
    'data-col': 'amount', 'data-fk': focusKey('o', l.row_id, 'amount'),
    'aria-label': 'Owner-set amount or percentage for ' + rowName(l),
    required: requiresTakeoffPrice(l), 'aria-invalid': String(missingTakeoffPrice(l)),
    value: amountCellText(l),
    oninput: e => {
      updateOwnerAmount(l, e.target.value);
      e.target.setAttribute('aria-invalid', String(missingTakeoffPrice(l)));
    },
    onchange: e => {
      updateOwnerAmount(l, e.target.value);
      e.target.value = amountCellText(l);
      afterInput(renderGrid); suggestBidders();
      afterInput(() => renderTopAlerts(S.result));
    },
  });
}

function estimateRequest(n) {
  const ow = resolveChoice($('#in-owner').value, ownerList());
  const wt = resolveChoice($('#in-worktype').value, workTypeList());
  return {
    owner: ow.id, owner_text: ow.known ? '' : ow.text,
    work_type: wt.id, work_type_text: wt.known ? '' : wt.text,
    bid_date: bidDate(),
    n_bidders: n,
    // a line given as a share of the rest (isContingencyLine) with no unit
    // or quantity goes as the bid form writes one: 1 LS
    items: S.lines.filter(l => l.include && !missingQuantity(l)).map(l => {
      const mobilization = mobilizationPercent(l);
      const share = isContingencyLine(l) || mobilization !== null;
      return {
        row_id: l.row_id, item_no: l.item_no, description: l.description,
        unit: share && !String(l.unit || '').trim() ? 'LS' : l.unit,
        quantity: share && !(l.quantity > 0) ? 1 : l.quantity,
        amount: l.amount,
        mobilization_pct: mobilization,
        amount_pct: l.amount > 0 ? null : (l.amount_pct > 0 ? l.amount_pct : null),
      };
    }),
  };
}

function leftOutText(ls) {
  return ls.length + ' line' + (ls.length === 1 ? ' has' : 's have') + ' no quantity and '
    + (ls.length === 1 ? 'is' : 'are') + ' left out of the estimate until you fill '
    + (ls.length === 1 ? 'it' : 'them') + ' in: '
    + ls.map(l => ((l.item_no ? l.item_no + ' ' : '') + l.description).trim()).join('; ') + '.';
}

function takeoffPriceHint(inc) {
  const items = rows => rows.map(l => l.item_no || l.description || l.row_id).join(', ');
  if (inc.some(l => l.classificationFailed)) return 'An item could not be checked. Edit the affected item or read the takeoff again.';
  if (inc.some(l => l.description.trim() && (!l.cls || l.classifying))) return 'Checking the items…';
  if (matching()) return matchProgress();
  const missing = inc.filter(missingTakeoffPrice);
  if (missing.length) return 'Enter your price under Pricing inputs for ' + (missing.length === 1 ? 'item ' : 'items ')
    + items(missing) + '. The model does not price ' + (missing.length === 1 ? 'it' : 'them')
    + ' (' + YOUR_PRICE_KINDS + ').';
  const noQty = inc.filter(l => needsAssumedTotal(l) && missingQuantity(l));
  return noQty.length ? 'Enter a quantity for ' + items(noQty) + ' to use the assumed line total.' : '';
}

function refreshEstimateButton() {
  const inc = S.lines.filter(l => l.include);
  const out = inc.filter(missingQuantity);
  const priceHint = takeoffPriceHint(inc);
  const problem = !(S.status?.ready && S.options) ? 'Waiting for the estimator to load…'
    : invalidBidders() ? BIDDERS_HINT : !inc.length ? 'Read a takeoff first.'
    : priceHint || (out.length === inc.length ? 'Every line still needs a quantity.' : '');
  for (const id of ['#btn-estimate', '#btn-reestimate']) $(id).disabled = !!problem || estimateInProgress;
  $('#estimate-hint').textContent = problem || (out.length ? leftOutText(out) : '');
  renderMatchNote();
  $('#takeoff-price-hint').textContent = priceHint;
  $('#takeoff-price-hint').hidden = !priceHint;
  $('#reestimate-hint').textContent = priceHint;
}

function markStale() {
  if (!S.result) return;
  S.stale = true;
  $('#stale-banner').hidden = false;
}

// The server keeps DeepSeek's answers for this opening only and forgets them
// when it restarts or after a day without a request. Before an estimate the
// page asks whether its lines are still matched; where the server has started
// to match them again, the estimate waits for that. False: it waits.
async function stillMatched() {
  const lines = S.lines.filter(l => l.include && !l.classifying && l.cls && l.cls.same_item);
  if (!lines.length) return true;
  let r;
  try { r = await postJSON('/api/match', { lines: lines.map(linePayload), bid_date: bidDate() }); }
  catch (e) { return true; }               // the estimate says which lines it could not price
  if (r.state !== 'reading') return true;
  const byId = new Map(lines.map(l => [l.row_id, l]));
  for (const { row_id, ...found } of r.lines) if (byId.has(row_id)) Object.assign(byId.get(row_id).cls, found);
  matchTakeoff();
  toast('The lines are being matched with earlier bids again. Click Estimate when that is done.', 'info', 9000);
  return false;
}

/* ================================================================= RESULTS */

let estimateInProgress = false;

async function runEstimate() {
  const priceHint = takeoffPriceHint(S.lines.filter(l => l.include));
  if (priceHint || invalidBidders()) {
    toast(priceHint || BIDDERS_HINT, 'err', 9000);
    return;
  }
  if (S.parse && S.parse.mock) {
    toast('These line items are mock OCR output and will not be priced.', 'err', 9000);
    return;
  }
  const req = estimateRequest(S.bidders.mode === 'user' && biddersValue() ? biddersValue() : 'auto');
  if (estimateInProgress) return;
  const activeLines = S.lines;
  const assumptions = () => JSON.stringify(S.lines.filter(l => l.include && needsAssumedTotal(l))
    .map(l => [l.row_id, l.assumed_total]));
  const submittedAssumptions = assumptions();
  estimateInProgress = true;
  refreshEstimateButton();
  let r;
  try {
    if (!(await stillMatched())) return;
    r = await postJSON('/api/estimate', req);
  } finally { estimateInProgress = false; refreshEstimateButton(); }
  const currentReq = estimateRequest(S.bidders.mode === 'user' && biddersValue() ? biddersValue() : 'auto');
  if (S.lines !== activeLines || takeoffPriceHint(S.lines.filter(l => l.include)) || submittedAssumptions !== assumptions()
      || JSON.stringify(currentReq) !== JSON.stringify(req)) {
    markStale();
    toast('Inputs changed while estimating. Click Estimate again to use the latest items.', 'err', 9000);
    return;
  }
  const requested = new Map(req.items.map(l => [l.row_id, l]));
  const takeoffById = new Map(S.lines.map(l => [l.row_id, l]));
  const previous = new Map(((S.result || {}).lines || []).map(l => [l.row_id, l]));
  (r.lines || []).forEach(l => {
    l.mobilization_pct = (requested.get(l.row_id) || {}).mobilization_pct || null;
    const takeoff = takeoffById.get(l.row_id);
    const assumed = takeoff && needsAssumedTotal(takeoff) ? Number(takeoff.assumed_total) : 0;
    let w = S.ws.lines[l.row_id];
    if (l.mobilization_pct || w?.mobilization_pct) {
      if (!w) w = S.ws.lines[l.row_id] = { note: '' };
      if (w.mobilization_pct !== l.mobilization_pct && (l.mobilization_pct || w.src === 'mobilization_pct')) {
        Object.assign(w, { src: '', src_label: '', src_date: '', your_unit: null, your_amount: null,
          raw: null, history_price: null, pickedHistory: false });
      }
      w.mobilization_pct = l.mobilization_pct;
    }
    const fromTakeoff = w?.src === 'you' && w.src_label === 'Takeoff assumption';
    if (Number.isFinite(assumed) && assumed > 0 && l.quantity > 0) {
      if (!w) w = S.ws.lines[l.row_id] = { note: '' };
      // Keep a worksheet override on repeat estimates. A new takeoff total
      // supersedes it. An inherited total follows changes to the quantity.
      if (w.assumed_total !== assumed || fromTakeoff) {
        useTakeoffAssumption(w, assumed, l.quantity);
      }
      w.assumed_total = assumed;
    } else if (w) {
      delete w.assumed_total;
      if (fromTakeoff) {
        Object.assign(w, { src: '', src_label: '', your_unit: null, your_amount: null });
      }
    }
    const old = previous.get(l.row_id);
    const oldAutomatic = w?.src === 'model' || (w?.src === 'history' && !w.pickedHistory);
    if (w && engineerInput(l) && !engineerInput(old) && oldAutomatic) {
      w.src = ''; w.src_label = ''; w.your_unit = null; w.your_amount = null; w.raw = null; w.src_date = '';
    }
  });
  S.result = r;
  S.resultReq = req;
  if (!S.ws.contTouched) S.ws.contingency = contingencyLines(r).length ? 0 : DEFAULT_CONTINGENCY;
  S.leftOut = S.lines.filter(l => l.include && missingQuantity(l));
  S.ws.refs = S.ws.similar = null;
  S.ws.refsReq = null;
  S.ws.refsError = '';
  if (worksheetBasis() === 'history') Object.values(S.ws.lines).forEach(w => {
    if (w.src === 'history' && !w.pickedHistory) {
      w.your_unit = null; w.raw = null; w.history_price = null; w.src_label = ''; w.src_date = '';
    }
  });
  S.stale = false;
  $('#stale-banner').hidden = true;
  if (S.bidders.mode === 'auto') {
    $('#in-bidders').value = r.competition.n_bidders;
    if (r.competition.suggestion) S.bidders.suggestion = r.competition.suggestion;
    renderBiddersHint();
    renderDiscountPreview();
  }
  renderResult();
  showRowHint();
  $('#sec-results').hidden = false;
  $('#sec-export').hidden = false;
  $('#jump-results').classList.remove('off');
  $('#jump-export').classList.remove('off');
  document.getElementById('sec-results').scrollIntoView({ behavior: 'smooth' });
}

function clearResult() {
  S.result = null;
  S.resultReq = null;
  S.stale = false;
  $('#sec-results').hidden = true;
  $('#sec-export').hidden = true;
  $('#stale-banner').hidden = true;
  $('#jump-results').classList.add('off');
  $('#jump-export').classList.add('off');
}

// A result line the model leaves to you (one category with the takeoff's
// yourPriceReason).
function yourPriceResult(l) { return !!l && l.status === 'unpriced'; }

// Your total for a line the model does not price. The worksheet takes it.
function takeoffPriceInput(l) {
  const given = () => l.assumed_total > 0;
  const edit = input => {
    const v = parseNum(input.value);
    const cents = v > 0 ? Math.round(v * 100) / 100 : null;
    l.assumed_total = cents > 0 ? cents : null;
    markStale();
    input.setAttribute('aria-invalid', String(l.include && !given()));
    refreshEstimateButton();
  };
  return el('input', {
    type: 'text', inputmode: 'decimal', required: l.include,
    class: 'num',
    'aria-invalid': String(l.include && !given()), 'aria-label': 'Line total for ' + rowName(l),
    value: given() ? qtyFmt(l.assumed_total) : '', 'data-col': 'assumption',
    'data-fk': focusKey('a', l.row_id),
    placeholder: 'Required $', title: 'Enter a positive dollar amount for the full quantity. A quote or your own assumption is enough.',
    oninput: e => edit(e.target),
    onchange: e => {
      edit(e.target);
      if (given()) e.target.value = qtyFmt(l.assumed_total);
      afterInput(renderGrid);
    },
  });
}

// the parts of the result that speak of lines without a price, again (a
// worksheet price of yours can settle one)
function renderReminders() {
  const r = S.result;
  if (!r) return;
  renderTopAlerts(r);
  renderWarnings(r);
}

function renderResult() {
  const r = S.result;
  if (!r) return;
  const i = r.inputs;
  $('#result-sub').textContent = [i.owner_label, i.work_type_label, 'bid ' + (i.bid_date || 'date not given'),
    i.n_bidders + ' bidders (' + (i.bidders_source === 'rule N1' ? 'suggested' : 'yours') + ')',
    // a past bid date: priced from the bids before it only (owner, 2026-11-29)
    r.as_of ? 'prices from bids before ' + r.as_of : ''].filter(Boolean).join(' · ');
  renderHeadline(r);
  renderWarnings(r);
  renderLines(r);
  renderSimilar();
  renderCompetition(r);
}

// The alerts above the estimate follow what has been filled in since (user,
// 2026-11-21: "I filled the amount in and it is still there"): an owner-set
// allowance given its amount leaves the red alert at once, and a short note
// asks for Re-estimate to put it into P50 and P70.
function renderTopAlerts(r, box) {
  box = box || $('#r-top-alerts');
  if (!box || !r) return;
  box.innerHTML = '';
  const byId = new Map(S.lines.map(l => [l.row_id, l]));
  const given = x => { const l = byId.get(x.row_id); return !!(l && (l.amount > 0 || l.amount_pct > 0)); };
  (r.alerts || []).filter(a => a.placement === 'above_headline').forEach(a => {
    if (a.code === 'allowance_missing') {
      const miss = (r.lines || []).filter(x => x.amount_missing);
      const still = miss.filter(x => !given(x));
      if (miss.length && !still.length) {
        box.appendChild(notice('info', null, 'Allowance amount' + (miss.length === 1 ? '' : 's')
          + ' entered. Press Re-estimate to add ' + (miss.length === 1 ? 'it' : 'them') + ' to P50 and P70.'));
        return;
      }
      if (still.length < miss.length) {
        a = Object.assign({}, a, { more: 0,
          title: still.length + ' owner-set allowance' + (still.length === 1 ? ' has' : 's have')
            + ' no amount, so the totals are too low.',
          items: still.map(x => rowName(byId.get(x.row_id) || x)) });
      }
    }
    box.appendChild(a.level === 'info' ? notice('info', null, a.text) : ackNotice(a));
  });
  // a worksheet line whose allowance now has its amount loses its red mark too
  document.querySelectorAll('#result-body tr.st-amount-missing').forEach(tr => {
    const x = (r.lines || []).find(y => y.row_id === tr.dataset.line);
    if (x && given(x)) tr.classList.remove('st-amount-missing');
  });
}

function renderHeadline(r) {
  const host = $('#r-headline');
  host.innerHTML = '';
  const top = el('div', { id: 'r-top-alerts' });
  host.appendChild(top);
  renderTopAlerts(r, top);
  const h = r.headline;
  if (!isNum(h.p50)) host.appendChild(notice('severe', 'Model estimate unavailable',
    'The estimator could not price this schedule; see the warnings below.'));
  const modelButton = basis => el('button', {
    type: 'button', class: 'bigcard', 'data-basis': basis, 'data-fk': focusKey('basis', basis),
    'aria-pressed': String(isNum(h[basis]) && worksheetBasis() === basis), disabled: !isNum(h[basis]),
    text: basisLabel(basis),
    onclick: () => setBasis(basis),
  });
  host.appendChild(el('div', { class: 'basis-instruction', id: 'worksheet-model-label', text: 'Model for worksheet unit prices' }));
  host.appendChild(el('div', { class: 'headline', role: 'group', 'aria-labelledby': 'worksheet-model-label' }, [
    modelButton('p50'),
    modelButton('p70'),
  ]));
  if (isNum(h.p50) && !isNum(h.p70)) host.appendChild(notice('caution', 'P70 unavailable',
    'P50 is available for automatic worksheet prices.'));
}

// Alerts are decided on the result's keys by the server; the estimator's own
// warnings follow verbatim as notes (their wording is never parsed here).
function renderWarnings(r) {
  const host = $('#r-warnings');
  host.innerHTML = '';
  const lo = S.leftOut || [];
  if (lo.length) host.appendChild(ackNotice({ level: 'caution', code: 'left_out',
    title: lo.length + ' line' + (lo.length === 1 ? ' has' : 's have') + ' no quantity and '
      + (lo.length === 1 ? 'is' : 'are') + ' left out of the estimate.',
    action: 'Fill in a quantity in the takeoff.', items: lo.map(rowName) }));
  // the "your price" alert names only the lines still without your price
  const open = ((r && r.lines) || []).filter(l => yourPriceResult(l) && wsAmount(l, wsLine(l)) === null);
  (r.alerts || []).filter(a => a.placement !== 'above_headline')
    .filter(a => a.code !== 'your_price' || open.length)
    .forEach(a => {
      if (a.code === 'your_price') {
        a = Object.assign({}, a, { more: 0,
          title: open.length + ' line' + (open.length === 1 ? ' still needs' : 's still need')
            + ' your price: the model does not price ' + (open.length === 1 ? 'it.' : 'them.'),
          items: open.map(l => String(l.description || l.item_no || '')) });
      }
      host.appendChild(a.level === 'info' ? notice('info', null, a.text) : ackNotice(a));
    });
  const ws = r.warnings || [];
  if (!ws.length) return;
  host.appendChild(el('details', { class: 'fold warnfold' }, [
    el('summary', { text: 'Calculation notes (' + ws.length + ')' }),
    el('ul', { class: 'warnlist' }, ws.map(w => el('li', { text: w }))),
  ]));
}

function accBadge(a) {
  if (!a) return el('span', { class: 'dim', text: '—' });
  return el('span', { class: 'acc ' + a.tier, title: a.tooltip || '',
    text: a.text.charAt(0).toUpperCase() + a.text.slice(1) });
}

/* ------------------------------------------------------ the OPCC worksheet */

// New worksheets start at P70. Keep the meaning of older saved bases.
function worksheetBasis() {
  if (['p50', 'p80', 'history'].includes(S.ws.basis)) return S.ws.basis;
  const h = S.result?.headline;
  return h && !isNum(h.p70) && isNum(h.p50) ? 'p50' : 'p70';
}
function basisMultiplier(basis) {
  if (basis === 'history') return null;
  if (basis === 'p50') return 1;
  const h = (S.result && S.result.headline) || {};
  const multiplier = h[basis + '_multiplier'];
  if (isNum(multiplier) && multiplier > 0) return Number(multiplier);
  return isNum(h.p50) && h.p50 > 0 && isNum(h[basis]) && h[basis] > 0
    ? h[basis] / h.p50 : null;
}
function wsMult() { return basisMultiplier(worksheetBasis()); }
function basisLabel(basis = worksheetBasis()) { return basis === 'history' ? HISTORY_NAME : basis.toUpperCase(); }
function modelBasis() { return worksheetBasis() === 'history' ? 'p70' : worksheetBasis(); }
function modelLabel() { return modelBasis().toUpperCase(); }
function modelUnit(l, basis = modelBasis()) {
  if (!isNum(((S.result || {}).headline || {})[basis])) return null;
  const multiplier = basisMultiplier(basis);
  return l && isNum(l.unit_price_p50) && isNum(multiplier) ? l.unit_price_p50 * multiplier : null;
}
// A price from past bids beside the two models: the line's own price before
// the competition among bidders, from every earlier bid of the same item.
const HISTORY_NAME = 'Same-item price';
function historyPrice(l) { return (wsRefs(l) || {}).history_price || null; }
function availableHistory(hp) {
  return !!hp && hp.status === 'available' && isNum(hp.unit_price) && hp.unit_price > 0;
}
function projectCount(n) { return n + ' earlier project' + (n === 1 ? '' : 's'); }
function recentUnit(l) {
  const hp = historyPrice(l);
  return availableHistory(hp) && !engineerInput(l) && !shareOrContingency(l)
    && l.status !== 'owner_set' ? Number(hp.unit_price) : null;
}
function historyRate(value, raw = false) {
  return isNum(value) ? '$' + Number(value).toLocaleString('en-US', {
    minimumFractionDigits: 2, maximumFractionDigits: raw ? 8 : 2,
  }) : '—';
}
function historySource(hp) {
  return HISTORY_NAME + ' from ' + projectCount(hp.n_projects) + ', at this bid’s year and quantity';
}
function historyDate(hp) { return ((hp && hp.references) || []).map(r => r.date).filter(Boolean).sort().join('; '); }
function historyReason(l) {
  if (engineerInput(l)) return ENGINEER_INPUT;
  if (S.ws.refsError) return 'Earlier bids unavailable; enter your unit price.';
  if (!S.ws.refs) return 'Loading earlier bids';
  const hp = historyPrice(l);
  return (hp && hp.reason) || 'No earlier bid of this item; enter your unit price.';
}
function historySummary(hp) { return hp && hp.n_projects ? projectCount(hp.n_projects) + ' of the same item' : ''; }
function referenceRange(l) {
  const x = wsRefs(l), word = text => el('span', { class: 'dim', text });
  return el('td', { class: 'num money ref-range', title: 'The middle bids of the earlier projects for the same item, '
    + 'at this bid’s year and quantity. Open this line to see the projects.' },
    !S.ws.refs ? word(S.ws.refsError ? 'Unavailable' : 'Loading') : !x || !x.range ? word('—')
      : [el('div', { text: historyRate(x.range.low) + ' – ' + historyRate(x.range.high) }),
        el('div', { class: 'dim', text: projectCount(x.n_refs) })]);
}
function setBasis(b) {
  if (!S.result || !['p50', 'p70'].includes(b) || S.ws.basis === b) return;
  if (!isNum((S.result.headline || {})[b])) {
    toast(basisLabel(b) + ' is not available for this estimate. Re-estimate before choosing it.', 'err');
    return;
  }
  for (const w of Object.values(S.ws.lines)) {
    if (w.src === 'history' && !w.pickedHistory) {
      Object.assign(w, { src: '', src_label: '', src_date: '', raw: null, your_unit: null, history_price: null });
    } else if (w.src === 'model_p80') {
      w.src = 'model';                 // P80 is no longer a worksheet choice
    }
    // a line pinned to a model (model_p50, model_p70) keeps it: the user
    // chose that model for that line
  }
  S.ws.basis = b;
  for (const card of document.querySelectorAll('#r-headline [data-basis]')) {
    card.setAttribute('aria-pressed', String(card.dataset.basis === b));
  }
  afterInput(renderWsNow);
}

function useTakeoffAssumption(w, total, quantity) {
  Object.assign(w, { src: 'you', src_label: 'Takeoff assumption', src_date: '',
    your_unit: total / quantity, your_amount: null, raw: null, history_price: null, pickedHistory: false });
}

// Your unit price, amount and note belong only to the worksheet.
function wsLine(l) {
  let w = S.ws.lines[l.row_id];
  if (!w) {
    w = S.ws.lines[l.row_id] = { your_unit: null, src: '', src_label: '', note: '', your_amount: null };
  }
  // an amount that came from the line itself goes when its source goes: an
  // owner-set amount removed (it used to stay in Your OPCC, with the price
  // field locked)
  if (w.src === 'owner-set' && l.status !== 'owner_set') {
    w.src = ''; w.src_label = ''; w.your_amount = null; w.your_unit = null;
  }
  if (l.status === 'owner_set') {
    const sh = l.amount_from_pct;
    w.src = 'owner-set'; w.your_unit = null;
    w.src_label = sh ? sh.pct + '% of the subtotal' : 'owner-set amount';
    w.your_amount = sh ? null : l.fixed_amount;
  } else if (l.mobilization_pct && (!w.src || w.src === 'mobilization_pct')) {
    const base = wsSubtotal({ excludeMobilization: true });
    w.src = 'mobilization_pct'; w.raw = null;
    w.src_label = l.mobilization_pct + '% of ' + (base === null ? 'other construction items'
      : money(base, 2) + ' in other construction items');
    w.your_amount = base === null ? null : base * l.mobilization_pct / 100;
    w.your_unit = w.your_amount !== null && l.quantity > 0 ? w.your_amount / l.quantity : null;
  } else if (!w.src && w.assumed_total > 0 && l.quantity > 0) {
    useTakeoffAssumption(w, w.assumed_total, l.quantity);
  } else if (!w.src && engineerInput(l)) {
    // the engineer sets it: no default price of yours (the model's price
    // stays a quick pick)
    w.your_unit = null; w.raw = null; w.src_label = ENGINEER_INPUT;
  } else if (w.src === 'model_p50' || w.src === 'model_p70') {
    // pinned to one model: that model's price on the current estimate
    const basis = w.src.slice(6);
    w.raw = l.status === 'priced' ? modelUnit(l, basis) : null;
    if (isNum(w.raw)) {
      w.src_label = basis.toUpperCase() + ' model unit price for this project: ' + historyRate(w.raw);
    } else {
      w.src = ''; w.src_label = ''; w.your_unit = null;
    }
  } else if (worksheetBasis() === 'history' && (!w.src || (w.src === 'history' && !w.pickedHistory))) {
    const hp = historyPrice(l);
    if (isNum(recentUnit(l))) {
      w.src = 'history'; w.raw = Number(hp.unit_price); w.history_price = hp;
      w.src_label = historySource(hp); w.src_date = historyDate(hp);
    } else {
      w.your_unit = null; w.raw = null; w.history_price = null;
      w.src_label = historyReason(l); w.src_date = '';
    }
  } else if (worksheetBasis() !== 'history' && (!w.src || w.src === 'model')) {
    w.raw = l.status === 'priced' ? modelUnit(l) : null;
    w.src = isNum(w.raw) ? 'model' : '';
    w.src_label = w.src ? 'Model ' + modelLabel() + ' price' : '';
    if (!w.src) w.your_unit = null;
  }
  // a price taken from the model or a quick pick follows the rounding
  // setting (a printed cap is never rounded past the cap); a price you
  // typed is never rounded
  if (isNum(w.raw) && !['', 'you', 'owner-set'].includes(w.src)) {
    w.your_unit = w.src === 'history' && S.ws.round === 'off'
      ? Math.round((Number(w.raw) + Number.EPSILON) * 100) / 100
      : nicePrice(w.raw, w.src === 'cap' ? (S.ws.round === 'off' ? 'off'
          : S.ws.round === 'tenth' ? 'tenth-down' : 'down') : S.ws.round);
  }
  return w;
}

// "Nice" prices for the OPCC (user's team, 2026-11-21: reviewers read $50
// at a glance and stumble on $48): no cents and no stray units digit, in a
// step that grows with the price -- $0.50 under $10, $5 to $100, $10 to
// $1,000, $100 to $10,000, $500 to $100,000, then $1,000. Mode 'nearest',
// 'up', 'down' or 'off'. Since 2026-12-01 the default is 'tenth' (the owner:
// no rounding up, keep one decimal): the nearest $0.10 (cents under $1);
// 'tenth-down' keeps a capped price under its cap.
function niceStep(v) {
  const a = Math.abs(v);
  return a < 1 ? 0.05 : a < 10 ? 0.5 : a < 100 ? 5 : a < 1000 ? 10 : a < 10000 ? 100
    : a < 100000 ? 500 : 1000;
}

function nicePrice(v, mode) {
  if (!isNum(v) || !mode || mode === 'off') return isNum(v) ? Number(v) : v;
  // one decimal; under $1 the cents stay (one decimal would turn $0.04 into $0).
  // 'tenth' rounds the cents the page shows ("from $2.15" gives 2.2, half up);
  // 'tenth-down' floors the price itself, so a cap is never exceeded
  if (mode === 'tenth' || mode === 'tenth-down') {
    const f = Math.abs(Number(v)) < 1 ? 100 : 10;
    if (mode === 'tenth-down') return Math.floor(Number(v) * f + 1e-9) / f;
    const c = Math.round((Number(v) + Number.EPSILON) * 100) / 100;
    return f === 100 ? c : Math.round(c * 10 + 1e-9) / 10;
  }
  const st = niceStep(Number(v)), k = Number(v) / st;
  const n = mode === 'nearest' ? Math.round(k) : mode === 'down' ? Math.floor(k + 1e-9) : Math.ceil(k - 1e-9);
  return Math.round(n * st * 100) / 100;
}

function priceText(v) {
  if (!isNum(v)) return '';
  const n = Number(v);
  if (Number.isInteger(n)) return String(n);
  // one decimal shows as one decimal (20.4, not 20.40)
  return Math.abs(n * 10 - Math.round(n * 10)) < 1e-9 ? n.toFixed(1) : n.toFixed(2);
}

// Lines the engineer prices, not the worksheet (user, 2026-11-21): a
// mobilization line (some bid forms have one, some do not; when it is there
// the engineer sets it). No default price of yours.
function engineerInput(l) { return !!l && !!l.mobilization && l.status !== 'owner_set'; }

const ENGINEER_INPUT = 'Engineer input: mobilization, if the job has it';

// Your SUBTOTAL: your amounts for every line except a contingency, which
// sits below it (user, 2026-11-21: "first the subtotal, then the contingency
// below it, then the total"). Owner-set allowances are in it. A contingency
// given as a share is that share of it; the model's amount for that line
// (amount_p50) is the same share of the model's subtotal. worksheet.totals()
// does the same for the export.
function wsSubtotal({ excludeMobilization = false } = {}) {
  let s = 0;
  let priced = false;
  ((S.result || {}).lines || []).forEach(o => {
    if (shareOrContingency(o)) return;
    // Every mobilization uses the same construction base, including when
    // there are other mobilizations with manually entered prices.
    if (excludeMobilization && (o.mobilization_pct || o.mobilization)) return;
    const a = wsAmount(o, wsLine(o));
    if (a !== null) { s += a; priced = true; }
  });
  return excludeMobilization && !priced ? null : s;
}

function wsAmount(l, w) {
  if (l.status === 'owner_set') {
    const sh = l.amount_from_pct;
    if (sh && isNum(sh.pct)) return Number(sh.pct) / 100 * wsSubtotal();
    return isNum(l.fixed_amount) ? Number(l.fixed_amount) : null;
  }
  return isNum(w.your_unit) && isNum(l.quantity) ? w.your_unit * l.quantity : null;
}

function wsRefs(l) { return (S.ws.refs || {})[l.row_id] || null; }

// Keep reference evidence separate from the model's item-accuracy history.
function wsJudgment(l) {
  if (l.mobilization_pct) {
    const w = wsLine(l);
    if (w.src === 'mobilization_pct') return isNum(w.your_unit) ? []
      : ['enter a unit price or price another construction item'];
    if (w.src === 'you' && isNum(w.your_unit)) return [];
  }
  const x = wsRefs(l);
  const history = worksheetBasis() === 'history';
  const why = [];
  if (history && S.ws.refs && !availableHistory(historyPrice(l)) && !engineerInput(l) && l.status !== 'owner_set') {
    why.push('no ' + HISTORY_NAME.toLowerCase());
  }
  // a line the model leaves to you: one flag until your price is in
  const yoursIn = yourPriceResult(l) && wsAmount(l, wsLine(l)) !== null;
  if (yourPriceResult(l) && !yoursIn) why.push('your price needed');
  if (l.amount_missing && !yoursIn) why.push('allowance without an amount');
  if (l.status === 'priced' && !history) {
    if (x && x.n_refs < 3) why.push(x.n_refs + ' reference' + (x.n_refs === 1 ? '' : 's'));
    if (l.accuracy && ['poor', 'none'].includes(l.accuracy.tier)) why.push('weak item accuracy');
  }
  return why;
}

function wsPicks(l) {
  const x = wsRefs(l);
  const yr = (x && x.to_year ? x.to_year + ' $' : 'bid-year $') + ', this quantity';
  const out = [];
  if (l.mobilization_pct) {
    const w = S.ws.lines[l.row_id];
    out.push({ v: 'mobilization_pct', price: null, label: w?.src === 'mobilization_pct'
      ? w.src_label : l.mobilization_pct + '% of other construction items' });
  }
  const hp = historyPrice(l);
  if (availableHistory(hp) && !engineerInput(l)) out.push({ v: 'history', price: hp.unit_price,
    label: historySource(hp), short: HISTORY_NAME + ' · ' + historyRate(hp.unit_price),
    date: historyDate(hp), history_price: hp });
  const tagOf = pk => pk.owner + ' ' + String(pk.date).slice(0, 4) + ' ' + pk.project;
  // the newest reference worded exactly like this line comes first: the
  // most telling price there is (user's team, 2026-11-21)
  const ident = ((x && x.picks) || []).filter(pk => (pk.word_match || 0) >= 0.999
      && isNum(isNum(pk.mean_esc) ? pk.mean_esc : pk.median_esc))
    .sort((a, b) => String(b.date).localeCompare(String(a.date)))[0];
  if (ident) {
    const v = isNum(ident.mean_esc) ? ident.mean_esc : ident.median_esc;
    out.push({ v: 'ident', price: v, date: ident.date, label: 'Newest identical item: ' + ident.project
      + ' (' + ident.date + ') average ' + rate(v) + ' (' + yr + ')',
      short: 'Identical item ' + String(ident.date).slice(0, 7) + ' \u00b7 ' + rate(v),
      note: 'used ' + tagOf(ident) + ' average bid (identical item)' });
  }
  // Both models on every line, whatever the selection above (owner,
  // 2026-11-29: with P70 chosen for the worksheet, a line can still take the
  // P50 model, and the reverse)
  for (const basis of ['p50', 'p70']) {
    const price = modelUnit(l, basis);
    if (!isNum(price)) continue;
    const label = basis.toUpperCase() + ' model';
    out.push({ v: 'model_' + basis, price, label: label + ' unit price for this project: ' + historyRate(price),
      short: label + ' · ' + historyRate(price) });
  }
  if (x && x.range && isNum(x.range.mean)) out.push({ v: 'ref_mean', price: x.range.mean, label: 'Reference average ('
    + x.n_refs + ', ' + yr + ') ' + rate(x.range.mean), note: 'average bid of ' + x.n_refs + ' reference projects',
    short: 'Ref. average (' + x.n_refs + ') \u00b7 ' + rate(x.range.mean) });
  if (x && x.range) out.push({ v: 'ref_median', price: x.range.median, label: 'Reference median ('
    + x.n_refs + ', ' + yr + ') ' + rate(x.range.median), note: 'reference median of ' + x.n_refs + ' projects',
    short: 'Ref. median (' + x.n_refs + ') \u00b7 ' + rate(x.range.median) });
  const capAmt = printedCapAmount(l);
  if (capAmt !== null && isNum(l.quantity) && l.quantity > 0) out.push({ v: 'cap', price: capAmt / l.quantity,
    label: 'Printed cap: ' + l.printed_cap.text + ' of the '
      + (l.printed_cap.basis === 'rest' ? 'rest of the bid' : 'total bid') + ' = ' + money(capAmt),
    note: 'printed cap ' + l.printed_cap.text + '; bidders usually price it at or just under the cap',
    short: 'Printed cap: ' + l.printed_cap.text + ' of the ' + (l.printed_cap.basis === 'rest' ? 'rest of the bid'
      : 'total bid') + ' = ' + money(capAmt) });
  ((x && x.picks) || []).forEach((pk, i) => {
    const tag = tagOf(pk);
    const who = (pk.owner || 'Past job') + ' ' + String(pk.date).slice(0, 7);
    if (isNum(pk.mean_esc)) out.push({ v: 'ref' + i + 'a', price: pk.mean_esc, date: pk.date, label: pk.project
      + ' (' + pk.date + ') average ' + rate(pk.mean_esc) + ' (' + yr + ')', note: 'used ' + tag + ' average bid',
      short: who + ' avg \u00b7 ' + rate(pk.mean_esc) });
    if (isNum(pk.median_esc)) out.push({ v: 'ref' + i + 'm', price: pk.median_esc, date: pk.date, label: pk.project
      + ' (' + pk.date + ') median ' + rate(pk.median_esc) + ' (' + yr + ')', note: 'used ' + tag + ' median bid',
      short: who + ' median \u00b7 ' + rate(pk.median_esc) });
    if (isNum(pk.low_esc)) out.push({ v: 'ref' + i + 'l', price: pk.low_esc, date: pk.date, label: pk.project
      + ' (' + pk.date + ') low ' + rate(pk.low_esc) + ' (' + yr + ')', note: 'used ' + tag + ' low bid',
      short: who + ' low \u00b7 ' + rate(pk.low_esc) });
  });
  return out;
}

function renderLines(r) { renderWorksheet(r); loadWsRefs(); }

function renderWorksheet(r) {
  r = r || S.result;
  if (!r) return;
  const focus = focusState();
  syncWsMeta(r);
  renderWorksheetRows(r);
  restoreFocus(focus);
}

// the worksheet's heading fields show what S.ws holds (a reopened worksheet)
function syncWsMeta(r) {
  const i = (r && r.inputs) || {};
  const set = (sel, v) => { const n = $(sel); if (n && document.activeElement !== n) n.value = v || ''; };
  set('#ws-project', S.ws.name);
  set('#ws-prepared', S.ws.prepared_by);
  set('#ws-projno', S.ws.project_no);
  const p = $('#ws-project');
  if (p) p.placeholder = [i.owner_label, i.work_type_label, i.bid_date].filter(Boolean).join(' ') || 'project name';
  const rs = $('#ws-round');
  if (rs) {
    rs.value = S.ws.round || 'off';
    const off = rs.querySelector('option[value="off"]');
    if (off) off.textContent = worksheetBasis() === 'history' ? 'Cents only' : 'Off (exact)';
  }
}

// Where a line's price came from, for the export's "Unit Cost Source" and
// "Date" columns: the reference projects behind it, as an OPCC writes them.
function wsSource(l, w) {
  const x = wsRefs(l);
  if (l.status === 'owner_set') return [w.src_label || 'owner-set amount', ''];
  if (w.src === 'you') return [w.src_label === 'Takeoff assumption' ? 'Your price (Pricing inputs)' : 'Your price', ''];
  if (w.src === 'history') return [historySource(w.history_price), historyDate(w.history_price)];
  if (!w.src) return [engineerInput(l) || yourPriceResult(l) ? 'Your price needed' : '', ''];
  if (w.src === 'model' || w.src === 'model_p50' || w.src === 'model_p70') {
    const lab = w.src === 'model' ? modelLabel() : w.src.slice(6).toUpperCase();
    if (worksheetBasis() === 'history') return [w.src_label || 'Model ' + lab + ' price', w.src_date || ''];
    const pk = ((x && x.picks) || []).slice(0, 3).map(p => p.owner + ' ' + String(p.date).slice(0, 4) + ' avg '
      + rate(isNum(p.mean_esc) ? p.mean_esc : p.median_esc));
    return ['Model ' + lab + ' price' + (pk.length ? ' \u00b7 ' + pk.join('; ') : ''),
      (x && x.latest && x.latest.date) || ''];
  }
  return [w.src_label || w.src, w.src_date || ''];
}

function renderWorksheetRows(r) {
  const body = $('#result-body');
  body.innerHTML = '';
  (r.lines || []).forEach(l => {
    // a contingency is not an item: it goes below the subtotal, in the
    // table's foot (renderWsTotals)
    if (shareOrContingency(l)) return;
    const judg = wsJudgment(l);
    const open = !!S.ws.open[l.row_id];
    body.appendChild(resultRow(l, judg, open));
    const d = el('tr', { class: 'detail', 'data-detail': l.row_id, id: 'detail-' + l.row_id,
      style: open ? '' : 'display:none' },
      el('td', { colspan: 11 }, lineDetail(l)));
    body.appendChild(d);
    if (open) {
      const host = $('[data-refs="' + CSS.escape(l.row_id) + '"]', d);
      if (host) loadReferences(l, host);
    }
  });
  renderWsTotals(r);
}

// The model's figure at basis q with your prices first (owner, 2026-11-29:
// "the total has to take my prices, and my price comes first"): a line you
// priced -- one the model leaves to you, or one where you typed your own
// price -- counts at your amount; the model's own amount for it (its P50
// amount, scaled to q like the rest of the modelled part) comes out. Owner-set
// money and shares are in the model's figure at face value already.
// worksheet.totals() does the same for the export.
function yourAdjust(r, q) {
  const h = (r && r.headline) || {};
  if (!isNum(h[q])) return { adj: 0, yours: 0 };
  const fixed = Number(h.fixed_total) || 0;
  const base = isNum(h.p50) ? Number(h.p50) - fixed : 0;
  const ratio = base > 0 ? (Number(h[q]) - fixed) / base : 1;
  let adj = 0, yours = 0;
  ((r && r.lines) || []).forEach(l => {
    if (shareOrContingency(l) || l.status === 'owner_set') return;
    const w = wsLine(l);
    // your typed price, a Pricing inputs total, and the mobilization
    // percentage you set are all yours
    if (!(w.src === 'you' || w.src === 'mobilization_pct')) return;
    const a = wsAmount(l, w);
    if (a === null) return;
    const p50amt = isNum(l.amount_p50) ? Number(l.amount_p50)
      : (isNum(l.unit_price_p50) && isNum(l.quantity) ? Number(l.unit_price_p50) * Number(l.quantity) : 0);
    const own = l.status === 'priced' ? p50amt * ratio : 0;
    adj += a - own;
    yours += a;
  });
  return { adj, yours };
}

// Your OPCC, laid out as an OPCC is (user, 2026-11-21): the items' SUBTOTAL,
// then the contingency below it -- the schedule's contingency lines and/or
// your own percentage, both on the subtotal -- then the TOTAL.
function wsTotals(r) {
  let sub = 0, missing = 0, own = 0, below = 0;
  const contLines = [];
  (r.lines || []).forEach(l => {
    const w = wsLine(l);
    const a = wsAmount(l, w);
    if (shareOrContingency(l)) {
      contLines.push(l);
      if (a !== null) below += a;
      return;
    }
    if (a === null) { missing += 1; return; }
    sub += a;
    if (l.status === 'owner_set') own += a;
  });
  const c = isNum(S.ws.contingency) ? Number(S.ws.contingency) : 0;
  const h = r.headline || {};
  const cont = sub * c / 100;
  // the model's P50 / P70 / P80 with your prices first (yourAdjust)
  const y50 = yourAdjust(r, 'p50'), y70 = yourAdjust(r, 'p70'), y80 = yourAdjust(r, 'p80');
  const plus = (m, y) => (isNum(m) && m ? Number(m) + y.adj : m);
  const hc = h.contingency && h.contingency.p50;
  return { sub, missing, own, c, below, contLines, cont, yours: sub + below + cont,
    ypTotal: y50.yours, ypAdj: y50.adj !== 0 || y70.adj !== 0,
    p50: h.p50, p70: h.p70, p80: h.p80, m50: plus(h.p50, y50), m70: plus(h.p70, y70), m80: plus(h.p80, y80),
    msub: plus(hc ? hc.subtotal : h.p50, y50), mcont: hc ? hc.contingency : 0,
    suggest: h.p50 && h.p70 ? 100 * (h.p70 / h.p50 - 1) : null };
}

// "Contingency 10%", "Contingency (owner's fixed amount)", "Contingency 10% + $50,000"
function contingencyLabel(c) {
  if (!c) return 'Contingency';
  const p = c.pct ? +Number(c.pct).toFixed(2) + '%' : '';
  if (p && c.fixed) return 'Contingency ' + p + ' + ' + money(c.fixed);
  return p ? 'Contingency ' + p : 'Contingency (owner’s fixed amount)';
}

// "(3 lines from the P50 model)": lines pinned to the model not chosen above
function otherModelNote(r) {
  const b = worksheetBasis();
  if (b === 'history') return '';
  const n = (r.lines || []).filter(l => {
    const w = S.ws.lines[l.row_id];
    return w && (w.src === 'model_p50' || w.src === 'model_p70') && w.src !== 'model_' + b;
  }).length;
  if (!n) return '';
  return ' (' + n + ' line' + (n === 1 ? '' : 's') + ' from the ' + (b === 'p50' ? 'P70' : 'P50') + ' model)';
}

function renderWsTotals(r) {
  const host = $('#ws-totals');
  host.innerHTML = '';
  const t = wsTotals(r);
  const omitted = (S.leftOut || []).length;
  const partial = t.missing > 0 || omitted > 0;
  const basis = el('div', { class: 'basis' }, [
    el('span', { class: 'lab', text: worksheetBasis() === 'history' ? HISTORY_NAME
      : isNum(r.headline?.[worksheetBasis()]) ? 'Prices from ' + basisLabel() + otherModelNote(r)
      : 'Model prices unavailable' }),
    S.ws.refsError && worksheetBasis() === 'history'
      ? el('span', { class: 'warnnote', text: 'Earlier bids could not be loaded; check missing prices.' }) : null,
    r.as_of ? el('div', { class: 'dim small', text: 'Priced as of your bid date: only bids before ' + r.as_of
      + ' count, so a past job is not priced from its own bids; a line with no earlier bids is left to you.' }) : null,
  ]);
  const vs = (m) => {
    if (!m) return '\u2014';
    const d = t.yours - m;
    if (Math.abs(d) < 0.5) return 'the same';
    const sg = d > 0 ? '+' : '\u2212';
    return sg + money(Math.abs(d)) + ' (' + sg + Math.abs(100 * (t.yours / m - 1)).toFixed(1) + '%)';
  };
  const plus = t.ypAdj ? ' with your prices ' : ' ';
  const cl = t.contLines;
  // subtotal + contingency = total, in words
  const parts = ['Subtotal ' + money(t.sub) + (t.own ? ' (incl. owner-set allowances ' + money(t.own) + ')' : '')
    + (t.ypTotal ? ' (incl. your prices ' + money(t.ypTotal) + ')' : '')];
  if (cl.length) parts.push(contingencyLabel(r.headline.contingency).toLowerCase() + ' ' + money(t.below));
  // always named, 0% included: changing the percentage changes numbers,
  // never the layout (user, 2026-11-21)
  parts.push((cl.length ? 'additional construction contingency ' : 'construction contingency ') + t.c + '% ' + money(t.cont));
  host.appendChild(el('div', { class: 'wstot' }, [
    el('div', { class: 'yours' }, [
      basis,
      el('div', { class: 'lab', text: partial ? 'Your OPCC (priced lines only)' : 'Your OPCC (project total)' }),
      el('div', { class: 'big', text: money(t.yours) }),
      el('div', { class: 'dim', text: parts.join(' + ') }),
      t.missing ? el('div', { class: 'warnnote', text: t.missing + ' line' + (t.missing === 1 ? ' has' : 's have')
        + ' no price of yours and ' + (t.missing === 1 ? 'is' : 'are') + ' not in this total.' }) : null,
      omitted ? el('div', { class: 'warnnote', text: 'Items excluded for missing quantities: ' + omitted + '.' }) : null,
    ]),
    el('div', { class: 'cmp' }, [
      el('div', {}, [el('span', { class: 'lab', text: 'P50' + plus }), el('span', { class: 'v', text: money(t.m50) }),
        el('span', { class: 'dim', text: '  Difference: ' + vs(t.m50) })]),
      el('div', {}, [el('span', { class: 'lab', text: 'P70' + plus }), el('span', { class: 'v', text: money(t.m70) }),
        el('span', { class: 'dim', text: '  Difference: ' + vs(t.m70) })]),
      t.ypAdj ? el('div', { class: 'dim small', text: 'The model alone: P50 ' + money(t.p50) + ', P70 ' + money(t.p70)
        + '. Here your prices (' + money(t.ypTotal) + ') come first: they replace the model\u2019s price on the lines'
        + ' you priced and add the lines the model leaves to you.' }) : null,
      contingencyGuide(r, t),
    ]),
  ]));
  // the table's foot: SUBTOTAL, then the contingency below it, then TOTAL
  const foot = $('#result-foot');
  foot.innerHTML = '';
  const footRow = (cls, label, amt) => el('tr', { class: cls }, [
    el('td', { colspan: 9, class: 'num', text: label }),
    el('td', { class: 'num money p50', text: money(amt) }),
    el('td', {})]);
  foot.appendChild(footRow('wssub', 'Subtotal' + (t.missing ? ' (' + t.missing + ' line'
    + (t.missing === 1 ? '' : 's') + ' without a price)' : ''), t.sub));
  cl.forEach(l => foot.appendChild(contingencyRow(l)));
  foot.appendChild(footRow('wscont', (cl.length ? 'Additional construction contingency ('
    : 'Construction contingency (') + t.c + '% of the subtotal)', t.cont));
  foot.appendChild(footRow('wstotal', partial ? 'Total for priced lines' : 'Project total (your OPCC)', t.yours));
}

function renderWsTotalsNow() { renderWsTotals(S.result); }

function contingencyLines(r) {
  return ((r && r.lines) || []).filter(isContingencyResult);
}

// How often an OPCC this high came in under the low bid on past jobs: the
// share of forward-scored lettings with m x P50 < low bid, read off the
// curve (context.under_curve, [[m, share], ...]).
function underAt(curve, m) {
  if (!curve || !curve.length || !isNum(m)) return null;
  if (m <= curve[0][0]) return curve[0][1];
  for (let i = 1; i < curve.length; i++) {
    const [m1, u1] = curve[i], [m0, u0] = curve[i - 1];
    if (m <= m1) return u0 + (u1 - u0) * (m - m0) / (m1 - m0);
  }
  return curve[curve.length - 1][1];
}

function contingencyGuide(r, t) {
  const curve = (r.context || {}).under_curve;
  const mY = t.m50 ? t.yours / t.m50 : null;
  const cl = contingencyLines(r);
  const kids = [];
  if (cl.length) kids.push(el('div', { class: 'cnow', text: 'Your schedule already carries '
    + (cl.length === 1 ? 'a contingency allowance' : cl.length + ' contingency allowances') + ' ('
    + cl.map(l => (l.item_no ? 'item ' + l.item_no + ': ' : '') + (l.amount_from_pct
      ? l.amount_from_pct.pct + '% of the subtotal, ' : '') + money(wsAmount(l, wsLine(l)))).join('; ')
    + '). Add a further contingency only for scope not covered by these allowances.' }));
  if (!t.missing && !S.leftOut?.length && worksheetBasis() !== 'history' && curve && mY) kids.push(el('div', { text: 'Your OPCC is ' + mY.toFixed(2)
    + ' \u00d7 ' + (t.ypAdj ? '(P50 with your prices)' : 'P50')
    + '. At this ratio, ' + pct(underAt(curve, mY)) + ' of past city / county jobs exceeded the OPCC.' }));
  return el('div', { class: 'cguide' }, kids);
}
function renderWsNow() { renderWorksheet(S.result); renderReminders(); }

async function loadWsRefs() {
  const req = S.resultReq;
  if (!req || S.ws.refsReq === req) return;
  if (S.ws.refsPendingReq === req && S.ws.refsPromise) return S.ws.refsPromise;
  S.ws.refsPendingReq = req; S.ws.refsLoading = true; S.ws.refsError = '';
  const pending = (async () => {
    for (let tries = 0; tries <= 20; tries++) {
      if (S.resultReq !== req) return;
      try {
        const x = await postJSON('/api/worksheet/refs', { request: req });
        if (S.resultReq !== req) return;
        S.ws.refs = {};
        (x.lines || []).forEach(v => { S.ws.refs[v.row_id] = v; });
        S.ws.similar = x.similar;
        S.ws.refsReq = req; S.ws.refsLoading = false;
        renderWorksheet(S.result);
        renderSimilar();
        return;
      } catch (e) {
        if (S.resultReq !== req) return;
        if (e.status === 503 && tries < 20) {
          await new Promise(resolve => setTimeout(resolve, 1500));
          continue;
        }
        S.ws.refsError = String(e.message || e); S.ws.refsLoading = false;
        renderWorksheet(S.result);
        renderSimilar();
        toast('Earlier bids could not be loaded. Enter missing prices or re-estimate.', 'err');
        return;
      }
    }
  })();
  S.ws.refsPromise = pending;
  try { await pending; }
  finally {
    if (S.ws.refsPendingReq === req) {
      S.ws.refsLoading = false; S.ws.refsPendingReq = null; S.ws.refsPromise = null;
    }
  }
}

function wsDoc() {
  const r = S.result || {};
  const t = wsTotals(r);
  return {
    version: 1, kind: 'opcc-worksheet',
    request: S.resultReq,
    worksheet: { contingency_pct: S.ws.contingency, project_name: S.ws.name || '',
      prepared_by: S.ws.prepared_by || '', project_no: S.ws.project_no || '', round: S.ws.round || 'off',
      basis: worksheetBasis(), basis_multiplier: wsMult(),
      // the user's own date for the OPCC (the server's clock is UTC)
      today: (d => d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-'
        + String(d.getDate()).padStart(2, '0'))(new Date()),
      lines: (r.lines || []).map(l => {
        const w = wsLine(l);
        const so = wsSource(l, w);
        return { row_id: l.row_id, your_unit: w.your_unit, your_amount: wsAmount(l, w), src: w.src,
          src_label: w.src_label, note: w.note, judgment: wsJudgment(l), raw: w.raw,
          src_date: w.src_date || '', source: so[0], source_date: so[1],
          history_price: w.src === 'history' ? w.history_price || null : null };
      }) },
    totals: { subtotal: t.sub, contingency_pct: t.c, your_opcc: t.yours, missing: t.missing },
    model: { p50: t.p50, p70: t.p70, p80: t.p80 },
  };
}

async function wsExport(kind) {
  if (!S.result) return;
  const req = S.resultReq;
  if (worksheetBasis() === 'history' && S.ws.refsReq !== req) await loadWsRefs();
  if (S.resultReq !== req) { toast('The estimate changed; export it again when the earlier bids have loaded.', 'err'); return; }
  if (worksheetBasis() === 'history' && S.ws.refsError && (S.result.lines || []).some(l => {
    const w = wsLine(l);
    return !engineerInput(l) && (!w.src || w.src === 'history') && !isNum(wsAmount(l, w));
  })) { toast('Earlier bids could not be loaded. Fill the missing prices before exporting.', 'err'); return; }
  const d = wsDoc();
  const r = await fetch('/api/worksheet/export/' + kind, { method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Opening': OPENING },
    body: JSON.stringify({ result: S.result, request: S.resultReq, worksheet: d.worksheet }) });
  if (!r.ok) { toast('Export failed: ' + r.status, 'err'); return; }
  const blob = await r.blob();
  const cd = r.headers.get('content-disposition') || '';
  const m = /filename="([^"]+)"/.exec(cd);
  saveBlob(blob, m ? m[1] : 'opcc_worksheet.' + kind);
}

function saveBlob(blob, name) {
  const a = el('a', { href: URL.createObjectURL(blob), download: name });
  document.body.appendChild(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 500);
}

// The hint about opening a line is shown with each
// estimate until dismissed; the dismissal is remembered in this browser
// (storage may be blocked: then it is remembered for this page only).
const HINT_KEY = 'bid-estimator-hint-rows-dismissed';

function showRowHint() {
  const h = $('#ws-hint');
  if (!h) return;
  let gone = !!S.hintGone;
  try { gone = gone || window.localStorage.getItem(HINT_KEY) === '1'; } catch (e) { /* blocked */ }
  h.hidden = gone;
}

function initWorksheet() {
  $('#ws-hint-close').addEventListener('click', () => {
    S.hintGone = true;
    try { window.localStorage.setItem(HINT_KEY, '1'); } catch (e) { /* not remembered */ }
    $('#ws-hint').hidden = true;
  });
  // Enter / arrows move along the "your $/unit" column, as in the takeoff grid
  $('#result-table').addEventListener('keydown', e => {
    const t = e.target;
    if (!t.dataset || !t.dataset.wsrow) return;
    if (e.key !== 'Enter' && e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
    e.preventDefault();
    const all = $$('#result-body input.yourp:not([disabled])');
    const next = all[all.indexOf(t) + (e.key === 'ArrowUp' ? -1 : 1)];
    t.blur();
    if (next) { next.focus(); if (next.select) next.select(); }
  });
  // the export's heading and the rounding of picked prices
  $('#ws-project').addEventListener('change', e => { S.ws.name = e.target.value.trim(); });
  $('#ws-prepared').addEventListener('change', e => { S.ws.prepared_by = e.target.value.trim(); });
  $('#ws-projno').addEventListener('change', e => { S.ws.project_no = e.target.value.trim(); });
  $('#ws-round').addEventListener('change', e => { S.ws.round = e.target.value; afterInput(renderWsNow); });
}

// A click anywhere on a line opens (or closes) the reference projects
// behind its price -- except on the fields and controls inside it (your
// price, the quick picks, the note). Keyboard: the row takes focus; Enter or
// Space toggles. (QA 2026-11-20: the old toggle was a tiny dot nobody saw.)
const ROW_CONTROLS = 'input, select, textarea, button, a, label';

// a press that started in a field and ended elsewhere on the line clicks the
// line itself (the common ancestor): still no toggle
let downInControl = false;
document.addEventListener('pointerdown', e => {
  downInControl = !!(e.target && e.target.closest && e.target.closest(ROW_CONTROLS));
}, true);

function rowToggles(e) {
  if (downInControl && e.detail > 0) return false;     // a pointer click begun in a field
  return !(e.target && e.target.closest && e.target.closest(ROW_CONTROLS));
}

// A contingency in the worksheet (user, 2026-11-21: "it is just contingency"),
// in the table's foot below the subtotal: what it is and its amount. A share
// line is that share of your subtotal; the model's P50 carries the same share
// of the model's subtotal. No references, accuracy badge or price picks.
function contingencyRow(l) {
  const w = wsLine(l);
  const sh = l.amount_from_pct;
  const amt = wsAmount(l, w);
  const what = isContingencyResult(l) ? 'Contingency' : 'Owner-set allowance';
  const tr = el('tr', { 'data-line': l.row_id, class: 'controw st-' + l.status,
    title: what + (sh ? ': ' + sh.pct + '% of your subtotal. In P50 it is ' + sh.pct + '% of the '
      + 'model\u2019s subtotal, ' + money(l.amount_p50) + '.' : ': the owner\u2019s fixed amount, at '
      + 'face value.') });
  tr.appendChild(el('td', { class: 'dim nowrap', text: l.item_no || '' }));
  tr.appendChild(el('td', { class: 'desccell' }, [
    el('span', { class: 'ldesc', text: l.description }),
    l.bid_form_unit ? el('div', { class: 'dim small',
      text: 'Bid form: ' + qtyFmt(l.bid_form_quantity) + ' × ' + l.bid_form_unit
        + ' = ' + qtyFmt(l.quantity) + ' LF. Worksheet prices are per LF.' }) : null,
    el('div', { class: 'dim small', text: what + ' \u00b7 ' + (sh ? sh.pct + '% of the subtotal'
      : 'the owner\u2019s fixed amount') }),
  ]));
  tr.appendChild(el('td', {}));
  tr.appendChild(el('td', {}));
  // the model's own amount for it: the same share of the model's subtotal
  tr.appendChild(el('td', { class: 'num money' }, [el('div', { text: sh ? sh.pct + '%' : 'fixed' }),
    el('div', { class: 'dim', text: 'P50 ' + money(l.amount_p50) })]));
  tr.appendChild(el('td', {}));
  tr.appendChild(el('td', {}));
  tr.appendChild(el('td', { class: 'num money dim', text: sh ? sh.pct + '%' : 'fixed' }));
  tr.appendChild(el('td', {}));                    // Reference
  tr.appendChild(el('td', { class: 'num money p50', text: amt === null ? '\u2014' : money(amt) }));
  tr.appendChild(el('td', {}, el('input', { class: 'cellinput note', type: 'text', value: w.note || '',
    placeholder: 'Note', 'data-fk': focusKey('ws', l.row_id, 'note'),
    onchange: e => { w.note = e.target.value; } })));
  return tr;
}

function resultRow(l, judg, isOpen) {
  judg = judg || wsJudgment(l);
  const w = wsLine(l);
  const open0 = isOpen === undefined ? !!S.ws.open[l.row_id] : !!isOpen;
  const chev = el('span', { class: 'chev', 'aria-hidden': 'true', text: open0 ? '▾' : '▸' });
  const tr = el('tr', { 'data-line': l.row_id, class: 'clickrow st-' + l.status
    + (l.amount_missing ? ' st-amount-missing' : '') + (judg.length ? ' judgrow' : ''),
    tabindex: '0', 'aria-expanded': String(open0), 'aria-controls': 'detail-' + l.row_id,
    'data-fk': focusKey('ws', l.row_id, 'row'),
    title: 'Open earlier bids \u00b7 drag to move the line' });
  const toggle = () => {
    const d = $('tr[data-detail="' + CSS.escape(l.row_id) + '"]');
    if (!d) return;
    const open = d.style.display === 'none';
    d.style.display = open ? '' : 'none';
    S.ws.open[l.row_id] = open;
    tr.setAttribute('aria-expanded', String(open));
    chev.textContent = open ? '▾' : '▸';
    const host = $('[data-refs="' + CSS.escape(l.row_id) + '"]', d);
    if (open && host && !host.dataset.loaded && !host.dataset.loading) {
      host.dataset.loading = '1';
      loadReferences(l, host).finally(() => { delete host.dataset.loading; });
    }
  };
  tr.addEventListener('click', e => { if (rowToggles(e)) toggle(); });
  tr.addEventListener('keydown', e => {
    if (e.target !== tr || (e.key !== 'Enter' && e.key !== ' ')) return;
    e.preventDefault();
    toggle();
  });
  const tags = [];
  // a line that the model leaves to you has one badge of its own; the
  // judgment badge does not say it again
  const mine = yourPriceResult(l);
  const shown = mine ? judg.filter(j => j !== 'your price needed') : judg;
  if (shown.length) tags.push(el('span', { class: 'badge judg', title: 'Review this price: ' + judg.join('; '),
    text: 'Needs your judgment: ' + shown.join(', ') }));
  if (l.status === 'owner_set') tags.push(el('span', { class: 'badge allow', text: 'Owner-set' }));
  if (mine) {
    const has = wsAmount(l, w) !== null;
    tags.push(el('span', { class: 'badge ' + (has ? 'info' : 'unc'),
      text: has ? 'Your price \u00b7 in the total' : 'Your price: amount required' }));
  }
  tr.appendChild(el('td', { class: 'dim nowrap' }, [chev, document.createTextNode(l.item_no || '')]));
  tr.appendChild(el('td', { class: 'desccell' }, [
    el('span', { class: 'ldesc', text: l.description }),
    l.bid_form_unit ? el('div', { class: 'dim small',
      text: 'Bid form: ' + qtyFmt(l.bid_form_quantity) + ' × ' + l.bid_form_unit
        + ' = ' + qtyFmt(l.quantity) + ' LF. Worksheet prices are per LF.' }) : null,
    el('div', { class: 'dim small', text: w.src === 'mobilization_pct'
      ? 'Calculated before construction contingency.'
      : worksheetBasis() === 'history' ? historySummary(historyPrice(l)) : l.basis }),
    tags.length ? el('span', { class: 'tags' }, tags) : null,
    // reference only: a printed cap
    l.printed_cap ? el('div', { class: 'capnote' }, [el('span', { class: 'badge cap', text: 'Printed cap' }),
      document.createTextNode(' ' + capText(l))]) : null]));
  tr.appendChild(el('td', { class: 'num money', text: qtyFmt(l.quantity) }));
  tr.appendChild(el('td', { text: l.unit }));
  const rates = [['history', 'Same item', recentUnit(l)],
    ['p50', 'P50 model', modelUnit(l, 'p50')], ['p70', 'P70 model', modelUnit(l, 'p70')]];
  tr.appendChild(el('td', { class: 'unit-comparison' }, el('div', { class: 'rate-list' },
    rates.map(([basis, label, price]) => el('div', { 'data-rate': basis }, [
      el('span', { class: 'comparison-label', text: label }),
      el('span', { class: 'comparison-value', text: historyRate(price) }),
    ])))));
  tr.appendChild(referenceRange(l));
  tr.appendChild(el('td', {}, accBadge(l.accuracy)));
  // your unit price
  const locked = l.status === 'owner_set';
  const inp = el('input', { class: 'cellinput num yourp' + (isNum(w.your_unit) || locked ? '' : ' flag'), type: 'text',
    value: locked ? '' : priceText(w.your_unit),
    placeholder: locked ? 'Owner-set' : engineerInput(l) ? 'Engineer input' : 'Your $/unit',
    title: l.mobilization_pct ? 'Enter your own price or clear this field to use the percentage from Pricing inputs.'
      : w.assumed_total > 0 ? 'Enter your own price or clear this field to use the total from Pricing inputs.' : null,
    disabled: locked, 'data-fk': focusKey('ws', l.row_id, 'price'), 'data-wsrow': l.row_id,
    onchange: e => {
      const v = parseNum(e.target.value);
      if (e.target.value.trim() && v === null) {
        e.target.value = priceText(w.your_unit);
        toast('Enter a valid unit price, such as 44.50; the previous price is kept.', 'err', 9000);
        return;
      }
      w.your_unit = isNum(v) ? v : null;
      w.raw = null; w.src_date = ''; w.your_amount = null;
      w.pickedHistory = false;
      w.src = isNum(v) ? 'you' : '';
      w.src_label = isNum(v) ? 'your price' : '';
      afterInput(renderWsNow);
    } });
  // The current model follows the Estimate selection. A historical pick
  // is an override for this line.
  const picks = wsPicks(l);
  const currentSource = w.src === 'model' ? 'model_' + modelBasis() : w.src;
  const pinned = w.pickedHistory || (w.src || '').startsWith('model_');
  const cur = picks.find(p => p.v === currentSource && (w.src === 'model' || w.src === 'mobilization_pct'
    || w.src === 'model_p50' || w.src === 'model_p70'
    || (p.price === w.raw && (!w.src_date || p.date === w.src_date)
      && (!w.src_label || p.label === w.src_label)))) || null;
  const sourceLabel = w.src === 'you' ? (w.src_label === 'Takeoff assumption' ? w.src_label : 'Your price') : pinned && isNum(w.raw)
    ? (w.src === 'history' ? HISTORY_NAME : w.src.slice(6).toUpperCase() + ' model') + ' · ' + historyRate(w.raw)
    : w.src && w.src !== 'history' ? w.src_label || 'Selected reference'
      : engineerInput(l) ? 'Engineer input' : worksheetBasis() === 'history' ? 'Enter your price' : 'Choose a reference';
  let ref;
  if (locked) ref = el('span', { class: 'dim', text: 'Owner-set' });
  else if (!picks.length) ref = el('span', { class: 'dim', text: sourceLabel });
  else {
    const lead = cur ? [] : [el('option', { value: '', selected: true,
      text: sourceLabel })];
    const select = el('select', { class: 'pick', title: cur ? cur.label : 'Where this price comes from: pick a reference',
      'aria-label': 'Reference for this price', 'data-fk': focusKey('ws', l.row_id, 'pick'),
      onchange: e => {
        const pk = picks.find(p => p.v === e.target.value);
        if (!pk) return;
        // the picked price, rounded per the worksheet's setting (wsLine)
        w.raw = pk.price;
        // the model chosen above follows that choice; the other model is
        // pinned to this line (it stays when the choice above changes)
        w.src = pk.v === 'model_' + worksheetBasis() ? 'model' : pk.v;
        w.pickedHistory = pk.v === 'history';
        w.src_label = pk.label;
        w.src_date = pk.date || '';
        w.history_price = pk.v === 'history' ? pk.history_price : null;
        S.ws.flash = l.row_id;
        if (pk.note && !w.note) w.note = pk.note;
        afterInput(renderWsNow);
      } }, lead.concat(picks.map(p => el('option', { value: p.v, text: p.short || p.label, title: p.label,
        selected: !!cur && p.v === cur.v }))));
    ref = el('div', { class: 'reference-choice' }, [
      el('div', { class: 'selected-source', text: cur ? cur.short || cur.label : lead[0].textContent }), select,
    ]);
  }
  if (S.ws.flash === l.row_id) { inp.classList.add('flash'); S.ws.flash = null; }
  // a price rounded from its source says so; an engineer-input line says what it needs
  const cents = w.src === 'history' && S.ws.round === 'off' && isNum(w.raw) && isNum(w.your_unit)
    && Math.abs(w.your_unit - w.raw) > 1e-9;
  const rounded = cur && isNum(w.raw) && isNum(w.your_unit) && Math.abs(w.your_unit - w.raw) > 0.004;
  const sub = cents ? 'Rounded to cents' : rounded ? 'Rounded '
      + (S.ws.round === 'tenth' ? (w.src === 'cap' ? 'down to one decimal ' : 'to one decimal ')
        : S.ws.round === 'nearest' ? '' : S.ws.round === 'down' || w.src === 'cap' ? 'down ' : 'up ')
      + 'from ' + rate(w.raw)
    : ((!w.src || w.src === 'history') && w.src_label && !isNum(w.your_unit) ? w.src_label : '');
  tr.appendChild(el('td', {}, [el('div', { class: 'yourcell' }, [inp]),
    sub ? el('div', { class: 'dim small', text: sub }) : null]));
  tr.appendChild(el('td', { class: 'refcell' }, ref));
  const amt = wsAmount(l, w);
  tr.appendChild(el('td', { class: 'num money p50', text: amt === null ? '—' : money(amt) }));
  tr.appendChild(el('td', {}, el('input', { class: 'cellinput note', type: 'text', value: w.note || '',
    placeholder: 'Note', 'data-fk': focusKey('ws', l.row_id, 'note'),
    onchange: e => { w.note = e.target.value; } })));
  const labels = ['Item', '', 'Quantity', 'Unit', 'Unit price comparison', 'Same-item range', 'Model accuracy',
    'Your $/unit', 'Reference', 'Your amount', 'Note'];
  labels.forEach((label, index) => { if (label) tr.cells[index].dataset.label = label; });
  inp.setAttribute('aria-label', 'Your $/unit');
  tr.querySelector('input.note').setAttribute('aria-label', 'Note');
  return tr;
}

function lineDetail(l) {
  const kv = [
    ['Typical price, all bidders', l.market_unit_price ? rate(l.market_unit_price) + ' / ' + l.unit : '—'],
    ['Evidence', l.n_projects ? projectCount(l.n_projects) : '—'],
  ];
  if (l.fixed_amount) kv.push(['Owner-set amount', money(l.fixed_amount)]);
  const refsHost = el('div', { class: 'refs', 'data-refs': l.row_id },
    el('span', { class: 'dim', html: '<span class="spinner"></span> loading the references…' }));
  return el('div', { class: 'detailbox' }, [
    el('h5', { text: 'Earlier bids of the same item' }),
    refsHost,
    el('details', { class: 'fold', style: 'margin-top:8px' }, [
      el('summary', { text: 'Matching and price-adjustment details' }),
      el('div', { class: 'detailcols', style: 'margin-top:6px' }, [
        el('dl', { class: 'kv' }, kv.flatMap(([k, v]) => [el('dt', { text: k }), el('dd', { text: v })])),
        el('div', {}, [
          (l.why || []).length ? el('ul', { class: 'tight' }, l.why.map(w => el('li', { text: w })))
            : el('div', { class: 'muted-note', text: 'No further notes.' }),
          el('div', { class: 'muted-note', style: 'margin-top:6px', text: (l.accuracy || {}).tooltip || '' }),
        ]),
      ]),
    ]),
  ]);
}

async function loadReferences(l, host, tries) {
  try {
    const r = await postJSON('/api/references', { request: S.resultReq, row_id: l.row_id });
    host.innerHTML = '';
    host.appendChild(referencesView(r));
    host.dataset.loaded = '1';
  } catch (e) {
    if (e.status === 503 && (tries || 0) < 20) {
      host.innerHTML = '';
      host.appendChild(el('span', { class: 'dim', html: '<span class="spinner"></span> '
        + 'the earlier bids are still loading…' }));
      setTimeout(() => loadReferences(l, host, (tries || 0) + 1), 1500);
      return;
    }
    host.innerHTML = '';
    host.appendChild(notice('caution', 'Could not load the references', String(e.message || e)));
  }
}

/* ------------------------------------------ project sources and full bids */

// Under every project name: the public page it came from (http(s) only,
// opens in a new tab, host in the label, full URL in the tooltip), else "no
// public link recorded"; plus the local copy under data/external when the
// server has it.
function safeHttp(u) { return /^https?:\/\/[^\s]+$/i.test(String(u || '')) ? String(u) : ''; }
function safeGithub(u) { return /^https:\/\/github\.com\/[^\s]+$/.test(String(u || '')) ? String(u) : ''; }

// Links under a project name, in this order: (a) the original we hold,
// served from data/external; (b) the public page it came from, with its
// host; (c) its copy in the public GitHub data repository, when
// web/public_mirror.json maps it.
function srcLinks(src) {
  src = src || {};
  const kids = [];
  if (src.local_path) {
    kids.push(el('a', { class: 'srclink local', target: '_blank', rel: 'noopener',
      href: '/api/source-file?path=' + encodeURIComponent(src.local_path),
      title: 'The original file' + (src.local_kind ? ' (' + src.local_kind + ')' : '')
        + ', as harvested: data/' + src.local_path,
      text: 'Open original (local copy)' }));
  }
  const url = safeHttp(src.url);
  if (url) {
    kids.push(el('a', { class: 'srclink', href: url, target: '_blank', rel: 'noopener noreferrer',
      title: url, text: 'Source page: ' + (src.host || 'public page') + (src.kind ? ' — ' + src.kind : '') }));
  } else {
    kids.push(el('span', { class: 'dim', text: 'No public link recorded' }));
  }
  const mirror = safeGithub(src.mirror_url);
  if (mirror) {
    kids.push(el('a', { class: 'srclink mirror', href: mirror, target: '_blank', rel: 'noopener noreferrer',
      title: mirror, text: 'Public mirror (GitHub)' }));
  }
  return el('div', { class: 'srclinks' }, kids);
}

const qClose = (a, b) => isNum(a) && isNum(b)
  && Math.abs(a - b) <= 0.005 * Math.max(Math.abs(a), Math.abs(b), 1e-9);

// marks: [{test(line) -> bool, ours: the line of yours that it is (bidMarks)}]
function markLines(v, marks) {
  const out = new Map();
  (marks || []).forEach(m => {
    let hits = v.lines.map((ln, i) => [ln, i]).filter(([ln]) => m.test(ln, true));
    if (!hits.length) hits = v.lines.map((ln, i) => [ln, i]).filter(([ln]) => m.test(ln, false));
    hits.forEach(([, i]) => { if (!out.has(i)) out.set(i, []); out.get(i).push(m); });
  });
  return out;
}

function bidTabView(v, marks, opts) {
  opts = opts || {};
  const marked = markLines(v, marks);
  const bidders = v.bidders || [];
  const ee = v.engineer_estimate;
  const st = { only: false };
  const box = el('div', { class: 'bidtab' });
  const head = el('div', { class: 'bthead' }, [
    el('div', { class: 'btname', text: v.project }),
    v.title && v.title !== v.project ? el('div', { class: 'bttitle', title: v.title, text: v.title }) : null,
    srcLinks(v.source),
    el('div', { class: 'btsub', text: [v.owner, v.date, v.work_type || 'work type not given',
      v.n_bidders + ' bidder' + (v.n_bidders === 1 ? '' : 's'), v.lines.length + ' line items'].join(' \u00b7 ') }),
  ]);
  box.appendChild(head);
  box.appendChild(el('div', { class: 'bttotals' }, bidders.map((b, k) => el('span', {
    class: 'bttot' + (b.low ? ' low' : ''), title: b.priced_lines + ' priced line(s)' }, [
      el('span', { class: 'n', text: (k + 1) + '. ' + b.name }),
      el('span', { class: 'v', text: money(b.total) + (b.low ? ' \u00b7 low bid' : '') }),
    ])).concat(ee ? [el('span', { class: 'bttot ee', title: ee.label }, [
      el('span', { class: 'n', text: 'Engineer\u2019s estimate (printed; never an input)' }),
      el('span', { class: 'v', text: money(ee.total) }),
    ])] : [])));
  const tools = el('div', { class: 'row-actions bttools' }, [
    marked.size ? el('label', { class: 'chk' }, [
      el('input', { type: 'checkbox', onchange: e => { st.only = e.target.checked; paint(); } }),
      document.createTextNode(' matched lines only (' + marked.size + ')'),
    ]) : null,
    el('span', { class: 'dim', text: v.note || '' }),
  ]);
  box.appendChild(tools);
  box.appendChild(el('p', { class: 'muted-note',
    text: 'Each bidder column shows the unit price above the line amount. The column heading gives the whole-project bid.' }));
  const wrap = el('div', { class: 'btwrap' });
  box.appendChild(wrap);
  function paint() {
    wrap.innerHTML = '';
    const ths = [el('th', { text: '' }), el('th', { text: 'Item' }), el('th', { text: 'Description (as written)' }),
      el('th', { text: 'Unit' }), el('th', { class: 'num', text: 'Qty' })]
      .concat(bidders.map(b => el('th', { class: 'num' + (b.low ? ' lowcol' : ''), title: b.name }, [
        el('div', { class: 'bname', text: b.name }),
        el('div', { class: 'dim', text: money(b.total) }),
      ])))
      .concat([el('th', { class: 'num', text: 'Median $/unit' })])
      .concat(ee ? [el('th', { class: 'num eecol', title: ee.label, text: 'Engineer\u2019s est. (printed)' })] : []);
    const body = el('tbody', {});
    v.lines.forEach((ln, i) => {
      const ms = marked.get(i);
      if (st.only && !ms) return;
      const desc = el('td', { class: 'btdesc' }, [el('div', { text: ln.description })]);
      (ms || []).forEach(m => desc.appendChild(el('div', { class: 'btmatch' }, [
        el('span', { class: 'mk', text: '\u2194 your ' + (m.ours.item_no ? m.ours.item_no + ' ' : '')
          + (m.ours.description || '') }),
        el('span', { class: 'nums', text: ['Historical low bidder ' + historyRate(ln.low_unit) + '/' + ln.unit,
          'Historical median ' + historyRate(ln.median_unit) + '/' + ln.unit,
          'Your model P50 ' + historyRate(m.ours.p50_unit_price) + '/' + m.ours.unit].join(' \u00b7 ') }),
      ])));
      const tds = [
        el('td', { class: 'btmk', text: ms ? '\u25b6' : '' }),
        el('td', { text: ln.item_no }), desc, el('td', { text: ln.unit }),
        el('td', { class: 'num', text: qtyFmt(ln.quantity) }),
      ].concat(ln.prices.map((p, k) => el('td', { class: 'num' + (bidders[k] && bidders[k].low ? ' lowcol' : '') },
        p ? [el('div', { text: rate(p.unit_price) }), el('div', { class: 'dim', text: money(p.amount) })] : '\u2014')))
        .concat([el('td', { class: 'num', text: rate(ln.median_unit) })])
        .concat(ee ? [el('td', { class: 'num eecol' }, ln.ee
          ? [el('div', { text: rate(ln.ee.unit_price) }), el('div', { class: 'dim', text: money(ln.ee.amount) })]
          : '\u2014')] : []);
      body.appendChild(el('tr', { class: ms ? 'hl' : '' }, tds));
    });
    const foot = el('tr', { class: 'tot' }, [el('td', {}), el('td', {}), el('td', { text: 'Total' }),
      el('td', {}), el('td', {})].concat(bidders.map(b => el('td', { class: 'num strong' + (b.low ? ' lowcol' : ''),
        text: money(b.total) }))).concat([el('td', {})]).concat(ee ? [el('td', { class: 'num eecol', text: money(ee.total) })] : []));
    wrap.appendChild(el('table', { class: 'mini btgrid' }, [el('thead', {}, el('tr', {}, ths)), body,
      el('tfoot', {}, foot)]));
    if (opts.onPaint) opts.onPaint();
  }
  paint();
  return box;
}

const BT = { cache: {} };
async function fetchBidTab(key, tries) {
  if (BT.cache[key]) return BT.cache[key];
  try {
    const v = await api('/api/letting?key=' + encodeURIComponent(key));
    BT.cache[key] = v;
    return v;
  } catch (e) {
    if (e.status === 503 && (tries || 0) < 10) {
      await new Promise(r => setTimeout(r, 1500));
      return fetchBidTab(key, (tries || 0) + 1);
    }
    throw e;
  }
}

async function showBidTab(host, key, marks, fallback) {
  host.innerHTML = '';
  host.appendChild(el('span', { class: 'dim', html: '<span class="spinner"></span> loading the full bid tabulation\u2026' }));
  try {
    const v = await fetchBidTab(key);
    host.innerHTML = '';
    host.appendChild(bidTabView(v, marks));
  } catch (e) {
    host.innerHTML = '';
    host.appendChild(notice('caution', 'Could not load the full bid', String(e.message || e)));
    if (fallback) host.appendChild(fallback());
  }
}

function openBidTab(key, title, marks) {
  const host = $('#modal-host');
  const inner = el('div', {});
  function close() { host.innerHTML = ''; document.removeEventListener('keydown', onKey); }
  function onKey(e) { if (e.key === 'Escape') close(); }
  document.addEventListener('keydown', onKey);
  const back = el('div', { class: 'modal-back', onclick: e => { if (e.target === back) close(); } },
    el('div', { class: 'modal wide' }, [
      el('header', {}, [el('h3', { text: 'Full bid tabulation: ' + title }),
        el('button', { class: 'btn sm close', text: 'Close', onclick: close })]),
      el('div', { class: 'mbody' }, inner),
    ]));
  host.innerHTML = '';
  host.appendChild(back);
  showBidTab(inner, key, marks);
}

// the lines of a letting that are the same item as a line of yours, as marks for its full bid
function bidMarks(ours, match) {
  return match.map(mt => ({
    test: (ln, strict) => ln.dn === mt.dn
      && (!strict || (String(ln.unit).toUpperCase() === String(mt.unit).toUpperCase()
        && (mt.quantity === null || qClose(ln.quantity, mt.quantity)))),
    ours,
  }));
}

function projLink(text, onclick, title) {
  return el('a', { class: 'projlink', href: '#', title: title || 'Open the full bid tabulation',
    text, onclick: e => { e.preventDefault(); onclick(); } });
}

const REF_COLS = [
  ['date', 'Bid date', x => x.date],
  ['project', 'Project', null],
  ['low_total', 'Project low bid (total)', null],
  ['item', 'Matched item', null],
  ['quantity', 'Matched quantity', x => x.quantity || 0],
  ['mean_unit', 'Average bid $/unit', x => x.mean_unit || 0],
  ['median_unit', 'Median bid $/unit', x => x.median_unit],
  ['low_unit', 'Project low bidder’s $/unit', null],
  ['range', 'Lowest–highest $/unit', null],
  // the line's price is the middle of these
  ['adjusted_unit', 'Median at this bid’s year and quantity', x => x.adjusted_unit],
];

function referencesView(r) {
  const box = el('div', {});
  if (r.special) {
    box.appendChild(notice(r.special === 'unpriced' ? 'caution' : 'info', null, r.text));
    return box;
  }
  box.appendChild(el('div', { class: 'deriv', text: r.derivation }));
  if (!r.reproduced.price_match || !r.reproduced.rows_match) box.appendChild(notice('caution', null,
    'The source records do not fully reproduce the model rate.'));
  referenceTable(box, r);
  return box;
}

function referenceTable(box, r) {
  const all = r.references;
  const state = { all: false, sort: null, dir: -1 };
  const tableHost = el('div', { class: 'refscroll' });
  const more = el('button', { class: 'btn ghost sm' });
  function rows() {
    let list = all.slice();
    if (state.sort) {
      const f = REF_COLS.find(c => c[0] === state.sort)[2];
      list.sort((a, b) => (f(a) > f(b) ? 1 : f(a) < f(b) ? -1 : 0) * state.dir);
    }
    return state.all ? list : list.slice(0, r.top);
  }
  function paint() {
    tableHost.innerHTML = '';
    const head = el('tr', {}, REF_COLS.map(([k, lab, f]) => el('th', {
      class: (['low_total', 'quantity', 'mean_unit', 'median_unit', 'low_unit', 'adjusted_unit'].includes(k) ? 'num' : '')
        + (f && state.all ? ' sortable' : '') + (state.sort === k ? ' sorted' : ''),
      title: f && state.all ? 'Sort by ' + lab.toLowerCase() : '',
      text: lab + (state.sort === k ? (state.dir > 0 ? ' ▲' : ' ▼') : ''),
      onclick: f && state.all ? () => {
        state.dir = state.sort === k ? -state.dir : -1;
        state.sort = k;
        paint();
      } : null,
    })).concat([el('th', { text: 'Item quotes' })]));
    const body = el('tbody', {});
    rows().forEach(x => {
      const bidsRow = el('tr', { class: 'bidsrow', style: 'display:none' },
        el('td', { colspan: REF_COLS.length + 1 }, bidsTable(x)));
      const others = (x.lines || []).length - 1;     // this project's other lines of the same item
      const projectRow = el('tr', {}, [
        el('td', { class: 'nowrap', text: x.date }),
        el('td', { title: x.title || '' }, [
          el('div', {}, projLink(x.project, () => openBidTab(x.key, x.project, bidMarks(r, x.match)))),
          el('div', { class: 'dim', text: x.owner + (x.same_owner ? ' (same owner)' : '') }),
          srcLinks(x.source),
        ]),
        el('td', { class: 'num', text: money(x.low_total) }),
        el('td', {}, [document.createTextNode(x.item), others > 0 ? el('div', { class: 'dim small', text: 'and '
          + others + ' more line' + (others === 1 ? '' : 's') + '; the middle of their prices counts' }) : null]),
        el('td', { class: 'num', text: isNum(x.quantity) ? qtyFmt(x.quantity) + ' ' + r.unit : '—' }),
        // the average bid: what an OPCC's unit-cost source usually quotes
        el('td', { class: 'num', text: historyRate(x.mean_unit) }),
        el('td', { class: 'num' }, el('div', { class: 'strong', text: historyRate(x.median_unit) })),
        el('td', { class: 'num', text: historyRate(x.low_unit) }),
        el('td', { class: 'num', text: historyRate(x.min_unit) + ' – ' + historyRate(x.max_unit) }),
        el('td', { class: 'num' }, el('div', { class: 'strong', text: historyRate(x.adjusted_unit) })),
        el('td', {}, el('button', { class: 'btn ghost sm', text: x.n_bids + ' bids',
          title: 'Every bid on this item in that letting',
          onclick: () => { bidsRow.style.display = bidsRow.style.display === 'none' ? 'table-row' : 'none'; } })),
      ]);
      REF_COLS.forEach((c, i) => { projectRow.cells[i].dataset.label = c[1]; });
      body.appendChild(projectRow);
      body.appendChild(bidsRow);
    });
    tableHost.appendChild(el('table', { class: 'mini reftable' + (state.all ? '' : ' ref-overview'),
      'aria-label': 'Historical unit bids by project' }, [el('thead', {}, head), body]));
    more.textContent = state.all ? 'Show the top ' + r.top
      : 'Show all ' + all.length + ' reference' + (all.length === 1 ? '' : 's');
    more.hidden = all.length <= r.top;
  }
  more.addEventListener('click', () => { state.all = !state.all; if (!state.all) state.sort = null; paint(); });
  box.appendChild(el('div', { class: 'muted-note', style: 'margin:6px 0 3px', text: 'Each row is one project bid before '
    + r.bid_date + '. Unit prices are dollars per ' + r.unit + ' at the time of bidding; the last price is the one that '
    + 'counts. The closest wording comes first, then the newer bid, then the closer quantity.' }));
  box.appendChild(tableHost);
  box.appendChild(more);
  paint();
}

function bidsTable(x) {
  const bids = y => el('table', { class: 'mini' }, [
    el('thead', {}, el('tr', {}, ['Bidder', 'Quantity', 'Bid $/unit', ''].map((t, k) =>
      el('th', { class: k === 1 || k === 2 ? 'num' : '', text: t })))),
    el('tbody', {}, (y.bids || []).map(b => el('tr', { class: b.low ? 'low' : '' }, [
      el('td', { text: b.bidder || '—' }),
      el('td', { class: 'num', text: qtyFmt(b.quantity) }),
      el('td', { class: 'num', text: historyRate(b.unit_price, true) }),
      el('td', { class: 'dim', text: b.low ? 'Lowest project total' : '' }),
    ]))),
  ]);
  const lines = x.lines || [];                 // a project with several lines of the item
  return el('div', { class: 'bidsbox' }, [
    el('div', { class: 'dim', text: x.project + ' · ' + x.date + ' · '
      + (x.source && x.source.document ? x.source.document : '') }),
    srcLinks(x.source),
    ...(lines.length ? lines.flatMap(y => [el('div', { class: 'strong', text: y.item }), bids(y)]) : [bids(x)]),
  ]);
}

// The earlier projects most like this one (web/similar_projects.py), to look at. They come with the reference lists.
function renderSimilar() {
  const host = $('#r-similar'), similar = S.ws.similar;
  host.innerHTML = '';
  host.appendChild(el('div', { class: 'muted-note', text: !similar
    ? (S.ws.refsError ? 'The similar projects could not be loaded. Re-estimate to try again.' : 'Looking for similar projects\u2026')
    : similar.length ? 'The earlier city projects with at least half of this schedule\u2019s items, ordered by shared items, size, owner, '
      + 'work type and date. Lump sums and allowances are not counted. Open one to see its whole bid with the shared lines marked.'
      : 'No earlier city project has at least half of this schedule\u2019s items. Lump sums and allowances are not counted.' }));
  host.appendChild(el('div', { class: 'simgrid' }, (similar || []).map(simCard)));
}

function simCard(x, i) {
  const open = () => openBidTab(x.key, x.project, x.lines.flatMap(line => bidMarks(line, line.match)));
  const rows = [['Low bid', money(x.low_total)], ['Middle bid', money(x.middle_total)],
    ['Size', x.size.toFixed(2) + '\u00d7 this project'],
    ['Same items', x.shared_lines + ' of ' + x.compared_lines + ' lines, ' + pct(x.shared_money) + ' of the money']];
  return el('div', { class: 'simcard' }, [
    el('div', { class: 'simtop' }, [el('span', { class: 'rank', text: i + 1 }),
      el('span', { class: 'own', text: x.owner + (x.same_owner ? ' (same owner)' : '') }), el('span', { class: 'dim', text: x.date })]),
    el('div', { class: 'simname' }, projLink(x.project, open)),
    el('div', { class: 'simsub', text: x.work_type + (x.same_work_type ? ' (same work type)' : '') + ' \u00b7 ' + x.bidders + ' bidders' }),
    el('dl', { class: 'kv' }, rows.flatMap(([k, v]) => [el('dt', { text: k }), el('dd', { text: v })])),
    el('div', { class: 'simfoot' }, el('button', { class: 'btn sm', type: 'button', text: 'Show the whole bid', onclick: open })),
  ]);
}

function renderCompetition(r) {
  const c = r.competition;
  const host = $('#r-competition');
  host.innerHTML = '';
  const s = c.suggestion;
  // rule EF: no count entered -- the discount is averaged over the bidder
  // counts of the earlier jobs behind the suggestion
  const ex = !!(c.available && s && isNum(c.expected_discount));
  const rows = [['Bidders', c.n_bidders + (c.source === 'rule N1' ? '  (suggested)' : '  (entered by you)')]];
  if (s) rows.push(['Suggested', s.n + '  — ' + (s.cell === 'default' ? 'too few similar earlier jobs, so the usual 4'
    : 'the typical number on ' + s.history_lettings + ' earlier ' + s.cell_label)]);
  rows.push(['Competition discount', c.available ? 'The low bid is typically ' + Number(c.f).toFixed(2)
    + ' × the median bid' : 'none — no estimate']);
  if (c.available) rows.push(['Based on', ex ? 'the bidder counts of the ' + s.history_lettings
    + ' earlier jobs behind the suggestion (the discount is averaged over them)'
    : c.lettings + ' past jobs with ' + c.bin + ' bidders' + (c.extrapolated ? ' (the nearest count)' : '')]);
  if (c.available && c.p25 && !ex) rows.push(['Middle half of those jobs', Number(c.p25).toFixed(2) + ' – '
    + Number(c.p75).toFixed(2) + ' × the median bid']);
  host.appendChild(el('dl', { class: 'kv' }, rows.flatMap(([k, v]) => [el('dt', { text: k }), el('dd', { text: v })])));
  if (!c.available) return;
  host.appendChild(el('details', { class: 'fold howcalc' }, [
    el('summary', { text: 'How this was calculated' }),
    el('div', { class: 'howbody', text: (ex ? 'Discount = ×' + Number(c.f).toFixed(4)
      + ' on the median bid: no bidder count was entered, so it is the average (geometric mean) of the '
      + 'discount at each bidder count of the ' + s.history_lettings + ' earlier ' + s.cell_label
      : 'Discount f(' + c.n_bidders + ') = ×' + Number(c.f).toFixed(4) + ' on the median bid · '
      + c.bin + '-bidder row of the table') + (s ? ' · suggested bidders: ' + (s.note || '') : '')
      + (c.note ? ' ' + c.note : '') }),
  ]));
}

/* ================================================================= EXPORT */

function initExport() {
  // the one export, here only (user, 2026-11-21): the OPCC workbook -- its
  // sheet in the delivered layout, a one-page summary next to the model's
  // P50 / P70, every line, and the past projects behind each price
  // Excel, and the OPCC as it prints as a PDF (user, 2026-11-21)
  ['xlsx', 'pdf'].forEach(kind => $('#btn-export-' + kind).addEventListener('click', () => {
    if (!S.result) return;
    if (S.stale) toast('Exporting the last estimate \u2014 inputs changed since; re-estimate first '
      + 'if you want them in.', 'warn', 7000);
    wsExport(kind);
  }));
}

/* ======================================================= BID TAB (staging) */

async function uploadBidtab(file) {
  const out = $('#bidtab-result');
  out.innerHTML = '';
  out.appendChild(notice('info', null, 'Parsing ' + file.name + ' with shared/parse_bidtabs.py…'));
  const fd = new FormData();
  fd.append('file', file);
  try {
    const r = await api('/api/bidtab/parse', { method: 'POST', body: fd });
    out.innerHTML = '';
    if (!r.ok) { out.appendChild(notice('severe', 'Parse failed', r.error)); return; }
    out.appendChild(notice('ok', r.file + ': ' + r.n_rows.toLocaleString('en-US')
      + ' line-item rows from ' + r.n_bidders + ' bidder(s)', r.note));
    out.appendChild(el('dl', { class: 'kv' }, [
      el('dt', { text: 'Units seen' }),
      el('dd', { text: Object.entries(r.units || {}).map(([k, v]) => k + ' (' + v + ')').join(', ') }),
      el('dt', { text: 'Parse time' }), el('dd', { text: r.elapsed_s + ' s' }),
      el('dt', { text: 'Staged at' }), el('dd', { text: r.staged_path || '—' }),
    ]));
  } catch (e) {
    out.innerHTML = '';
    out.appendChild(notice('severe', 'Parse failed', String(e.message || e)));
  }
}

/* =================================================================== BOOT */

function boot() {
  $('#btn-about').addEventListener('click', openAbout);
  initTheme();
  initInput();
  initSortable();
  initClaude();
  initAiMode();
  initWorksheet();
  initProject();
  initExport();
  renderStatusBar();
  renderPricingInputs();
  refreshEstimateButton();
  pollStatus();
}

document.addEventListener('DOMContentLoaded', boot);
