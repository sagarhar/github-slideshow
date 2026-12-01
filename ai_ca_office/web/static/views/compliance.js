import { api, getClients, fmtDate, relDays, daysFromToday, currentFY, todayISO } from '../api.js';
import { esc, icon, toast, errorToast, empty, errorBox, skeleton, statusBadge, clientOptions, busy, agentResultHtml, modal, tableHtml } from '../ui.js';

const TABS = [['due', 'Due dates'], ['tasks', 'Tasks'], ['reco', 'GSTR-2B Reco']];

export default async function compliance({ el, query }) {
  let tab = TABS.some(([k]) => k === query.tab) ? query.tab : 'due';
  const clients = await getClients().catch(() => []);
  el.innerHTML = `<div class="tabs" role="tablist">${TABS.map(([k, l]) => `<button role="tab" class="tab-btn" data-tab="${k}" aria-selected="${k === tab}">${esc(l)}</button>`).join('')}</div><div id="body"></div>`;
  const body = el.querySelector('#body');
  const clientName = (cid) => clients.find((c) => String(c.id) === String(cid))?.name || '';

  const views = {
    async due() {
      body.innerHTML = `<section class="card">
        <div class="toolbar">
          <label class="field field-inline"><span class="sr-only">Client</span><select id="d-client" aria-label="Client">${clientOptions(clients, '', { all: true })}</select></label>
          <label class="field field-inline"><span class="sr-only">Days</span><select id="d-days" aria-label="Kitne din"><option value="7">7 din</option><option value="30" selected>30 din</option><option value="90">90 din</option></select></label>
          <span class="grow"></span>
          <button class="btn btn-ghost btn-sm" data-act="gen">${icon('compliance')} FY ke due dates banayein</button>
        </div><div id="due-list">${skeleton(4)}</div></section>`;
      const load = async () => {
        const box = body.querySelector('#due-list'); box.innerHTML = skeleton(4);
        try {
          const rows = await api('/due', { query: { days: body.querySelector('#d-days').value, client_id: body.querySelector('#d-client').value } });
          box.innerHTML = rows.length ? `<ul class="list">${rows.map((x) => {
            const n = daysFromToday(x.due_date); const urgent = n !== null && n <= 3 && x.status !== 'filed';
            return `<li class="list-row ${x.status === 'filed' ? 'dim' : ''}">
              <div class="date-chip ${urgent ? 'urgent' : ''}"><b>${esc(fmtDate(x.due_date).split(' ')[0])}</b><small>${esc(fmtDate(x.due_date).split(' ')[1] || '')}</small></div>
              <div class="grow"><div><strong>${esc(x.return_type)}</strong> <span class="muted">${esc(x.period || '')}</span> ${statusBadge(x.status)}</div>
                <div class="muted small">${esc(x.client_name || clientName(x.client_id))} · ${esc(relDays(x.due_date))}</div></div>
              ${x.status !== 'filed' ? `<button class="btn btn-ghost btn-sm" data-filed="${x.id}">${icon('check')} Filed</button>` : `<span class="muted small">${esc(x.filed_on ? fmtDate(x.filed_on) : '')}</span>`}
            </li>`;
          }).join('')}</ul>` : empty('Koi due date nahi', 'Client chunein aur "FY ke due dates banayein" dabaayein.', 'compliance');
        } catch (e) { box.innerHTML = errorBox(e); }
      };
      body.querySelector('#d-client').addEventListener('change', load);
      body.querySelector('#d-days').addEventListener('change', load);
      body.onclick = async (e) => {
        const b = e.target.closest('button'); if (!b) return;
        if (b.dataset.act === 'retry') load();
        if (b.dataset.filed) {
          const restore = busy(b);
          try { await api(`/due/${b.dataset.filed}`, { method: 'POST', body: { status: 'filed' } }); toast('Filed mark ho gaya ✓', 'success'); load(); } catch (ex) { restore(); errorToast(ex); }
        }
        if (b.dataset.act === 'gen') {
          const v = await modal({
            title: 'Due dates generate karein',
            body: `<label class="field"><span>Client</span><select name="client_id">${clientOptions(clients, body.querySelector('#d-client').value)}</select></label>
                   <label class="field"><span>Financial year</span><input name="fy" value="${currentFY()}" placeholder="2026-27"></label>
                   <p class="muted small">GSTR-1 (11th), GSTR-3B (20th), TDS quarterly, Advance tax, ITR — sab ban jayenge.</p>`,
            validate: (f) => (!f.client_id.value ? 'Client chunein' : !/^\d{4}-\d{2}$/.test(f.fy.value.trim()) ? 'FY format: 2026-27' : null),
            actions: [{ label: 'Cancel', value: null }, { label: 'Generate karein', cls: 'btn-primary', submit: true, value: (f) => ({ client_id: +f.client_id.value, fy: f.fy.value.trim() }) }],
          });
          if (!v) return;
          try { const r = await api('/due/generate', { method: 'POST', body: v }); toast(`${r?.created ?? r?.count ?? 'Due dates'} ${typeof (r?.created ?? r?.count) === 'number' ? 'due dates ban gaye' : 'ban gaye'} ✓`, 'success'); load(); } catch (ex) { errorToast(ex); }
        }
      };
      load();
    },

    async tasks() {
      body.innerHTML = `<section class="card">
        <form class="inline-form" id="task-form">
          <label class="field span-2"><span>Task *</span><input name="title" required placeholder="e.g. Sharma Traders GSTR-1 file karna"></label>
          <label class="field"><span>Kisko (staff)</span><input name="assignee" placeholder="Ramesh"></label>
          <label class="field"><span>Staff WhatsApp</span><input name="assignee_phone" inputmode="tel" placeholder="9198…"></label>
          <label class="field"><span>Deadline</span><input type="date" name="deadline" value="${todayISO()}"></label>
          <label class="field"><span>Client</span><select name="client_id">${clientOptions(clients, '', { all: true, allLabel: '—' })}</select></label>
          <button class="btn btn-primary" type="submit">${icon('plus')} Task jodein</button>
        </form></section>
        <section class="card"><div class="toolbar"><div class="seg" role="tablist">${[['open', 'Open'], ['done', 'Done']].map(([k, l], i) => `<button role="tab" class="seg-btn" data-tstatus="${k}" aria-selected="${i === 0}">${l}</button>`).join('')}</div></div><div id="task-list">${skeleton(3)}</div></section>`;
      let status = 'open';
      const load = async () => {
        const box = body.querySelector('#task-list'); box.innerHTML = skeleton(3);
        try {
          const rows = await api('/tasks', { query: { status } });
          box.innerHTML = rows.length ? `<ul class="list">${rows.map((t) => {
            const late = t.status === 'open' && daysFromToday(t.deadline) < 0;
            return `<li class="list-row ${t.status === 'done' ? 'dim' : ''}">
              ${t.status === 'open' ? `<button class="check-btn" data-done="${t.id}" aria-label="${esc(t.title)} done mark karein">${icon('check')}</button>` : `<span class="check-btn checked" aria-hidden="true">${icon('check')}</span>`}
              <div class="grow"><div><strong>${esc(t.title)}</strong></div>
              <div class="muted small">${esc([t.assignee, t.client_name || clientName(t.client_id)].filter(Boolean).join(' · '))}${t.deadline ? ` · <span class="${late ? 'bad-text' : ''}">${esc(fmtDate(t.deadline))} (${esc(relDays(t.deadline))})</span>` : ''}</div></div>
            </li>`;
          }).join('')}</ul>` : empty(status === 'open' ? 'Koi open task nahi 🎉' : 'Koi done task nahi', '', 'tasks');
        } catch (e) { box.innerHTML = errorBox(e); }
      };
      body.querySelector('#task-form').addEventListener('submit', async (e) => {
        e.preventDefault(); const f = e.target;
        if (!f.title.value.trim()) return toast('Task likhein', 'error');
        const restore = busy(f.querySelector('[type=submit]'));
        try {
          await api('/tasks', { method: 'POST', body: { title: f.title.value.trim(), assignee: f.assignee.value.trim(), assignee_phone: f.assignee_phone.value.trim(), deadline: f.deadline.value, client_id: f.client_id.value ? +f.client_id.value : null } });
          toast('Task jud gaya ✓', 'success'); f.title.value = ''; restore(); load();
        } catch (ex) { restore(); errorToast(ex); }
      });
      body.onclick = async (e) => {
        const b = e.target.closest('button'); if (!b) return;
        if (b.dataset.tstatus) { status = b.dataset.tstatus; body.querySelectorAll('[data-tstatus]').forEach((x) => x.setAttribute('aria-selected', String(x === b))); load(); }
        if (b.dataset.act === 'retry') load();
        if (b.dataset.done) { try { await api(`/tasks/${b.dataset.done}/done`, { method: 'POST' }); toast('Task done ✓', 'success'); load(); } catch (ex) { errorToast(ex); } }
      };
      load();
    },

    async reco() {
      const d = new Date(); d.setMonth(d.getMonth() - 1);
      const month = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;
      body.innerHTML = `<div class="grid-2">
        <section class="card"><form id="reco-form" class="stack">
          <p class="muted small">GSTR-2B (JSON/Excel) upload karein — books ki purchase entries se match karke Excel report banegi: Matched, Books-not-2B, 2B-not-Books, Amount diff.</p>
          <label class="field"><span>Client *</span><select name="client_id" required><option value="">— Client chunein —</option>${clientOptions(clients, '')}</select></label>
          <label class="field"><span>Month *</span><input type="month" name="month" value="${month}" required></label>
          <label class="field"><span>GSTR-2B file *</span><input type="file" name="file" accept=".json,.xlsx,.xls,application/json" required></label>
          <button class="btn btn-primary btn-lg" type="submit">${icon('compliance')} Reco chalayein</button>
        </form></section>
        <section class="card"><div class="card-head"><h2>Result</h2></div><div id="reco-out"><p class="muted">Reco ka summary aur Excel download link yahan aayega.</p></div></section></div>`;
      body.onclick = null;
      body.querySelector('#reco-form').addEventListener('submit', async (e) => {
        e.preventDefault(); const f = e.target;
        if (!f.client_id.value) return toast('Client chunein', 'error');
        if (!f.file.files[0]) return toast('2B file chunein', 'error');
        const fd = new FormData(); fd.append('file', f.file.files[0]); fd.append('client_id', f.client_id.value); fd.append('month', f.month.value);
        const restore = busy(f.querySelector('[type=submit]'), 'Match ho raha hai…');
        const out = body.querySelector('#reco-out');
        try {
          const r = await api('/reco', { method: 'POST', form: fd });
          const data = r?.data || {};
          const summaryRows = data.summary && typeof data.summary === 'object' && !Array.isArray(data.summary) ? Object.entries(data.summary).map(([k, v]) => ({ item: k, value: v })) : null;
          out.innerHTML = agentResultHtml(r) + (summaryRows ? tableHtml(summaryRows, [{ key: 'item', label: 'Item' }, { key: 'value', label: 'Value' }]) : '')
            + ['books_not_2b', 'not_in_2b', 'amount_diff'].filter((k) => Array.isArray(data[k]) && data[k].length).map((k) => `<details><summary>${esc(k.replace(/_/g, ' '))} (${data[k].length})</summary>${tableHtml(data[k].slice(0, 100))}</details>`).join('');
        } catch (ex) { out.innerHTML = agentResultHtml({ ok: false, text: ex.message }); }
        restore();
      });
    },
  };

  async function show(t) {
    tab = t;
    el.querySelectorAll('[data-tab]').forEach((b) => b.setAttribute('aria-selected', String(b.dataset.tab === t)));
    history.replaceState(null, '', `#/compliance?tab=${t}`);
    body.onclick = null;
    try { await views[t](); } catch (e) { body.innerHTML = errorBox(e, false); }
  }
  el.querySelector('.tabs').addEventListener('click', (e) => { const b = e.target.closest('[data-tab]'); if (b) show(b.dataset.tab); });
  show(tab);
}
