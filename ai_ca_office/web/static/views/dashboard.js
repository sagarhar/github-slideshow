import { api, getClients, fmtDate, relDays, daysFromToday, invalidateClients } from '../api.js';
import { esc, icon, errorBox, skeleton, empty, toast, errorToast, clientOptions } from '../ui.js';
import { promptInstall, installState, onInstallChange } from '../pwa.js';

export default async function dashboard({ el, refreshBadges }) {
  let timer;
  let alive = true;

  async function load(first = false) {
    if (first) el.innerHTML = skeleton(4);
    let d, clients;
    try {
      [d, clients] = await Promise.all([api('/dashboard'), getClients().catch(() => [])]);
    } catch (e) {
      if (!alive) return;
      el.innerHTML = errorBox(e);
      el.querySelector('[data-act=retry]')?.addEventListener('click', () => load(true));
      return;
    }
    if (!alive) return;
    refreshBadges?.(d);
    const ac = d.active_client;
    const st = installState();
    const due = d.due_week || [];
    const ai = d.ai || [];
    const tally = d.tally || {};
    el.innerHTML = `
      ${d.backup_reminder ? `<div class="banner banner-warn" role="alert">${icon('db')}<div><strong>Backup reminder:</strong> aaj ki pehli posting se pehle Tally data ka backup le lijiye.</div><button class="btn btn-sm btn-ghost" data-act="dismiss-backup">Ho gaya</button></div>` : ''}
      ${st !== 'installed' ? `<div class="banner banner-info">${icon('install')}<div><strong>App install karein</strong> — PC aur phone par ek click mein kholein.</div><button class="btn btn-sm btn-primary" data-act="install">Install app</button></div>` : ''}

      <section class="client-switch card" aria-label="Active client">
        <div>
          <div class="muted small">Active client</div>
          <div class="client-name">${ac ? esc(ac.name) : '<span class="muted">Koi client select nahi</span>'}</div>
          ${ac ? `<div class="muted small">${esc([ac.gstin, ac.tally_company, ac.fy && 'FY ' + ac.fy].filter(Boolean).join(' · '))}</div>` : ''}
        </div>
        <label class="field field-inline"><span class="sr-only">Client badlein</span>
          <select id="active-client" aria-label="Active client badlein">
            <option value="">— Client chunein —</option>${clientOptions(clients, ac?.id)}
          </select>
        </label>
      </section>

      <section class="stats" aria-label="Summary">
        <a class="stat stat-warn" href="#/entries?status=awaiting_approval"><span class="stat-ic">${icon('entries')}</span><span class="stat-num">${d.pending_drafts ?? 0}</span><span class="stat-label">Pending approvals</span></a>
        <a class="stat stat-danger" href="#/entries?status=checker_failed"><span class="stat-ic">${icon('alert')}</span><span class="stat-num">${d.checker_failed ?? 0}</span><span class="stat-label">Checker failed</span></a>
        <a class="stat stat-info" href="#/clients"><span class="stat-ic">${icon('file')}</span><span class="stat-num">${d.docs_today ?? 0}</span><span class="stat-label">Aaj ke documents</span></a>
        <a class="stat stat-ok" href="#/compliance?tab=tasks"><span class="stat-ic">${icon('tasks')}</span><span class="stat-num">${d.open_tasks ?? 0}</span><span class="stat-label">Open tasks</span></a>
      </section>

      <div class="grid-2">
        <section class="card">
          <div class="card-head"><h2>Is hafte ki due dates</h2><a class="link" href="#/compliance">Sab dekhein</a></div>
          ${due.length ? `<ul class="list">${due.map((x) => {
            const n = daysFromToday(x.due_date);
            return `<li class="list-row"><div class="date-chip ${n !== null && n <= 1 ? 'urgent' : ''}"><b>${esc(fmtDate(x.due_date).split(' ')[0])}</b><small>${esc(fmtDate(x.due_date).split(' ')[1] || '')}</small></div>
              <div class="grow"><div><strong>${esc(x.return_type)}</strong> <span class="muted">${esc(x.period || '')}</span></div><div class="muted small">${esc(x.client_name || '')}</div></div>
              <span class="badge ${n !== null && n <= 1 ? 'badge-danger' : 'badge-warn'}">${esc(relDays(x.due_date))}</span></li>`;
          }).join('')}</ul>` : empty('Is hafte koi due date nahi', 'Compliance se FY ke due dates generate karein.', 'compliance')}
        </section>

        <section class="card">
          <div class="card-head"><h2>System status</h2></div>
          <ul class="list">
            <li class="list-row"><span class="dot ${tally.ok ? 'dot-ok' : 'dot-bad'}" aria-hidden="true"></span>
              <div class="grow"><strong>Tally</strong> ${tally.demo ? '<span class="badge badge-info">Demo mode</span>' : ''}<div class="muted small">${tally.ok ? `Connected${tally.company ? ' · ' + esc(tally.company) : ''}` : 'Connect nahi hua — Tally Prime chalu hai? (port 9000)'}</div></div></li>
            ${ai.length ? ai.map((p) => `<li class="list-row"><span class="dot ${p.configured ? (p.last_error && !p.last_ok ? 'dot-warn' : 'dot-ok') : 'dot-off'}" aria-hidden="true"></span>
              <div class="grow"><strong>${esc(p.provider)}</strong><div class="muted small">${p.configured ? (p.last_error ? 'Error: ' + esc(String(p.last_error).slice(0, 80)) : p.last_ok ? 'OK · ' + esc(fmtDate(p.last_ok)) : 'Key set') : 'Key nahi — skip hoga'}</div></div>
              <span class="badge ${p.configured ? 'badge-ok' : 'badge-muted'}">${p.configured ? 'On' : 'Off'}</span></li>`).join('')
              : `<li class="list-row"><span class="dot dot-off"></span><div class="grow"><strong>AI providers</strong><div class="muted small">Koi key nahi — rule-based mode chal raha hai</div></div></li>`}
          </ul>
          <a class="link" href="#/settings">AI keys / Tally settings →</a>
        </section>
      </div>

      <section class="quick">
        <a class="btn btn-primary btn-lg" href="#/upload">${icon('upload')} Bill bhejein</a>
        <a class="btn btn-ghost btn-lg" href="#/chat">${icon('chat')} Chat / command</a>
        <a class="btn btn-ghost btn-lg" href="#/entries">${icon('entries')} Pending entries</a>
      </section>`;
  }

  el.addEventListener('click', async (e) => {
    const b = e.target.closest('[data-act]'); if (!b) return;
    if (b.dataset.act === 'install') promptInstall();
    if (b.dataset.act === 'dismiss-backup') { b.closest('.banner')?.remove(); toast('Shabaash — backup ho gaya ✓', 'success'); }
  });
  el.addEventListener('change', async (e) => {
    if (e.target.id !== 'active-client' || !e.target.value) return;
    try {
      await api(`/clients/${e.target.value}/activate`, { method: 'POST' });
      invalidateClients();
      toast('Active client badal gaya ✓', 'success');
      load();
    } catch (ex) { errorToast(ex); }
  });

  await load(true);
  const off = onInstallChange(() => load());
  timer = setInterval(() => { if (document.visibilityState === 'visible' && !el.contains(document.activeElement)) load(); }, 30000);
  return () => { alive = false; clearInterval(timer); off(); };
}
