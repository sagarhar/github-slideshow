import { api, getClients, currentFY, todayISO, inr } from '../api.js';
import { esc, icon, toast, clientOptions, busy, agentResultHtml, tableHtml, empty } from '../ui.js';

const KINDS = [
  ['balances', 'Cash / Bank balances', 'Cash aur bank ka closing'],
  ['outstanding', 'Outstanding', 'Top debtors / creditors'],
  ['ledger', 'Ledger statement', 'Ek ledger ki entries dates ke beech'],
  ['ledgers', 'Sab ledgers', 'Closing ke saath list'],
  ['monthly', 'Monthly sales/purchase', 'Mahine-wise totals'],
];

function moneyCols(rows) {
  const keys = Object.keys(rows[0] || {}).filter((k) => rows.every((r) => r[k] === null || typeof r[k] !== 'object'));
  return keys.map((k) => {
    const money = /amount|closing|balance|debit|credit|dr|cr|total|sales|purchase|opening|value/i.test(k) && rows.every((r) => r[k] == null || r[k] === '' || typeof r[k] === 'number');
    return { key: k, label: k.replace(/_/g, ' '), num: money || undefined, fmt: money ? (v) => (v == null || v === '' ? '' : esc(inr(v))) : undefined };
  });
}

/** Render every table-like piece of AgentResult.data */
export function dataTables(data) {
  if (!data || typeof data !== 'object') return '';
  let out = '';
  const scalars = Object.entries(data).filter(([, v]) => v !== null && typeof v !== 'object');
  if (scalars.length) out += `<dl class="kv">${scalars.map(([k, v]) => `<div><dt>${esc(k.replace(/_/g, ' '))}</dt><dd>${typeof v === 'number' && /amount|closing|balance|total|sum/i.test(k) ? esc(inr(v)) : esc(v)}</dd></div>`).join('')}</dl>`;
  for (const [k, v] of Object.entries(data)) {
    if (Array.isArray(v) && v.length && typeof v[0] === 'object') out += `<h3 class="sub">${esc(k.replace(/_/g, ' '))} <span class="muted small">(${v.length})</span></h3>${tableHtml(v, moneyCols(v))}`;
    else if (Array.isArray(v) && v.length) out += `<h3 class="sub">${esc(k.replace(/_/g, ' '))}</h3><p>${v.map(esc).join(', ')}</p>`;
    else if (v && typeof v === 'object' && !Array.isArray(v)) out += `<h3 class="sub">${esc(k.replace(/_/g, ' '))}</h3>${dataTables(v)}`;
  }
  return out;
}

export default async function reports({ el }) {
  const [clients, dash] = await Promise.all([getClients().catch(() => []), api('/dashboard').catch(() => null)]);
  const fy = currentFY();
  el.innerHTML = `
    <section class="card">
      <form id="rep-form" class="form-grid rep-form">
        <label class="field"><span>Client</span><select name="client_id">${clientOptions(clients, dash?.active_client?.id, { all: true, allLabel: 'Active client' })}</select></label>
        <label class="field"><span>Report</span><select name="kind">${KINDS.map(([k, l]) => `<option value="${k}">${esc(l)}</option>`).join('')}</select></label>
        <label class="field ledger-only" hidden><span>Ledger naam *</span><input name="ledger" list="rep-ledgers" placeholder="e.g. HDFC Bank"></label>
        <label class="field dates"><span>From</span><input type="date" name="from" value="${fy.slice(0, 4)}-04-01"></label>
        <label class="field dates"><span>To</span><input type="date" name="to" value="${todayISO()}"></label>
        <div class="field field-end"><button class="btn btn-primary" type="submit">${icon('reports')} Report banayein</button></div>
      </form>
      <p class="muted small" id="kind-hint">${esc(KINDS[0][2])}</p>
      <datalist id="rep-ledgers"></datalist>
    </section>
    <section class="card" id="rep-out">${empty('Report chunein aur "Report banayein" dabaayein', 'Numbers Tally se seedhe aate hain — AI sirf summary likhta hai.', 'reports')}</section>`;

  const f = el.querySelector('#rep-form');
  const out = el.querySelector('#rep-out');
  const sync = () => {
    const k = f.kind.value;
    el.querySelector('.ledger-only').hidden = k !== 'ledger';
    el.querySelectorAll('.dates').forEach((d) => { d.hidden = !['ledger', 'monthly'].includes(k); });
    el.querySelector('#kind-hint').textContent = KINDS.find((x) => x[0] === k)[2];
  };
  const loadLedgers = () => api('/ledgers', { query: { client_id: f.client_id.value } }).then((r) => {
    el.querySelector('#rep-ledgers').innerHTML = (r?.ledgers || []).map((l) => `<option value="${esc(l.name)}">`).join('');
  }).catch(() => {});
  f.kind.addEventListener('change', sync); f.client_id.addEventListener('change', loadLedgers);
  sync(); loadLedgers();

  f.addEventListener('submit', async (e) => {
    e.preventDefault();
    const k = f.kind.value;
    if (k === 'ledger' && !f.ledger.value.trim()) { toast('Ledger naam daalein', 'error'); f.ledger.focus(); return; }
    const restore = busy(f.querySelector('[type=submit]'), 'Ban raha hai…');
    out.innerHTML = '<div class="loading"><span class="spin"></span><span>Tally se data aa raha hai…</span></div>';
    try {
      const q = { client_id: f.client_id.value };
      if (k === 'ledger') q.ledger = f.ledger.value.trim();
      if (['ledger', 'monthly'].includes(k)) { q.from = f.from.value; q.to = f.to.value; }
      const r = await api(`/reports/${k}`, { query: q });
      out.innerHTML = `<div class="card-head"><h2>${esc(KINDS.find((x) => x[0] === k)[1])}</h2></div>${agentResultHtml(r)}${dataTables(r?.data)}`;
    } catch (ex) { out.innerHTML = agentResultHtml({ ok: false, text: ex.message }); }
    restore();
  });
}
