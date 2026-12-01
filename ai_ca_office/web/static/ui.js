// UI helpers: escaping, toasts, modals, icons, common fragments.
import { inr, fileUrl } from './api.js';

export const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

/** Simple text → HTML with line breaks and *bold* (WhatsApp style). */
export function richText(s) {
  return esc(s).replace(/\*([^*\n]+)\*/g, '<strong>$1</strong>').replace(/_([^_\n]+)_/g, '<em>$1</em>').replace(/\n/g, '<br>');
}

// ---------- icons (inline SVG, stroke-based) ----------
const P = {
  dashboard: '<rect x="3" y="3" width="7" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/><rect x="14" y="12" width="7" height="9" rx="1.5"/><rect x="3" y="16" width="7" height="5" rx="1.5"/>',
  entries: '<path d="M9 11l3 3 8-8"/><path d="M20 12v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h9"/>',
  chat: '<path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z"/>',
  upload: '<path d="M12 16V4"/><path d="M7 9l5-5 5 5"/><path d="M4 16v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3"/>',
  clients: '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.9"/><path d="M16 3.1a4 4 0 0 1 0 7.8"/>',
  compliance: '<rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/><path d="M9 16l2 2 4-4"/>',
  reports: '<path d="M3 3v18h18"/><path d="M7 15l4-4 3 3 5-6"/>',
  log: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6M8 13h8M8 17h5"/>',
  settings: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>',
  more: '<circle cx="5" cy="12" r="1.5"/><circle cx="12" cy="12" r="1.5"/><circle cx="19" cy="12" r="1.5"/>',
  camera: '<path d="M23 19a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4l2-3h6l2 3h4a2 2 0 0 1 2 2z"/><circle cx="12" cy="13" r="4"/>',
  clip: '<path d="M21.4 11.1l-9.2 9.2a6 6 0 0 1-8.5-8.5l9.2-9.2a4 4 0 0 1 5.7 5.7l-9.2 9.2a2 2 0 0 1-2.8-2.8l8.5-8.5"/>',
  mic: '<rect x="9" y="2" width="6" height="12" rx="3"/><path d="M19 10v2a7 7 0 0 1-14 0v-2M12 19v3"/>',
  send: '<path d="M22 2L11 13"/><path d="M22 2l-7 20-4-9-9-4z"/>',
  stop: '<rect x="6" y="6" width="12" height="12" rx="2"/>',
  check: '<path d="M20 6L9 17l-5-5"/>',
  x: '<path d="M18 6L6 18M6 6l12 12"/>',
  undo: '<path d="M3 7v6h6"/><path d="M21 17a9 9 0 0 0-15-6.7L3 13"/>',
  back: '<path d="M15 18l-6-6 6-6"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  refresh: '<path d="M23 4v6h-6M1 20v-6h6"/><path d="M3.5 9a9 9 0 0 1 14.9-3.4L23 10M1 14l4.6 4.4A9 9 0 0 0 20.5 15"/>',
  download: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="M7 10l5 5 5-5M12 15V3"/>',
  install: '<rect x="5" y="2" width="14" height="20" rx="2"/><path d="M12 7v7M9 11l3 3 3-3M10 18h4"/>',
  logout: '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9"/>',
  edit: '<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/>',
  trash: '<path d="M3 6h18M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/>',
  alert: '<path d="M10.3 3.9L1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/>',
  clock: '<circle cx="12" cy="12" r="10"/><path d="M12 6v6l4 2"/>',
  file: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/>',
  db: '<ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M21 12c0 1.7-4 3-9 3s-9-1.3-9-3"/><path d="M3 5v14c0 1.7 4 3 9 3s9-1.3 9-3V5"/>',
  bot: '<rect x="3" y="11" width="18" height="10" rx="2"/><circle cx="12" cy="5" r="2"/><path d="M12 7v4M8 16h.01M16 16h.01"/>',
  tasks: '<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>',
  shield: '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>',
};
export function icon(name, cls = '') {
  return `<svg class="ic ${cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${P[name] || ''}</svg>`;
}

// ---------- toasts ----------
export function toast(msg, type = 'info', ms = 3500) {
  const root = document.getElementById('toasts');
  if (!root) return;
  const el = document.createElement('div');
  el.className = `toast toast-${type}`;
  el.setAttribute('role', type === 'error' ? 'alert' : 'status');
  el.innerHTML = `<span>${richText(msg)}</span><button class="toast-x" aria-label="Band karein">${icon('x')}</button>`;
  root.appendChild(el);
  const close = () => { el.classList.add('out'); setTimeout(() => el.remove(), 200); };
  el.querySelector('button').onclick = close;
  setTimeout(close, ms);
}
export function errorToast(e) { toast(e?.message || String(e), 'error', 5000); }

// ---------- modal ----------
/**
 * modal({title, body (html), actions:[{label, value, cls}], onOpen(el)}) → Promise<value|null>
 * A form inside body: submitting resolves with the 'primary' action value.
 */
export function modal({ title, body = '', actions = [{ label: 'OK', value: true, cls: 'btn-primary' }], onOpen, validate, wide = false }) {
  return new Promise((resolve) => {
    const root = document.getElementById('modal-root');
    const prevFocus = document.activeElement;
    const wrap = document.createElement('div');
    wrap.className = 'modal-backdrop';
    const id = 'm' + Math.random().toString(36).slice(2, 8);
    wrap.innerHTML = `
      <div class="modal ${wide ? 'modal-wide' : ''}" role="dialog" aria-modal="true" aria-labelledby="${id}">
        <form class="modal-form" novalidate>
          <h2 id="${id}" class="modal-title">${esc(title)}</h2>
          <div class="modal-body">${body}</div>
          <div class="modal-actions">${actions.map((a, i) => `<button type="${a.submit ? 'submit' : 'button'}" class="btn ${a.cls || 'btn-ghost'}" data-i="${i}">${esc(a.label)}</button>`).join('')}</div>
        </form>
      </div>`;
    root.appendChild(wrap);
    const dlg = wrap.querySelector('.modal');
    const form = wrap.querySelector('form');
    let done = false;
    const finish = (v) => {
      if (done) return; done = true;
      document.removeEventListener('keydown', onKey, true);
      wrap.classList.add('out');
      setTimeout(() => wrap.remove(), 150);
      prevFocus?.focus?.();
      resolve(v);
    };
    const tryResolve = (a) => {
      if (a.value === null || a.value === false || !validate) return finish(typeof a.value === 'function' ? a.value(form) : a.value);
      const err = validate(form);
      if (err) { toast(err, 'error'); return; }
      finish(typeof a.value === 'function' ? a.value(form) : a.value);
    };
    const onKey = (e) => {
      if (e.key === 'Escape') { e.preventDefault(); finish(null); }
      if (e.key === 'Tab') { // focus trap
        const f = $$('button, input, select, textarea, a[href]', dlg).filter((x) => !x.disabled && x.offsetParent !== null);
        if (!f.length) return;
        if (e.shiftKey && document.activeElement === f[0]) { e.preventDefault(); f[f.length - 1].focus(); }
        else if (!e.shiftKey && document.activeElement === f[f.length - 1]) { e.preventDefault(); f[0].focus(); }
      }
    };
    document.addEventListener('keydown', onKey, true);
    wrap.addEventListener('mousedown', (e) => { if (e.target === wrap) finish(null); });
    $$('.modal-actions button', wrap).forEach((b) => b.addEventListener('click', (e) => {
      const a = actions[+b.dataset.i];
      if (a.submit) return; // handled by submit
      e.preventDefault(); tryResolve(a);
    }));
    form.addEventListener('submit', (e) => {
      e.preventDefault();
      const a = actions.find((x) => x.submit) || actions[actions.length - 1];
      tryResolve(a);
    });
    onOpen?.(dlg);
    requestAnimationFrame(() => {
      const first = dlg.querySelector('[autofocus], input, select, textarea') || dlg.querySelector('.modal-actions .btn-primary, .modal-actions .btn-danger') || dlg.querySelector('button');
      first?.focus();
    });
  });
}

export function confirmDialog(title, text, { okLabel = 'Haan, karein', danger = false } = {}) {
  return modal({
    title, body: `<p>${richText(text)}</p>`,
    actions: [{ label: 'Cancel', value: false }, { label: okLabel, value: true, cls: danger ? 'btn-danger' : 'btn-primary', submit: true }],
  }).then((v) => !!v);
}

export function promptDialog(title, label, { placeholder = '', value = '', okLabel = 'OK', required = false, multiline = false } = {}) {
  const field = multiline
    ? `<textarea id="pd-in" name="v" rows="3" placeholder="${esc(placeholder)}">${esc(value)}</textarea>`
    : `<input id="pd-in" name="v" placeholder="${esc(placeholder)}" value="${esc(value)}">`;
  return modal({
    title, body: `<label class="field"><span>${esc(label)}</span>${field}</label>`,
    validate: required ? (f) => (f.v.value.trim() ? null : 'Ye field zaroori hai') : null,
    actions: [{ label: 'Cancel', value: null }, { label: okLabel, cls: 'btn-primary', submit: true, value: (f) => f.v.value.trim() }],
  });
}

/** Big amount confirm: user must type YES. */
export function typeYesDialog(amount, desc = '') {
  return modal({
    title: 'Bada amount — double confirm',
    body: `<div class="callout callout-warn">${icon('alert')}<div><strong>${esc(inr(amount))}</strong> ki entry Tally mein post hogi.${desc ? `<br>${esc(desc)}` : ''}</div></div>
      <label class="field"><span>Confirm karne ke liye <strong>YES</strong> type karein</span>
      <input name="v" autocomplete="off" autocapitalize="characters" spellcheck="false" placeholder="YES" aria-describedby="yes-hint"></label>
      <p id="yes-hint" class="muted small">Ye check galti se bade amount post hone se bachata hai.</p>`,
    validate: (f) => (f.v.value.trim() === 'YES' ? null : 'Sirf "YES" (capital) type karein'),
    actions: [{ label: 'Cancel', value: null }, { label: 'Approve karein', cls: 'btn-primary', submit: true, value: () => 'YES' }],
    onOpen: (dlg) => {
      const inp = dlg.querySelector('input'); const btn = dlg.querySelector('.btn-primary');
      btn.disabled = true; inp.addEventListener('input', () => { btn.disabled = inp.value.trim() !== 'YES'; });
    },
  });
}

// ---------- fragments ----------
export const spinner = (label = 'Load ho raha hai…') => `<div class="loading" role="status"><span class="spin" aria-hidden="true"></span><span>${esc(label)}</span></div>`;
export const skeleton = (n = 3) => `<div class="skel-list" aria-hidden="true">${'<div class="skel"></div>'.repeat(n)}</div>`;
export const empty = (title, sub = '', ic = 'file') => `<div class="empty">${icon(ic, 'ic-lg')}<p class="empty-title">${esc(title)}</p>${sub ? `<p class="muted">${sub}</p>` : ''}</div>`;
export const errorBox = (e, retry = true) => `<div class="empty error">${icon('alert', 'ic-lg')}<p class="empty-title">Kuch gadbad ho gayi</p><p class="muted">${esc(e?.message || e)}</p>${retry ? '<button class="btn btn-ghost" data-act="retry">Dobara try karein</button>' : ''}</div>`;

const STATUS = {
  awaiting_approval: ['Approval baaki', 'warn'], checker_failed: ['Checker fail', 'danger'], posted: ['Tally mein posted', 'ok'],
  rejected: ['Rejected', 'muted'], draft: ['Draft', 'info'], approved: ['Approved', 'ok'], expired: ['Expired', 'muted'],
  undone: ['Undone', 'muted'], post_failed: ['Post fail', 'danger'],
  pending: ['Pending', 'warn'], filed: ['Filed', 'ok'], docs_awaited: ['Docs awaited', 'info'], open: ['Open', 'warn'], done: ['Done', 'ok'],
  awaited: ['Awaited', 'warn'], received: ['Received', 'ok'], extracted: ['Extracted', 'info'], drafted: ['Drafted', 'info'],
  entered: ['Entered', 'ok'], duplicate: ['Duplicate', 'danger'], error: ['Error', 'danger'], cancelled: ['Cancelled', 'muted'],
};
export function statusBadge(s) {
  const [l, c] = STATUS[s] || [s || '—', 'muted'];
  return `<span class="badge badge-${c}">${esc(l)}</span>`;
}
export function channelBadge(ch) {
  const m = { whatsapp: ['WhatsApp', 'wa'], telegram: ['Telegram', 'tg'], web: ['App', 'web'] };
  const [l, c] = m[ch] || [ch || '?', 'web'];
  return `<span class="chip chip-${c}">${esc(l)}</span>`;
}

/** Render an AgentResult (ok, text, data, draft_ids, files, needs_input, model, agent). */
export function agentResultHtml(r) {
  if (!r) return '';
  const files = (r.files || []).map((f) => `<a class="btn btn-ghost btn-sm" href="${fileUrl(f)}" download target="_blank" rel="noopener">${icon('download')} ${esc(f.split(/[\\/]/).pop())}</a>`).join('');
  const drafts = (r.draft_ids || []).map((id) => `<a class="btn btn-ghost btn-sm" href="#/entries/${encodeURIComponent(id)}">${icon('entries')} Entry #${esc(id)} dekhein</a>`).join('');
  const meta = [r.agent, r.model].filter(Boolean).map(esc).join(' · ');
  return `<div class="result ${r.ok === false ? 'result-err' : 'result-ok'}">
    <div class="result-head">${icon(r.ok === false ? 'alert' : 'check')}<span>${r.ok === false ? 'Nahi ho paya' : 'Ho gaya'}</span>${meta ? `<span class="muted small">${meta}</span>` : ''}</div>
    ${r.text ? `<div class="result-text">${richText(r.text)}</div>` : ''}
    ${r.needs_input ? `<div class="callout callout-info">${icon('chat')}<div><strong>Sawaal:</strong> ${richText(r.needs_input)}</div></div>` : ''}
    ${drafts || files ? `<div class="row wrap gap-s">${drafts}${files}</div>` : ''}
  </div>`;
}

/** Table from array of objects. cols: [{key, label, fmt?, cls?}] or auto. */
export function tableHtml(rows, cols) {
  if (!rows?.length) return '';
  cols = cols || Object.keys(rows[0]).filter((k) => typeof rows[0][k] !== 'object' || rows[0][k] === null).map((k) => ({ key: k, label: k.replace(/_/g, ' ') }));
  const isNum = (k) => rows.every((r) => r[k] === null || r[k] === undefined || r[k] === '' || typeof r[k] === 'number');
  return `<div class="table-wrap"><table class="table"><thead><tr>${cols.map((c) => `<th scope="col" class="${c.num ?? isNum(c.key) ? 'num' : ''}">${esc(c.label)}</th>`).join('')}</tr></thead>
    <tbody>${rows.map((r) => `<tr>${cols.map((c) => {
      const v = r[c.key]; const n = c.num ?? isNum(c.key);
      const out = c.fmt ? c.fmt(v, r) : n && typeof v === 'number' ? esc(Math.abs(v) >= 1 || v === 0 ? new Intl.NumberFormat('en-IN', { maximumFractionDigits: 2 }).format(v) : v) : esc(v ?? '');
      return `<td class="${n ? 'num' : ''} ${c.cls || ''}">${out}</td>`;
    }).join('')}</tr>`).join('')}</tbody></table></div>`;
}

export function clientOptions(clients, selected, { all = false, allLabel = 'Sab clients' } = {}) {
  return (all ? `<option value="">${esc(allLabel)}</option>` : '') +
    clients.map((c) => `<option value="${c.id}" ${String(c.id) === String(selected ?? '') ? 'selected' : ''}>${esc(c.name)}</option>`).join('');
}

/** debounce */
export function debounce(fn, ms = 300) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }

/** Set a button into loading state, returns restore fn */
export function busy(btn, label = '') {
  if (!btn) return () => {};
  const old = btn.innerHTML; btn.disabled = true; btn.setAttribute('aria-busy', 'true');
  btn.innerHTML = `<span class="spin spin-s" aria-hidden="true"></span>${label ? ' ' + esc(label) : ''}`;
  return () => { btn.disabled = false; btn.removeAttribute('aria-busy'); btn.innerHTML = old; };
}
