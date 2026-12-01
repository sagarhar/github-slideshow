import { api, authUrl, todayISO, fmtTime } from '../api.js';
import { esc, icon, empty, errorBox, skeleton, debounce } from '../ui.js';

const ACTION_CLS = { approved: 'ok', posted: 'ok', created: 'info', checked: 'info', edited: 'info', rejected: 'muted', post_failed: 'danger', undo: 'warn', expired: 'muted', info: 'muted' };

export default async function log({ el, query }) {
  const date = query.date || todayISO();
  el.innerHTML = `<section class="card">
    <div class="toolbar">
      <label class="field field-inline"><span class="sr-only">Date</span><input type="date" id="lg-date" value="${esc(date)}" aria-label="Date"></label>
      <label class="field field-inline grow"><span class="sr-only">Filter</span><input type="search" id="lg-q" placeholder="Action / actor / detail filter"></label>
      <a class="btn btn-ghost btn-sm" id="lg-export" href="#" download>${icon('download')} Excel export</a>
    </div>
    <div id="lg-body">${skeleton(5)}</div></section>`;
  const body = el.querySelector('#lg-body');
  let rows = [];
  const paint = () => {
    const q = el.querySelector('#lg-q').value.toLowerCase();
    const r = rows.filter((x) => !q || JSON.stringify(x).toLowerCase().includes(q));
    body.innerHTML = r.length ? `<div class="table-wrap"><table class="table log-table"><thead><tr><th>Time</th><th>Action</th><th>Draft</th><th>Actor</th><th>Detail</th><th>Tally</th></tr></thead><tbody>
      ${r.map((x) => `<tr><td class="nowrap">${esc(fmtTime(x.created_at))}</td><td><span class="badge badge-${ACTION_CLS[x.action] || 'muted'}">${esc(x.action)}</span></td>
        <td>${x.draft_id ? `<a class="link" href="#/entries/${x.draft_id}">#${esc(x.draft_id)}</a>` : ''}</td><td>${esc(x.actor || '')}${x.model ? `<div class="muted small">${esc(x.model)}</div>` : ''}</td>
        <td class="wrap-cell">${esc(x.detail || '')}</td><td class="mono small">${esc(x.tally_voucher_no || '')}</td></tr>`).join('')}</tbody></table></div>`
      : empty('Is din koi activity nahi', '', 'log');
  };
  const load = async () => {
    const d = el.querySelector('#lg-date').value;
    el.querySelector('#lg-export').href = authUrl(`/api/log/export?date=${encodeURIComponent(d)}`);
    history.replaceState(null, '', `#/log?date=${d}`);
    body.innerHTML = skeleton(5);
    try { rows = await api('/log', { query: { date: d } }); paint(); } catch (e) { body.innerHTML = errorBox(e); }
  };
  el.querySelector('#lg-date').addEventListener('change', load);
  el.querySelector('#lg-q').addEventListener('input', debounce(paint, 150));
  el.addEventListener('click', (e) => { if (e.target.closest('[data-act=retry]')) load(); });
  load();
}
