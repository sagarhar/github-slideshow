import { api, getClients } from '../api.js';
import { esc, icon, toast, errorToast, agentResultHtml, clientOptions, busy, tableHtml } from '../ui.js';

const KINDS = [
  ['', 'Auto detect'],
  ['purchase', 'Purchase bill'],
  ['sales', 'Sales bill'],
  ['bank_statement', 'Bank statement'],
  ['gstr2b', 'GSTR-2B'],
];

export default async function upload({ el, refreshBadges }) {
  const [clients, dash] = await Promise.all([getClients().catch(() => []), api('/dashboard').catch(() => null)]);
  const activeId = dash?.active_client?.id ?? '';
  let files = [];

  el.innerHTML = `
    <div class="upload-grid">
      <section class="card">
        <form id="up-form" class="stack">
          <div class="grid-2 tight">
            <label class="field"><span>Client</span><select name="client_id">${clientOptions(clients, activeId, { all: true, allLabel: 'Auto (active / GSTIN se)' })}</select></label>
            <label class="field"><span>Document type</span><select name="kind">${KINDS.map(([v, l]) => `<option value="${v}">${esc(l)}</option>`).join('')}</select></label>
          </div>
          <div class="dropzone" id="drop" tabindex="0" role="button" aria-label="File chunein ya yahan drop karein">
            ${icon('upload', 'ic-xl')}
            <p class="drop-title">Bill / statement yahan drop karein</p>
            <p class="muted small">PDF, photo (JPG/PNG), Excel (.xlsx/.xls), CSV — ek saath kai files</p>
            <div class="row gap-s wrap center">
              <button type="button" class="btn btn-ghost" data-act="pick">${icon('file')} File chunein</button>
              <button type="button" class="btn btn-ghost" data-act="camera">${icon('camera')} Camera se photo</button>
            </div>
            <input type="file" id="pick" multiple accept="image/*,application/pdf,.xlsx,.xls,.csv,.json" hidden>
            <input type="file" id="cam" accept="image/*" capture="environment" hidden>
          </div>
          <ul class="file-list" id="file-list"></ul>
          <button class="btn btn-primary btn-lg btn-block" type="submit" id="send" disabled>${icon('send')} Bill bhejein</button>
        </form>
      </section>
      <section class="card">
        <div class="card-head"><h2>Result</h2></div>
        <div id="results"><p class="muted">File bhejne ke baad AI yahan batayega — kaunsa bill, kaunsi entry bani, checker ne kya paaya.</p>
          <ol class="steps small muted"><li>Invoice Reader bill padhta hai</li><li>Duplicate / ITC / TDS check</li><li>Tally Accountant voucher draft banata hai</li><li>Checker verify karta hai</li><li>Aap <a href="#/entries">Entries</a> mein approve karte hain</li></ol></div>
      </section>
    </div>`;

  const form = el.querySelector('#up-form');
  const drop = el.querySelector('#drop');
  const listEl = el.querySelector('#file-list');
  const sendBtn = el.querySelector('#send');
  const results = el.querySelector('#results');

  function paintFiles() {
    listEl.innerHTML = files.map((f, i) => `<li class="file-row">${icon('file')}<span class="grow ellipsis">${esc(f.name)}</span><span class="muted small">${(f.size / 1024).toFixed(0)} KB</span>
      <button type="button" class="icon-btn icon-btn-s" data-rm="${i}" aria-label="${esc(f.name)} hatayein">${icon('x')}</button></li>`).join('');
    sendBtn.disabled = !files.length;
    sendBtn.innerHTML = `${icon('send')} ${files.length > 1 ? `${files.length} files bhejein` : 'Bill bhejein'}`;
  }
  function add(fl) {
    for (const f of fl) {
      if (f.size > 25 * 1024 * 1024) { toast(`${f.name}: 25 MB se badi`, 'error'); continue; }
      files.push(f);
    }
    paintFiles();
  }

  el.addEventListener('click', (e) => {
    const b = e.target.closest('button'); if (!b) return;
    if (b.dataset.act === 'pick') el.querySelector('#pick').click();
    if (b.dataset.act === 'camera') el.querySelector('#cam').click();
    if (b.dataset.rm !== undefined) { files.splice(+b.dataset.rm, 1); paintFiles(); }
  });
  drop.addEventListener('click', (e) => { if (e.target === drop || e.target.closest('.drop-title, svg')) el.querySelector('#pick').click(); });
  drop.addEventListener('keydown', (e) => { if ((e.key === 'Enter' || e.key === ' ') && e.target === drop) { e.preventDefault(); el.querySelector('#pick').click(); } });
  ['#pick', '#cam'].forEach((s) => el.querySelector(s).addEventListener('change', (e) => { add(e.target.files); e.target.value = ''; }));
  drop.addEventListener('dragover', (e) => { e.preventDefault(); drop.classList.add('drag'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('drag'));
  drop.addEventListener('drop', (e) => { e.preventDefault(); drop.classList.remove('drag'); add(e.dataTransfer.files); });

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!files.length) return;
    const restore = busy(sendBtn, 'AI padh raha hai…');
    results.innerHTML = '';
    let anyDraft = false;
    for (const f of [...files]) {
      const box = document.createElement('div');
      box.className = 'up-result';
      box.innerHTML = `<div class="up-name">${icon('file')} <strong>${esc(f.name)}</strong></div><div class="loading"><span class="spin"></span><span>Process ho raha hai…</span></div>`;
      results.appendChild(box);
      const fd = new FormData();
      fd.append('file', f, f.name);
      if (form.client_id.value) fd.append('client_id', form.client_id.value);
      if (form.kind.value) fd.append('kind', form.kind.value);
      try {
        const r = await api('/upload', { method: 'POST', form: fd });
        const unmatched = r?.data?.unmatched;
        box.innerHTML = `<div class="up-name">${icon('file')} <strong>${esc(f.name)}</strong></div>${agentResultHtml(r)}
          ${Array.isArray(unmatched) && unmatched.length ? `<details><summary>${unmatched.length} rows match nahi hui</summary>${tableHtml(unmatched.slice(0, 50))}</details>` : ''}`;
        if (r?.draft_ids?.length) anyDraft = true;
      } catch (ex) {
        box.innerHTML = `<div class="up-name">${icon('file')} <strong>${esc(f.name)}</strong></div>${agentResultHtml({ ok: false, text: ex.message })}`;
      }
    }
    files = []; paintFiles(); restore(); paintFiles();
    if (anyDraft) { toast('Draft entries ban gayi — approve karein', 'success'); refreshBadges?.(); }
  });
}
