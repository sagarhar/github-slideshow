import { api, getClients, inr, num, fmtDate, fmtDateTime, countdown } from '../api.js';
import { esc, icon, errorBox, skeleton, empty, toast, errorToast, statusBadge, busy, confirmDialog, promptDialog, typeYesDialog, agentResultHtml, clientOptions, richText, modal } from '../ui.js';

const FILTERS = [
  ['awaiting_approval', 'Approval baaki'],
  ['checker_failed', 'Checker fail'],
  ['posted', 'Posted'],
  ['rejected', 'Rejected'],
  ['', 'Sab'],
];

export default async function entries(ctx) {
  if (ctx.params[0]) return detail(ctx, ctx.params[0]);
  return list(ctx);
}

function checkerLine(d) {
  const cr = d.checker_result || {};
  const issues = cr.issues || [];
  if (cr.passed === undefined && !issues.length) return '<span class="muted small">Checker pending</span>';
  if (cr.passed) return `<span class="ok-text small">✅ Checker pass${issues.length ? ` · ${issues.length} note` : ''}</span>`;
  return `<span class="bad-text small">❌ ${esc(issues[0] || 'Checker fail')}${issues.length > 1 ? ` (+${issues.length - 1})` : ''}</span>`;
}

function expiryChip(d) {
  if (!['awaiting_approval', 'checker_failed', 'draft'].includes(d.status) || !d.expires_at) return '';
  const c = countdown(d.expires_at); if (!c) return '';
  return `<span class="chip ${c.urgent ? 'chip-urgent' : ''}" data-expires="${esc(d.expires_at)}" title="Approval expiry">${icon('clock')}<span>${esc(c.text)}</span></span>`;
}

async function list({ el, query, go, refreshBadges }) {
  let status = query.status ?? 'awaiting_approval';
  let clientId = query.client_id || '';
  let alive = true;
  const clients = await getClients().catch(() => []);

  el.innerHTML = `
    <div class="toolbar">
      <div class="seg" role="tablist" aria-label="Status filter">${FILTERS.map(([k, l]) => `<button role="tab" class="seg-btn" data-status="${k}" aria-selected="${k === status}">${esc(l)}</button>`).join('')}</div>
      <label class="field field-inline"><span class="sr-only">Client</span><select id="f-client" aria-label="Client filter">${clientOptions(clients, clientId, { all: true })}</select></label>
      <button class="icon-btn" data-act="reload" aria-label="Refresh" title="Refresh">${icon('refresh')}</button>
    </div>
    <div id="list"></div>`;
  const listEl = el.querySelector('#list');

  async function load(showSkel = true) {
    if (showSkel) listEl.innerHTML = skeleton(4);
    try {
      const rows = await api('/drafts', { query: { status, client_id: clientId } });
      if (!alive) return;
      if (!rows.length) {
        listEl.innerHTML = empty(status === 'awaiting_approval' ? 'Koi entry approval ke liye baaki nahi 🎉' : 'Koi entry nahi mili', 'WhatsApp par bill aate hi AI yahan draft bana dega. <a href="#/upload">Bill bhejein →</a>', 'entries');
        return;
      }
      listEl.innerHTML = `<ul class="cards">${rows.map((d) => {
        const v = d.voucher || {};
        return `<li><a class="entry-card card" href="#/entries/${d.id}">
          <div class="entry-top"><span class="vtype vtype-${esc((d.voucher_type || v.voucher_type || '').toLowerCase())}">${esc(d.voucher_type || v.voucher_type || '?')}</span>
            <span class="muted small">#${d.id}</span>${statusBadge(d.status)}${d.needs_big_confirm ? '<span class="badge badge-danger" title="Bada amount — YES confirm">Bada amount</span>' : ''}</div>
          <div class="entry-main"><div class="grow"><div class="entry-party">${esc(v.party || v.narration || '—')}</div>
            <div class="muted small">${esc(d.client_name || '')}${v.date ? ' · ' + esc(fmtDate(v.date)) : ''}${v.voucher_no ? ' · ' + esc(v.voucher_no) : ''}</div></div>
            <div class="entry-amt">${esc(inr(d.amount))}</div></div>
          <div class="entry-foot">${checkerLine(d)}${expiryChip(d)}</div>
        </a></li>`;
      }).join('')}</ul>`;
    } catch (e) {
      if (!alive) return;
      listEl.innerHTML = errorBox(e);
    }
  }

  el.addEventListener('click', (e) => {
    const s = e.target.closest('[data-status]');
    if (s) {
      status = s.dataset.status;
      el.querySelectorAll('[data-status]').forEach((b) => b.setAttribute('aria-selected', String(b === s)));
      history.replaceState(null, '', `#/entries?status=${status}${clientId ? '&client_id=' + clientId : ''}`);
      load();
    }
    if (e.target.closest('[data-act=reload]') || e.target.closest('[data-act=retry]')) { load(); refreshBadges?.(); }
  });
  el.querySelector('#f-client').addEventListener('change', (e) => { clientId = e.target.value; load(); });

  await load();
  const t1 = setInterval(() => el.querySelectorAll('[data-expires]').forEach((c) => {
    const x = countdown(c.dataset.expires); if (x) { c.querySelector('span').textContent = x.text; c.classList.toggle('chip-urgent', x.urgent); }
  }), 30000);
  const t2 = setInterval(() => { if (document.visibilityState === 'visible') load(false); }, 20000);
  return () => { alive = false; clearInterval(t1); clearInterval(t2); };
}

// ------------------------------------------------------------------ detail
async function detail({ el, go, refreshBadges }, id) {
  let alive = true;
  let draft = null;
  let lines = [];
  let dirty = false;
  let ledgerNames = [];
  let timer;

  async function load() {
    el.innerHTML = skeleton(3);
    try {
      draft = await api(`/drafts/${encodeURIComponent(id)}`);
    } catch (e) {
      el.innerHTML = `<a class="back" href="#/entries">${icon('back')} Entries</a>` + errorBox(e);
      el.querySelector('[data-act=retry]')?.addEventListener('click', load);
      return;
    }
    if (!alive) return;
    const v = draft.voucher || {};
    lines = (v.lines || []).map((l) => ({ ledger: l.ledger || '', dr: +l.dr || 0, cr: +l.cr || 0 }));
    dirty = false;
    paint();
    if (draft.client_id && !ledgerNames.length) {
      api('/ledgers', { query: { client_id: draft.client_id } }).then((r) => {
        ledgerNames = (r?.ledgers || []).map((x) => x.name);
        const dl = el.querySelector('#ledger-list');
        if (dl) dl.innerHTML = ledgerNames.map((n) => `<option value="${esc(n)}"></option>`).join('');
      }).catch(() => {});
    }
  }

  const editable = () => ['awaiting_approval', 'checker_failed', 'draft'].includes(draft.status);

  function totals() {
    const dr = lines.reduce((s, l) => s + (+l.dr || 0), 0);
    const cr = lines.reduce((s, l) => s + (+l.cr || 0), 0);
    return { dr: Math.round(dr * 100) / 100, cr: Math.round(cr * 100) / 100 };
  }

  function linesHtml() {
    const ed = editable();
    const t = totals();
    const diff = Math.round((t.dr - t.cr) * 100) / 100;
    const unmatched = new Set(draft.voucher?.unmatched_ledgers || []);
    return `<div class="table-wrap"><table class="table drcr">
      <thead><tr><th scope="col">Ledger</th><th scope="col" class="num">Dr (₹)</th><th scope="col" class="num">Cr (₹)</th>${ed ? '<th scope="col"><span class="sr-only">Hatayein</span></th>' : ''}</tr></thead>
      <tbody>${lines.map((l, i) => ed ? `<tr>
          <td><input class="cell-in ${unmatched.has(l.ledger) ? 'warn-in' : ''}" list="ledger-list" data-i="${i}" data-k="ledger" value="${esc(l.ledger)}" aria-label="Ledger line ${i + 1}"></td>
          <td class="num"><input class="cell-in num" inputmode="decimal" data-i="${i}" data-k="dr" placeholder="Dr" value="${l.dr ? l.dr : ''}" aria-label="Debit line ${i + 1}"></td>
          <td class="num"><input class="cell-in num" inputmode="decimal" data-i="${i}" data-k="cr" placeholder="Cr" value="${l.cr ? l.cr : ''}" aria-label="Credit line ${i + 1}"></td>
          <td><button class="icon-btn icon-btn-s" data-act="del-line" data-i="${i}" aria-label="Line ${i + 1} hatayein">${icon('trash')}</button></td></tr>`
        : `<tr><td>${esc(l.ledger)}${unmatched.has(l.ledger) ? ' <span class="badge badge-warn">Tally mein nahi</span>' : ''}</td><td class="num">${esc(num(l.dr))}</td><td class="num">${esc(num(l.cr))}</td></tr>`).join('')}
      </tbody>
      <tfoot><tr><th scope="row">Total</th><td class="num"><strong>${esc(num(t.dr) || '0.00')}</strong></td><td class="num"><strong>${esc(num(t.cr) || '0.00')}</strong></td>${ed ? '<td></td>' : ''}</tr>
      ${diff ? `<tr class="diff-row"><th scope="row">Difference</th><td colspan="${ed ? 3 : 2}" class="bad-text">${esc(inr(Math.abs(diff)))} ${diff > 0 ? 'Dr zyada' : 'Cr zyada'} — Dr aur Cr barabar hone chahiye</td></tr>` : ''}</tfoot>
    </table></div>
    ${ed ? `<div class="row gap-s wrap"><button class="btn btn-ghost btn-sm" data-act="add-line">${icon('plus')} Line jodein</button>
      <button class="btn btn-primary btn-sm" data-act="save" ${dirty ? '' : 'disabled'}>${icon('check')} Save + re-check</button>
      ${dirty ? '<span class="muted small">Unsaved changes</span>' : ''}</div>` : ''}`;
  }

  function paint() {
    const d = draft; const v = d.voucher || {};
    const cr = d.checker_result || {};
    const c = d.expires_at ? countdown(d.expires_at) : null;
    const items = v.items || [];
    el.innerHTML = `
      <a class="back" href="#/entries">${icon('back')} Entries</a>
      <section class="card detail-head">
        <div class="entry-top"><span class="vtype vtype-${esc((d.voucher_type || '').toLowerCase())}">${esc(d.voucher_type || v.voucher_type || '?')}</span><span class="muted small">#${d.id}</span>${statusBadge(d.status)}
          ${d.needs_big_confirm ? '<span class="badge badge-danger">Bada amount — YES chahiye</span>' : ''}
          ${c && editable() ? `<span class="chip ${c.urgent ? 'chip-urgent' : ''}" id="exp-chip">${icon('clock')}<span>${esc(c.text)}</span></span>` : ''}</div>
        <div class="entry-main"><div class="grow"><h2 class="entry-party">${esc(v.party || '—')}</h2>
          <div class="muted">${esc(d.client_name || '')}</div></div><div class="entry-amt big">${esc(inr(d.amount))}</div></div>
        <dl class="kv">
          <div><dt>Date</dt><dd>${esc(fmtDate(v.date))}</dd></div>
          <div><dt>Ref / Invoice</dt><dd>${esc(v.voucher_no || '—')}</dd></div>
          ${v.gstin ? `<div><dt>Party GSTIN</dt><dd class="mono">${esc(v.gstin)}</dd></div>` : ''}
          ${v.place_of_supply ? `<div><dt>Place of supply</dt><dd>${esc(v.place_of_supply)}</dd></div>` : ''}
          ${v.tds ? `<div><dt>TDS</dt><dd>${esc(v.tds.section)} @ ${esc(v.tds.rate)}% = ${esc(inr(v.tds.amount))}</dd></div>` : ''}
          <div><dt>Maker / Checker</dt><dd class="small">${esc(d.maker_model || 'rules')} / ${esc(d.checker_model || 'rules')}</dd></div>
          <div><dt>Bana</dt><dd>${esc(fmtDateTime(d.created_at))}</dd></div>
        </dl>
        ${v.narration ? `<p class="narration"><span class="muted small">Narration:</span> ${esc(v.narration)}</p>` : ''}
        ${d.command ? `<p class="muted small">Command: “${esc(d.command)}”</p>` : ''}
      </section>

      <section class="card ${cr.passed ? 'checker-ok' : cr.passed === false ? 'checker-bad' : ''}">
        <div class="card-head"><h2>${cr.passed ? '✅ Checker pass' : cr.passed === false ? '❌ Checker fail' : 'Checker'}</h2></div>
        ${(cr.issues || []).length ? `<ul class="issues">${cr.issues.map((x) => `<li>${esc(x)}</li>`).join('')}</ul>` : `<p class="muted">${cr.passed ? 'Koi issue nahi mila.' : 'Abhi check nahi hua.'}</p>`}
        ${d.status === 'checker_failed' ? '<p class="small muted">Checker fail entry approve nahi ho sakti — lines theek karke "Save + re-check" karein, ya reject karein.</p>' : ''}
      </section>

      <section class="card">
        <div class="card-head"><h2>Dr / Cr</h2>${editable() ? '<span class="muted small">Edit karke save karein — dobara check hoga</span>' : ''}</div>
        <datalist id="ledger-list">${ledgerNames.map((n) => `<option value="${esc(n)}"></option>`).join('')}</datalist>
        <div id="lines">${linesHtml()}</div>
      </section>

      ${items.length ? `<section class="card"><div class="card-head"><h2>Items</h2></div><div class="table-wrap"><table class="table">
        <thead><tr><th>Description</th><th>HSN</th><th class="num">Qty</th><th class="num">Rate</th><th class="num">Taxable</th><th class="num">GST %</th></tr></thead>
        <tbody>${items.map((it) => `<tr><td>${esc(it.desc || '')}</td><td class="mono">${esc(it.hsn || '')}</td><td class="num">${esc(it.qty ?? '')}</td><td class="num">${esc(num(it.rate))}</td><td class="num">${esc(num(it.taxable))}</td><td class="num">${esc(it.gst_rate ?? '')}</td></tr>`).join('')}</tbody></table></div></section>` : ''}

      ${d.preview ? `<details class="card"><summary>WhatsApp preview</summary><div class="preview">${richText(d.preview)}</div></details>` : ''}
      <div id="result"></div>
      <div class="action-bar">
        ${d.status === 'awaiting_approval' ? `<button class="btn btn-danger-ghost" data-act="reject">${icon('x')} Reject</button><button class="btn btn-primary btn-lg" data-act="approve">${icon('check')} Approve karein</button>` : ''}
        ${d.status === 'checker_failed' || d.status === 'draft' ? `<button class="btn btn-danger-ghost" data-act="reject">${icon('x')} Reject</button><button class="btn btn-primary" disabled title="Checker fail — approve nahi ho sakta">${icon('check')} Approve (blocked)</button>` : ''}
        ${d.status === 'posted' ? `<button class="btn btn-danger-ghost" data-act="undo">${icon('undo')} Undo (Tally se hatayein)</button>` : ''}
      </div>`;
  }

  function repaintLines() { el.querySelector('#lines').innerHTML = linesHtml(); }

  el.addEventListener('input', (e) => {
    const inp = e.target.closest('.cell-in'); if (!inp) return;
    const i = +inp.dataset.i; const k = inp.dataset.k;
    lines[i][k] = k === 'ledger' ? inp.value : (parseFloat(inp.value.replace(/,/g, '')) || 0);
    if (!dirty) { dirty = true; }
    // update footer + save button without re-rendering inputs (keeps focus)
    const t = totals(); const foot = el.querySelector('.drcr tfoot');
    if (foot) {
      const diff = Math.round((t.dr - t.cr) * 100) / 100;
      foot.innerHTML = `<tr><th scope="row">Total</th><td class="num"><strong>${esc(num(t.dr) || '0.00')}</strong></td><td class="num"><strong>${esc(num(t.cr) || '0.00')}</strong></td><td></td></tr>
        ${diff ? `<tr class="diff-row"><th scope="row">Difference</th><td colspan="3" class="bad-text">${esc(inr(Math.abs(diff)))} ${diff > 0 ? 'Dr zyada' : 'Cr zyada'} — Dr aur Cr barabar hone chahiye</td></tr>` : ''}`;
    }
    const sv = el.querySelector('[data-act=save]'); if (sv) sv.disabled = false;
  });

  el.addEventListener('click', async (e) => {
    const b = e.target.closest('[data-act]'); if (!b) return;
    const act = b.dataset.act;
    if (act === 'add-line') { lines.push({ ledger: '', dr: 0, cr: 0 }); dirty = true; repaintLines(); el.querySelector(`.cell-in[data-i="${lines.length - 1}"]`)?.focus(); }
    if (act === 'del-line') { lines.splice(+b.dataset.i, 1); dirty = true; repaintLines(); }
    if (act === 'save') {
      const t = totals();
      if (lines.some((l) => !l.ledger.trim())) return toast('Har line mein ledger naam bharein', 'error');
      if (t.dr !== t.cr && !(await confirmDialog('Dr ≠ Cr', `Dr ${inr(t.dr)} aur Cr ${inr(t.cr)} barabar nahi hain. Phir bhi save karein? (Checker fail karega)`))) return;
      const restore = busy(b, 'Save…');
      try {
        const voucher = { ...draft.voucher, lines: lines.map((l) => ({ ledger: l.ledger.trim(), dr: +l.dr || 0, cr: +l.cr || 0 })) };
        const r = await api(`/drafts/${id}`, { method: 'PUT', body: { voucher } });
        toast(r?.text || 'Save ho gaya — dobara check hua', r?.ok === false ? 'error' : 'success');
        await load();
        showResult(r);
      } catch (ex) { restore(); errorToast(ex); }
    }
    if (act === 'approve') {
      if (dirty) return toast('Pehle changes save karein', 'error');
      let confirm;
      if (draft.needs_big_confirm && !draft.big_confirmed) {
        confirm = await typeYesDialog(draft.amount, `${draft.voucher_type} · ${draft.voucher?.party || ''}`);
        if (confirm !== 'YES') return;
      }
      const restore = busy(b, 'Tally mein post…');
      try {
        const r = await api(`/drafts/${id}/approve`, { method: 'POST', body: confirm ? { confirm } : {} });
        if (r?.ok === false) { restore(); showResult(r); toast(r.text || 'Approve nahi hua', 'error', 5000); return; }
        toast(r?.text || 'Approve ho gaya — Tally mein post ✓', 'success');
        refreshBadges?.();
        await load(); showResult(r);
      } catch (ex) { restore(); errorToast(ex); }
    }
    if (act === 'reject') {
      const reason = await promptDialog('Entry reject karein', 'Reason (optional) — maker ko feedback milega', { placeholder: 'e.g. galat party, duplicate bill', okLabel: 'Reject karein' });
      if (reason === null) return;
      const restore = busy(b);
      try {
        const r = await api(`/drafts/${id}/reject`, { method: 'POST', body: { reason } });
        toast(r?.text || 'Reject ho gaya', r?.ok === false ? 'error' : 'success');
        refreshBadges?.(); await load();
      } catch (ex) { restore(); errorToast(ex); }
    }
    if (act === 'undo') {
      const ok = await modal({
        title: 'Posted entry undo karein?',
        body: `<p>Ye voucher <strong>Tally se delete</strong> ho jayega (${esc(draft.voucher_type)} · ${esc(inr(draft.amount))}${draft.voucher?.party ? ' · ' + esc(draft.voucher.party) : ''}).</p><p class="muted small">Audit log mein record rahega.</p>`,
        actions: [{ label: 'Cancel', value: false }, { label: 'Haan, undo karein', value: true, cls: 'btn-danger', submit: true }],
      });
      if (!ok) return;
      const restore = busy(b, 'Undo…');
      try {
        const r = await api(`/drafts/${id}/undo`, { method: 'POST', body: { confirm: true } });
        toast(r?.text || 'Undo ho gaya', r?.ok === false ? 'error' : 'success');
        await load(); showResult(r);
      } catch (ex) { restore(); errorToast(ex); }
    }
  });

  function showResult(r) { const box = el.querySelector('#result'); if (box && r) box.innerHTML = agentResultHtml(r); }

  await load();
  timer = setInterval(() => {
    const chip = el.querySelector('#exp-chip'); if (!chip || !draft?.expires_at) return;
    const c = countdown(draft.expires_at); chip.querySelector('span').textContent = c.text; chip.classList.toggle('chip-urgent', c.urgent);
  }, 30000);
  const beforeUnload = (e) => { if (dirty) { e.preventDefault(); e.returnValue = ''; } };
  window.addEventListener('beforeunload', beforeUnload);
  return () => { alive = false; clearInterval(timer); window.removeEventListener('beforeunload', beforeUnload); };
}
