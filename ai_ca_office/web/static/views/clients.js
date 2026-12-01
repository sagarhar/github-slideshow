import { api, getClients, invalidateClients, validGSTIN, validPAN, STATES, currentFY, fmtDate, fmtDateTime, inr, fileUrl } from '../api.js';
import { esc, icon, modal, toast, errorToast, empty, errorBox, skeleton, statusBadge, confirmDialog, busy, debounce } from '../ui.js';

const TABS = [['parties', 'Parties'], ['memory', 'Ledger memory'], ['ledgers', 'Ledgers'], ['documents', 'Documents'], ['pending', 'Pending docs']];

export default async function clients(ctx) {
  const { el, params, query } = ctx;
  if (params[0]) return detail(ctx, params[0], query.tab || 'parties');
  return list(ctx);
}

function clientForm(c = {}) {
  const fy = c.fy || currentFY();
  return `<div class="form-grid">
    <label class="field span-2"><span>Client ka naam *</span><input name="name" required value="${esc(c.name || '')}" autocomplete="organization"></label>
    <label class="field"><span>GSTIN</span><input name="gstin" value="${esc(c.gstin || '')}" maxlength="15" autocapitalize="characters" spellcheck="false" class="mono" aria-describedby="gstin-msg"><small id="gstin-msg" class="hint"></small></label>
    <label class="field"><span>PAN</span><input name="pan" value="${esc(c.pan || '')}" maxlength="10" autocapitalize="characters" spellcheck="false" class="mono" aria-describedby="pan-msg"><small id="pan-msg" class="hint"></small></label>
    <label class="field span-2"><span>Tally company (exact naam)</span><input name="tally_company" value="${esc(c.tally_company || '')}" placeholder="Tally mein jo company naam hai"></label>
    <label class="field"><span>State</span><select name="state"><option value="">—</option>${[...new Set(Object.values(STATES))].sort().map((s) => `<option ${s === c.state ? 'selected' : ''}>${esc(s)}</option>`).join('')}</select></label>
    <label class="field"><span>Financial year</span><input name="fy" value="${esc(fy)}" pattern="\\d{4}-\\d{2}" placeholder="2026-27"></label>
    <label class="field span-2"><span>WhatsApp number</span><input name="whatsapp" value="${esc(c.whatsapp || '')}" inputmode="tel" placeholder="919812345678"><small class="hint">Country code ke saath, + ke bina</small></label>
  </div>`;
}

function wireClientForm(dlg) {
  const g = dlg.querySelector('[name=gstin]'); const p = dlg.querySelector('[name=pan]'); const st = dlg.querySelector('[name=state]');
  const gm = dlg.querySelector('#gstin-msg'); const pm = dlg.querySelector('#pan-msg');
  const check = () => {
    const v = g.value.trim().toUpperCase(); g.value = v;
    if (!v) { gm.textContent = ''; g.removeAttribute('aria-invalid'); return; }
    if (v.length < 15) { gm.textContent = `${v.length}/15`; gm.className = 'hint'; return; }
    const ok = validGSTIN(v);
    gm.textContent = ok ? `✓ Valid · ${STATES[v.slice(0, 2)] || ''}` : '✗ GSTIN checksum galat hai';
    gm.className = 'hint ' + (ok ? 'ok-text' : 'bad-text');
    g.setAttribute('aria-invalid', String(!ok));
    if (ok) {
      if (!p.value) { p.value = v.slice(2, 12); checkPan(); }
      if (!st.value && STATES[v.slice(0, 2)]) st.value = STATES[v.slice(0, 2)];
    }
  };
  const checkPan = () => {
    const v = p.value.trim().toUpperCase(); p.value = v;
    if (!v) { pm.textContent = ''; return; }
    const ok = validPAN(v);
    pm.textContent = ok ? '✓' : '✗ Format: ABCDE1234F'; pm.className = 'hint ' + (ok ? 'ok-text' : 'bad-text');
  };
  g.addEventListener('input', check); p.addEventListener('input', checkPan); check(); checkPan();
}

function validateClient(f) {
  if (!f.name.value.trim()) return 'Client ka naam zaroori hai';
  const g = f.gstin.value.trim();
  if (g && !validGSTIN(g)) return 'GSTIN galat hai (checksum match nahi)';
  const p = f.pan.value.trim();
  if (p && !validPAN(p)) return 'PAN format galat hai';
  if (f.fy.value && !/^\d{4}-\d{2}$/.test(f.fy.value.trim())) return 'FY format: 2026-27';
  return null;
}
const formData = (f) => Object.fromEntries(['name', 'gstin', 'pan', 'tally_company', 'state', 'fy', 'whatsapp'].map((k) => [k, f[k].value.trim()]));

export async function editClient(c) {
  const data = await modal({
    title: c?.id ? 'Client edit karein' : 'Naya client', body: clientForm(c || {}), wide: true, onOpen: wireClientForm, validate: validateClient,
    actions: [{ label: 'Cancel', value: null }, { label: c?.id ? 'Save karein' : 'Client jodein', cls: 'btn-primary', submit: true, value: formData }],
  });
  if (!data) return null;
  try {
    const r = c?.id ? await api(`/clients/${c.id}`, { method: 'PUT', body: data }) : await api('/clients', { method: 'POST', body: data });
    invalidateClients();
    toast(c?.id ? 'Client update ho gaya ✓' : 'Client jud gaya ✓', 'success');
    return r;
  } catch (e) { errorToast(e); return null; }
}

async function list({ el, go }) {
  let all = [];
  let active = null;
  el.innerHTML = `<div class="toolbar"><label class="field field-inline grow"><span class="sr-only">Search</span><input type="search" id="q" placeholder="Client / GSTIN search karein"></label>
    <button class="btn btn-primary" data-act="add">${icon('plus')} Naya client</button></div><div id="list">${skeleton(4)}</div>`;
  const listEl = el.querySelector('#list');
  const paint = () => {
    const q = el.querySelector('#q').value.trim().toLowerCase();
    const rows = all.filter((c) => !q || `${c.name} ${c.gstin || ''} ${c.tally_company || ''}`.toLowerCase().includes(q));
    if (!all.length) { listEl.innerHTML = empty('Abhi koi client nahi', 'Pehla client jodein — naam, GSTIN, Tally company.', 'clients'); return; }
    if (!rows.length) { listEl.innerHTML = empty('Koi match nahi'); return; }
    listEl.innerHTML = `<ul class="cards">${rows.map((c) => `<li class="card client-card">
      <a class="grow client-link" href="#/clients/${c.id}"><div class="client-name">${esc(c.name)} ${String(c.id) === String(active) ? '<span class="badge badge-ok">Active</span>' : ''}</div>
        <div class="muted small mono">${esc(c.gstin || 'GSTIN nahi')}</div>
        <div class="muted small">${esc([c.state, c.tally_company, c.fy && 'FY ' + c.fy].filter(Boolean).join(' · '))}</div></a>
      <div class="row gap-s">
        ${String(c.id) === String(active) ? '' : `<button class="btn btn-ghost btn-sm" data-activate="${c.id}">Active karein</button>`}
        <button class="icon-btn" data-edit="${c.id}" aria-label="${esc(c.name)} edit karein">${icon('edit')}</button>
      </div></li>`).join('')}</ul>`;
  };
  async function load() {
    try {
      const [cl, d] = await Promise.all([getClients(true), api('/dashboard').catch(() => null)]);
      all = cl; active = d?.active_client?.id ?? null; paint();
    } catch (e) { listEl.innerHTML = errorBox(e); }
  }
  el.querySelector('#q').addEventListener('input', debounce(paint, 150));
  el.addEventListener('click', async (e) => {
    const b = e.target.closest('button'); if (!b) return;
    if (b.dataset.act === 'add') { const r = await editClient(); if (r) load(); }
    if (b.dataset.act === 'retry') load();
    if (b.dataset.edit) { const r = await editClient(all.find((c) => String(c.id) === b.dataset.edit)); if (r) load(); }
    if (b.dataset.activate) {
      const restore = busy(b);
      try { await api(`/clients/${b.dataset.activate}/activate`, { method: 'POST' }); toast('Active client set ✓', 'success'); load(); } catch (ex) { restore(); errorToast(ex); }
    }
  });
  await load();
}

// ------------------------------------------------------------------ detail
async function detail({ el, go }, id, tab) {
  el.innerHTML = skeleton(2);
  let client;
  try {
    const cl = await getClients(true);
    client = cl.find((c) => String(c.id) === String(id));
    if (!client) throw new Error('Client nahi mila');
  } catch (e) { el.innerHTML = `<a class="back" href="#/clients">${icon('back')} Clients</a>` + errorBox(e, false); return; }

  el.innerHTML = `
    <a class="back" href="#/clients">${icon('back')} Clients</a>
    <section class="card detail-head">
      <div class="entry-main client-head"><div class="grow"><h2 class="client-name">${esc(client.name)}</h2>
        <div class="muted small mono">${esc(client.gstin || '')}${client.pan ? ' · PAN ' + esc(client.pan) : ''}</div>
        <div class="muted small">${esc([client.state, client.tally_company && 'Tally: ' + client.tally_company, client.fy && 'FY ' + client.fy, client.whatsapp && '📱 ' + client.whatsapp].filter(Boolean).join(' · '))}</div></div>
        <div class="row gap-s"><button class="btn btn-ghost btn-sm" data-act="activate">Active karein</button><button class="btn btn-ghost btn-sm" data-act="edit">${icon('edit')} Edit</button></div></div>
    </section>
    <div class="tabs" role="tablist">${TABS.map(([k, l]) => `<button role="tab" class="tab-btn" data-tab="${k}" aria-selected="${k === tab}">${esc(l)}</button>`).join('')}</div>
    <section class="card" id="tab-body" role="tabpanel"></section>`;
  const body = el.querySelector('#tab-body');

  const loaders = {
    async parties() {
      const rows = await api('/parties', { query: { client_id: id } });
      body.innerHTML = `<form class="inline-form" id="party-form">
          <label class="field"><span>Naam *</span><input name="name" required></label>
          <label class="field"><span>Phone (WhatsApp)</span><input name="phone" inputmode="tel" placeholder="919812345678"></label>
          <label class="field"><span>GSTIN</span><input name="gstin" maxlength="15" class="mono" autocapitalize="characters"></label>
          <label class="field"><span>Role</span><select name="role"><option value="party">Party</option><option value="client_contact">Client contact</option><option value="staff">Staff</option></select></label>
          <button class="btn btn-primary" type="submit">${icon('plus')} Jodein</button></form>
        ${rows.length ? `<div class="table-wrap"><table class="table"><thead><tr><th>Naam</th><th>Phone</th><th>GSTIN</th><th>Role</th><th><span class="sr-only">Action</span></th></tr></thead><tbody>
          ${rows.map((p) => `<tr><td>${esc(p.name)}</td><td class="mono">${esc(p.phone || '')}</td><td class="mono">${esc(p.gstin || '')}</td><td>${esc(p.role || '')}</td>
          <td><button class="icon-btn icon-btn-s" data-del-party="${p.id}" aria-label="${esc(p.name)} hatayein">${icon('trash')}</button></td></tr>`).join('')}</tbody></table></div>`
          : empty('Koi party nahi', 'Jo log WhatsApp par bills bhejte hain unka number yahan jodein — bill seedha is client mein jayega.', 'clients')}`;
      body.querySelector('#party-form').addEventListener('submit', async (e) => {
        e.preventDefault(); const f = e.target;
        if (!f.name.value.trim()) return toast('Naam daalein', 'error');
        if (f.gstin.value.trim() && !validGSTIN(f.gstin.value)) return toast('GSTIN galat hai', 'error');
        try { await api('/parties', { method: 'POST', body: { client_id: +id, name: f.name.value.trim(), phone: f.phone.value.trim(), gstin: f.gstin.value.trim().toUpperCase(), pan: '', role: f.role.value } }); toast('Party jud gayi ✓', 'success'); show('parties'); } catch (ex) { errorToast(ex); }
      });
    },
    async memory() {
      const rows = await api('/ledger-map', { query: { client_id: id } });
      body.innerHTML = `<p class="muted small">AI ki yaaddasht: "is party / narration ke liye ye ledger". Approve karte waqt bhi seekhta hai.</p>
        <form class="inline-form" id="map-form">
          <label class="field"><span>Pattern (party / narration)</span><input name="pattern" required placeholder="e.g. airtel"></label>
          <label class="field"><span>Tally ledger</span><input name="ledger" required list="map-ledgers" placeholder="e.g. Telephone Expenses"></label>
          <label class="field"><span>Kind</span><select name="kind"><option value="party">Party</option><option value="narration">Narration</option><option value="expense">Expense</option></select></label>
          <button class="btn btn-primary" type="submit">${icon('plus')} Yaad rakhein</button></form>
        <datalist id="map-ledgers"></datalist>
        ${rows.length ? `<div class="table-wrap"><table class="table"><thead><tr><th>Pattern</th><th>Ledger</th><th>Kind</th><th><span class="sr-only">Action</span></th></tr></thead><tbody>
          ${rows.map((m) => `<tr><td>${esc(m.pattern)}</td><td>${esc(m.ledger)}</td><td>${esc(m.kind)}</td><td><button class="icon-btn icon-btn-s" data-del-map="${m.id}" aria-label="Mapping hatayein">${icon('trash')}</button></td></tr>`).join('')}</tbody></table></div>`
          : empty('Ledger memory khaali hai', 'Approve/edit karte hi AI yahan mappings seekhega.', 'db')}`;
      api('/ledgers', { query: { client_id: id } }).then((r) => { const dl = body.querySelector('#map-ledgers'); if (dl) dl.innerHTML = (r?.ledgers || []).map((l) => `<option value="${esc(l.name)}">`).join(''); }).catch(() => {});
      body.querySelector('#map-form').addEventListener('submit', async (e) => {
        e.preventDefault(); const f = e.target;
        if (!f.pattern.value.trim() || !f.ledger.value.trim()) return toast('Pattern aur ledger dono bharein', 'error');
        try { await api('/ledger-map', { method: 'POST', body: { client_id: +id, pattern: f.pattern.value.trim().toLowerCase(), ledger: f.ledger.value.trim(), kind: f.kind.value } }); toast('Yaad rakh liya ✓', 'success'); show('memory'); } catch (ex) { errorToast(ex); }
      });
    },
    async ledgers(refresh = false) {
      body.innerHTML = skeleton(4);
      const r = await api('/ledgers', { query: { client_id: id, refresh: refresh ? 1 : undefined } });
      const ls = r?.ledgers || [];
      body.innerHTML = `<div class="toolbar"><div class="grow"><strong>${esc(r?.company || client.tally_company || '')}</strong> <span class="muted small">${ls.length} ledgers</span></div>
        <label class="field field-inline"><span class="sr-only">Filter</span><input type="search" id="lq" placeholder="Ledger search"></label>
        <button class="btn btn-ghost btn-sm" data-act="refresh-ledgers">${icon('refresh')} Tally se refresh</button></div>
        <div id="ltable"></div>`;
      const paint = () => {
        const q = body.querySelector('#lq').value.toLowerCase();
        const rows = ls.filter((l) => !q || `${l.name} ${l.parent}`.toLowerCase().includes(q));
        body.querySelector('#ltable').innerHTML = rows.length ? `<div class="table-wrap"><table class="table"><thead><tr><th>Ledger</th><th>Group</th><th class="num">Closing</th></tr></thead><tbody>
          ${rows.slice(0, 500).map((l) => `<tr><td>${esc(l.name)}</td><td class="muted">${esc(l.parent || '')}</td><td class="num">${l.closing != null ? esc(inr(l.closing)) : ''}</td></tr>`).join('')}</tbody></table></div>` : empty('Koi ledger nahi mila');
      };
      body.querySelector('#lq').addEventListener('input', debounce(paint, 120)); paint();
    },
    async documents() {
      const rows = await api('/documents', { query: { client_id: id } });
      body.innerHTML = rows.length ? `<div class="table-wrap"><table class="table"><thead><tr><th>Date</th><th>Kind</th><th>Source</th><th>Status</th><th>File</th></tr></thead><tbody>
        ${rows.map((d) => `<tr><td>${esc(fmtDateTime(d.created_at))}</td><td>${esc(d.kind || '')}</td><td>${esc(d.source || '')}${d.sender ? `<div class="muted small">${esc(d.sender)}</div>` : ''}</td><td>${statusBadge(d.status)}${d.note ? `<div class="muted small">${esc(d.note)}</div>` : ''}</td>
        <td>${d.file_path ? `<a class="link" href="${fileUrl(d.file_path)}" target="_blank" rel="noopener">${esc(String(d.file_path).split(/[\\/]/).pop())}</a>` : ''}</td></tr>`).join('')}</tbody></table></div>`
        : empty('Koi document nahi', 'WhatsApp ya upload se aaye bills yahan dikhenge.', 'file');
    },
    async pending() {
      const [rows, parties] = await Promise.all([api('/pending-docs', { query: { client_id: id } }), api('/parties', { query: { client_id: id } }).catch(() => [])]);
      const m = new Date(); const month = `${m.getFullYear()}-${String(m.getMonth() + 1).padStart(2, '0')}`;
      body.innerHTML = `<form class="inline-form" id="pd-form">
          <label class="field"><span>Party</span><select name="party_id"><option value="">—</option>${parties.map((p) => `<option value="${p.id}">${esc(p.name)}</option>`).join('')}</select></label>
          <label class="field"><span>Month</span><input type="month" name="month" value="${month}"></label>
          <label class="field"><span>Document</span><input name="doc_type" placeholder="purchase bills / bank statement" required></label>
          <button class="btn btn-primary" type="submit">${icon('plus')} Jodein</button></form>
        ${rows.length ? `<div class="table-wrap"><table class="table"><thead><tr><th>Party</th><th>Month</th><th>Document</th><th>Status</th><th>Last reminder</th></tr></thead><tbody>
          ${rows.map((r) => `<tr><td>${esc(r.party_name || r.party || r.party_id || '')}</td><td>${esc(r.month || '')}</td><td>${esc(r.doc_type || '')}</td><td>${statusBadge(r.status)}</td><td>${esc(r.last_reminder_at ? fmtDateTime(r.last_reminder_at) : '—')}</td></tr>`).join('')}</tbody></table></div>`
          : empty('Koi pending document nahi', 'Jin parties se documents aane baaki hain unhe yahan track karein.', 'clock')}`;
      body.querySelector('#pd-form').addEventListener('submit', async (e) => {
        e.preventDefault(); const f = e.target;
        if (!f.doc_type.value.trim()) return toast('Document type bharein', 'error');
        try { await api('/pending-docs', { method: 'POST', body: { client_id: +id, party_id: f.party_id.value ? +f.party_id.value : null, month: f.month.value, doc_type: f.doc_type.value.trim() } }); toast('Jud gaya ✓', 'success'); show('pending'); } catch (ex) { errorToast(ex); }
      });
    },
  };

  async function show(t, ...args) {
    tab = t;
    el.querySelectorAll('[data-tab]').forEach((b) => b.setAttribute('aria-selected', String(b.dataset.tab === t)));
    history.replaceState(null, '', `#/clients/${id}?tab=${t}`);
    body.innerHTML = skeleton(3);
    try { await loaders[t](...args); } catch (e) { body.innerHTML = errorBox(e); }
  }

  el.addEventListener('click', async (e) => {
    const b = e.target.closest('button'); if (!b) return;
    if (b.dataset.tab) show(b.dataset.tab);
    if (b.dataset.act === 'retry') show(tab);
    if (b.dataset.act === 'refresh-ledgers') show('ledgers', true);
    if (b.dataset.act === 'edit') { const r = await editClient(client); if (r) window.dispatchEvent(new HashChangeEvent('hashchange')); }
    if (b.dataset.act === 'activate') { try { await api(`/clients/${id}/activate`, { method: 'POST' }); toast(`${client.name} ab active client hai ✓`, 'success'); } catch (ex) { errorToast(ex); } }
    if (b.dataset.delParty) { if (await confirmDialog('Party hatayein?', 'Ye party list se hat jayegi.', { danger: true, okLabel: 'Hatayein' })) { try { await api(`/parties/${b.dataset.delParty}`, { method: 'DELETE' }); show('parties'); } catch (ex) { errorToast(ex); } } }
    if (b.dataset.delMap) { if (await confirmDialog('Mapping hatayein?', 'AI ye mapping bhool jayega.', { danger: true, okLabel: 'Hatayein' })) { try { await api(`/ledger-map/${b.dataset.delMap}`, { method: 'DELETE' }); show('memory'); } catch (ex) { errorToast(ex); } } }
  });
  show(tab);
}
