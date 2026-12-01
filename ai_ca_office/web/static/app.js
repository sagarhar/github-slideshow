// AI CA Office — app shell, hash router, login.
import { api, getToken, setToken, store } from './api.js';
import { esc, icon, toast, errorToast, busy, $, $$ } from './ui.js';
import { registerSW, promptInstall, installState, onInstallChange } from './pwa.js';

const ROUTES = {
  dashboard: { label: 'Dashboard', short: 'Home', icon: 'dashboard', load: () => import('./views/dashboard.js') },
  entries: { label: 'Entries', short: 'Entries', icon: 'entries', load: () => import('./views/entries.js') },
  chat: { label: 'Chat / Inbox', short: 'Chat', icon: 'chat', load: () => import('./views/chat.js') },
  upload: { label: 'Bill bhejein', short: 'Bill', icon: 'upload', load: () => import('./views/upload.js') },
  clients: { label: 'Clients', short: 'Clients', icon: 'clients', load: () => import('./views/clients.js') },
  compliance: { label: 'Compliance', short: 'Due', icon: 'compliance', load: () => import('./views/compliance.js') },
  reports: { label: 'Reports', short: 'Reports', icon: 'reports', load: () => import('./views/reports.js') },
  log: { label: 'Audit log', short: 'Log', icon: 'log', load: () => import('./views/log.js') },
  settings: { label: 'Settings', short: 'Settings', icon: 'settings', load: () => import('./views/settings.js') },
};
const PHONE_TABS = ['dashboard', 'entries', 'chat', 'upload'];

const state = { cleanup: null, route: null, badges: { entries: 0 }, health: null, navSeq: 0 };

// ---------------- routing ----------------
function parseHash() {
  const h = location.hash.replace(/^#\/?/, '');
  const [pathPart, qs = ''] = h.split('?');
  const parts = pathPart.split('/').filter(Boolean).map(decodeURIComponent);
  return { name: parts[0] || 'dashboard', params: parts.slice(1), query: Object.fromEntries(new URLSearchParams(qs)) };
}
export function go(path) { location.hash = '#/' + path.replace(/^#?\/?/, ''); }

async function render() {
  if (!getToken()) return renderLogin();
  if (!$('#shell')) renderShell();
  const { name, params, query } = parseHash();
  const route = ROUTES[name] ? name : 'dashboard';
  const seq = ++state.navSeq;
  try { state.cleanup?.(); } catch { /* ignore */ }
  state.cleanup = null;
  state.route = route;
  $$('[data-nav]').forEach((a) => {
    const active = a.dataset.nav === route || (a.dataset.nav === 'more' && !PHONE_TABS.includes(route));
    a.classList.toggle('active', active);
    if (active) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  });
  closeMore();
  const main = $('#main');
  const meta = ROUTES[route];
  document.title = `${meta.label} — AI CA Office`;
  $('#page-title').textContent = meta.label;
  main.innerHTML = `<div class="view" id="view"></div>`;
  const view = $('#view');
  view.innerHTML = '<div class="loading"><span class="spin"></span><span>Load ho raha hai…</span></div>';
  try {
    const mod = await meta.load();
    if (seq !== state.navSeq) return;
    view.innerHTML = '';
    const c = await mod.default({ el: view, params, query, go, refreshBadges });
    if (seq !== state.navSeq) { try { c?.(); } catch { /* ignore */ } return; }
    state.cleanup = typeof c === 'function' ? c : null;
  } catch (e) {
    if (seq !== state.navSeq) return;
    console.warn(e);
    view.innerHTML = `<div class="empty error"><p class="empty-title">Screen load nahi hui</p><p class="muted">${esc(e.message)}</p></div>`;
  }
  main.focus({ preventScroll: true });
  main.scrollTop = 0; window.scrollTo(0, 0);
}

// ---------------- shell ----------------
function navLink(key, phone = false) {
  const r = ROUTES[key];
  return `<a href="#/${key}" data-nav="${key}" class="${phone ? 'tab' : 'nav-item'}">${icon(r.icon)}<span>${esc(phone ? r.short : r.label)}</span>${key === 'entries' ? '<b class="nav-badge" data-badge="entries" hidden></b>' : ''}</a>`;
}

function renderShell() {
  document.getElementById('app').innerHTML = `
  <div id="shell" class="shell">
    <a class="skip" href="#main">Content par jaayein</a>
    <aside class="sidebar" aria-label="Main navigation">
      <div class="brand"><img src="/icons/icon-192.png" alt="" width="36" height="36"><div><strong>AI CA Office</strong><small id="brand-sub">Tally + WhatsApp</small></div></div>
      <nav class="nav">${Object.keys(ROUTES).map((k) => navLink(k)).join('')}</nav>
      <div class="sidebar-foot">
        <button class="nav-item" data-act="install" hidden>${icon('install')}<span>Install app</span></button>
        <button class="nav-item" data-act="logout">${icon('logout')}<span>Logout</span></button>
      </div>
    </aside>
    <header class="topbar">
      <img class="topbar-logo" src="/icons/icon-192.png" alt="" width="28" height="28">
      <h1 id="page-title" class="topbar-title">Dashboard</h1>
      <span id="demo-pill" class="pill pill-demo" hidden title="Tally ke bina demo mode">Demo</span>
      <span id="offline-pill" class="pill pill-off" hidden>Offline</span>
      <button class="icon-btn" data-act="install" hidden aria-label="Install app" title="Install app">${icon('install')}</button>
    </header>
    <main id="main" class="main" tabindex="-1"></main>
    <nav class="tabbar" aria-label="Main navigation">
      ${PHONE_TABS.map((k) => navLink(k, true)).join('')}
      <button class="tab" data-nav="more" data-act="more" aria-haspopup="true" aria-expanded="false">${icon('more')}<span>More</span></button>
    </nav>
    <div class="sheet-backdrop" id="more-backdrop" hidden></div>
    <div class="sheet" id="more-sheet" role="menu" aria-label="More" hidden>
      ${Object.keys(ROUTES).filter((k) => !PHONE_TABS.includes(k)).map((k) => `<a role="menuitem" href="#/${k}" class="sheet-item">${icon(ROUTES[k].icon)}<span>${esc(ROUTES[k].label)}</span></a>`).join('')}
      <button role="menuitem" class="sheet-item" data-act="install">${icon('install')}<span>Install app</span></button>
      <button role="menuitem" class="sheet-item" data-act="logout">${icon('logout')}<span>Logout</span></button>
    </div>
  </div>`;
  const shell = $('#shell');
  shell.addEventListener('click', (e) => {
    const b = e.target.closest('[data-act]'); if (!b) return;
    const act = b.dataset.act;
    if (act === 'more') { e.preventDefault(); toggleMore(); }
    if (act === 'logout') { closeMore(); logout(); }
    if (act === 'install') { closeMore(); promptInstall(); }
  });
  $('#more-backdrop').addEventListener('click', closeMore);
  updateInstallButtons(installState());
  onInstallChange(updateInstallButtons);
  updateOnline();
  refreshBadges();
  loadHealth();
}

function updateInstallButtons(st) {
  $$('.sidebar [data-act="install"], .topbar [data-act="install"]').forEach((b) => { b.hidden = st === 'installed'; });
  $$('.sheet [data-act="install"]').forEach((b) => { b.hidden = st === 'installed'; });
}

function toggleMore() {
  const s = $('#more-sheet'); const open = s.hidden;
  s.hidden = !open; $('#more-backdrop').hidden = !open;
  $('[data-act="more"]')?.setAttribute('aria-expanded', String(open));
  if (open) s.querySelector('.sheet-item')?.focus();
}
function closeMore() {
  const s = $('#more-sheet'); if (!s || s.hidden) return;
  s.hidden = true; $('#more-backdrop').hidden = true; $('[data-act="more"]')?.setAttribute('aria-expanded', 'false');
}
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeMore(); });

export async function refreshBadges(dash) {
  try {
    const d = dash || await api('/dashboard');
    const n = (d.pending_drafts || 0);
    $$('[data-badge="entries"]').forEach((b) => { b.hidden = !n; b.textContent = n > 99 ? '99+' : String(n); });
    const demo = d.tally?.demo; const pill = $('#demo-pill'); if (pill) pill.hidden = !demo;
    if (d.active_client?.name) { const s = $('#brand-sub'); if (s) s.textContent = d.active_client.name; }
  } catch { /* badges are best effort */ }
}

async function loadHealth() {
  try { state.health = await api('/health', { auth: false }); const p = $('#demo-pill'); if (p && state.health?.demo_mode) p.hidden = false; } catch { /* ignore */ }
}

function updateOnline() {
  const p = $('#offline-pill'); if (p) p.hidden = navigator.onLine;
}
window.addEventListener('online', updateOnline);
window.addEventListener('offline', updateOnline);

async function logout() {
  setToken(null);
  try { const keys = await caches.keys(); await Promise.all(keys.filter((k) => k.includes('-api')).map((k) => caches.delete(k))); } catch { /* ignore */ }
  try { state.cleanup?.(); } catch { /* ignore */ }
  state.cleanup = null;
  renderLogin();
}

// ---------------- login ----------------
function renderLogin() {
  try { state.cleanup?.(); } catch { /* ignore */ }
  state.cleanup = null;
  document.title = 'Login — AI CA Office';
  document.getElementById('app').innerHTML = `
  <div class="login">
    <form class="login-card" id="login-form" novalidate>
      <img src="/icons/icon-192.png" alt="" width="72" height="72" class="login-logo">
      <h1>AI CA Office</h1>
      <p class="muted">Bills WhatsApp par aate hain, AI Tally entry banata hai — aap approve karte hain.</p>
      <label class="field">
        <span>App PIN</span>
        <input id="pin" name="pin" type="password" inputmode="numeric" autocomplete="current-password" required minlength="1" placeholder="••••" autofocus>
      </label>
      <p class="form-error" id="login-err" role="alert" hidden></p>
      <button class="btn btn-primary btn-block" type="submit">Login karein</button>
      <button class="btn btn-ghost btn-block" type="button" id="login-install">${icon('install')} App install karein</button>
      <p class="muted small">PIN <code>config.yaml</code> mein <code>app.app_pin</code> hai (Settings se badal sakte hain).</p>
    </form>
  </div>`;
  const form = $('#login-form');
  const err = $('#login-err');
  $('#login-install').hidden = installState() === 'installed';
  $('#login-install').onclick = () => promptInstall();
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const pin = form.pin.value.trim();
    if (!pin) { err.textContent = 'PIN daalein'; err.hidden = false; form.pin.focus(); return; }
    const done = busy(form.querySelector('button[type=submit]'), 'Check ho raha hai…');
    err.hidden = true;
    try {
      const r = await api('/login', { method: 'POST', body: { pin }, auth: false });
      if (!r?.token) throw new Error('Token nahi mila');
      setToken(r.token);
      document.getElementById('app').innerHTML = '';
      if (!location.hash || location.hash === '#/' || location.hash === '#/login') location.hash = '#/dashboard';
      render();
      toast('Swagat hai! 🙏', 'success', 2000);
    } catch (ex) {
      done();
      err.textContent = ex.status === 401 ? 'PIN galat hai — dobara try karein.' : ex.message;
      err.hidden = false;
      form.pin.select();
    }
  });
}

window.addEventListener('auth:logout', () => { if ($('#shell')) { toast('Session khatam — dobara login karein.', 'info'); logout(); } });
window.addEventListener('hashchange', render);
window.addEventListener('unhandledrejection', (e) => { if (e.reason?.status === 401) return; if (e.reason?.name === 'ApiError') { errorToast(e.reason); e.preventDefault(); } });

registerSW();
render();
export { store };
