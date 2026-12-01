import { api } from '../api.js';
import { esc, icon, toast, errorToast, errorBox, skeleton, busy } from '../ui.js';

// field: [path, label, type, opts]   type: text | secret | bool | number | list | url
const SECTIONS = [
  { id: 'whatsapp', title: 'WhatsApp (Meta Cloud API)', ic: 'chat', fields: [
    ['whatsapp.enabled', 'WhatsApp chalu karein', 'bool'],
    ['whatsapp.phone_number_id', 'Phone number ID', 'text', { placeholder: '1234567890xxxxx', mono: true }],
    ['whatsapp.access_token', 'Access token', 'secret'],
    ['whatsapp.verify_token', 'Verify token (webhook)', 'text', { placeholder: 'my-verify-token', mono: true, hint: 'Apna koi bhi string — Meta webhook setup mein yahi daalein' }],
    ['whatsapp.app_secret', 'App secret (signature check)', 'secret'],
    ['whatsapp.owner_numbers', 'Owner numbers', 'list', { placeholder: '919812345678, 919876543210', hint: 'Sirf ye numbers command/approve kar sakte hain. Comma se alag karein.' }],
  ] },
  { id: 'telegram', title: 'Telegram (optional)', ic: 'send', fields: [
    ['telegram.enabled', 'Telegram bot chalu karein', 'bool'],
    ['telegram.bot_token', 'Bot token', 'secret'],
    ['telegram.allowed_user_ids', 'Allowed user IDs', 'list', { placeholder: '123456789', hint: '@userinfobot se apna ID lein', numeric: true }],
  ] },
  { id: 'ai', title: 'AI providers', ic: 'bot', fields: [
    ['ai.keys.groq', 'Groq API key', 'secret'],
    ['ai.keys.gemini', 'Gemini API key', 'secret'],
    ['ai.keys.openrouter', 'OpenRouter API key', 'secret'],
    ['ai.keys.huggingface', 'HuggingFace token', 'secret'],
    ['ai.ollama_url', 'Ollama URL (local)', 'url', { placeholder: 'http://localhost:11434' }],
    ['ai.mask_for_cloud', 'PAN/Aadhaar/A-c cloud AI se pehle mask karein', 'bool'],
  ] },
  { id: 'tally', title: 'Tally Prime', ic: 'db', fields: [
    ['tally.enabled', 'Real Tally se connect karein (off = demo mode)', 'bool'],
    ['tally.url', 'Tally URL', 'url', { placeholder: 'http://localhost:9000', hint: 'Tally Prime: F1 Help → Settings → Connectivity → Client/Server: Both, Port 9000' }],
  ] },
  { id: 'app', title: 'App & safety', ic: 'shield', fields: [
    ['app.app_pin', 'App PIN', 'secret', { hint: 'Naya PIN daalne par agli baar se wahi chalega' }],
    ['app.big_amount_limit', 'Bada amount limit (₹) — isse upar "YES" confirm', 'number'],
    ['app.approval_expiry_hours', 'Approval expiry (ghante)', 'number'],
  ] },
];

const getPath = (o, p) => p.split('.').reduce((a, k) => (a == null ? undefined : a[k]), o);
function setPath(o, p, v) { const ks = p.split('.'); let c = o; ks.slice(0, -1).forEach((k) => { c = c[k] ??= {}; }); c[ks[ks.length - 1]] = v; }

/** Is a secret configured? Supports several server shapes. */
function secretIsSet(s, path) {
  const v = getPath(s, path);
  if (v === true) return true;
  if (typeof v === 'string' && v.trim()) return true;
  const last = path.split('.').pop(); const parent = path.split('.').slice(0, -1).join('.');
  const par = parent ? getPath(s, parent) : s;
  if (par && (par[`${last}_set`] === true || par[`has_${last}`] === true)) return true;
  for (const k of ['secrets_set', 'keys_set', 'secrets', 'set']) {
    const m = s?.[k]; if (!m) continue;
    if (m[path] === true || getPath(m, path) === true) return true;
  }
  return false;
}

export default async function settings({ el }) {
  el.innerHTML = skeleton(5);
  let s;
  try { s = await api('/settings'); } catch (e) { el.innerHTML = errorBox(e); el.querySelector('[data-act=retry]')?.addEventListener('click', () => settings({ el })); return; }
  const tunnel = location.protocol === 'https:' ? location.origin : 'https://<aapka-tunnel>.trycloudflare.com';

  const fieldHtml = ([path, label, type, o = {}]) => {
    const id = 'f-' + path.replace(/\./g, '-');
    const v = getPath(s, path);
    const hint = o.hint ? `<small class="hint">${esc(o.hint)}</small>` : '';
    if (type === 'bool') return `<label class="switch-row" for="${id}"><span>${esc(label)}</span><input type="checkbox" role="switch" class="switch" id="${id}" data-path="${path}" data-type="bool" ${v ? 'checked' : ''}></label>`;
    if (type === 'secret') {
      const isSet = secretIsSet(s, path);
      return `<label class="field" for="${id}"><span>${esc(label)} ${isSet ? '<span class="badge badge-ok">set ✓</span>' : '<span class="badge badge-muted">not set</span>'}</span>
        <div class="secret-wrap"><input id="${id}" type="password" autocomplete="new-password" spellcheck="false" data-path="${path}" data-type="secret" placeholder="${isSet ? 'set ✓ — badalne ke liye naya daalein' : 'Paste karein'}">
        <button type="button" class="icon-btn icon-btn-s" data-reveal="${id}" aria-label="${esc(label)} dikhayein">👁</button></div>${hint}</label>`;
    }
    let val = v;
    if (type === 'list') val = Array.isArray(v) ? v.join(', ') : (v ?? '');
    return `<label class="field" for="${id}"><span>${esc(label)}</span><input id="${id}" ${type === 'number' ? 'type="number" inputmode="numeric" min="0"' : type === 'url' ? 'type="url" inputmode="url"' : 'type="text"'} class="${o.mono ? 'mono' : ''}" data-path="${path}" data-type="${type}" ${o.numeric ? 'data-numeric="1"' : ''} value="${esc(val ?? '')}" placeholder="${esc(o.placeholder || '')}">${hint}</label>`;
  };

  el.innerHTML = `
    <form id="set-form" class="settings" autocomplete="off">
      ${SECTIONS.map((sec) => `<section class="card"><div class="card-head"><h2>${icon(sec.ic)} ${esc(sec.title)}</h2></div><div class="form-grid">${sec.fields.map(fieldHtml).join('')}</div>
        ${sec.id === 'whatsapp' ? `
        <details class="guide">
          <summary>${icon('chat')} WhatsApp setup guide (step by step)</summary>
          <ol class="steps">
            <li><a href="https://developers.facebook.com/apps" target="_blank" rel="noopener">developers.facebook.com</a> par login karke <strong>Create App</strong> → type <em>Business</em> chunein.</li>
            <li>App dashboard mein <strong>WhatsApp → Set up</strong> karein (Business account link karein).</li>
            <li><strong>WhatsApp → API Setup</strong> se <strong>Phone number ID</strong> copy karke upar daalein. Test number se shuru kar sakte hain; apna number baad mein add karein.</li>
            <li><strong>Access token</strong>: temporary token 24 ghante chalta hai — permanent ke liye <em>Business Settings → System users</em> → token generate karein (permissions: <code>whatsapp_business_messaging</code>, <code>whatsapp_business_management</code>).</li>
            <li><strong>App secret</strong>: App settings → Basic → App secret (signature verify ke liye).</li>
            <li>Laptop par Cloudflare tunnel chalayein: <code>cloudflared tunnel --url http://localhost:8000</code> — jo <code>https://…trycloudflare.com</code> URL mile woh note karein.</li>
            <li><strong>WhatsApp → Configuration → Webhook → Edit</strong>:<br>Callback URL: <code class="copy" data-copy="${esc(tunnel)}/webhook/whatsapp">${esc(tunnel)}/webhook/whatsapp</code><br>Verify token: upar wala <em>verify token</em> (same string).</li>
            <li><strong>Verify and save</strong> ke baad <strong>Webhook fields → messages</strong> ko <em>Subscribe</em> karein.</li>
            <li>Apna number <strong>Owner numbers</strong> mein (91 ke saath) daalein, "WhatsApp chalu karein" on karke Save karein. Ab apne number se test message bhejein — "hi" ya ek bill ki photo.</li>
          </ol>
          <p class="muted small">Note: tunnel URL har restart par badal sakta hai (quick tunnel). Permanent ke liye named Cloudflare tunnel banayein.</p>
        </details>` : ''}
      </section>`).join('')}
      <div class="action-bar sticky"><span class="muted small" id="dirty-note">Koi change nahi</span><button class="btn btn-primary btn-lg" type="submit" id="save" disabled>${icon('check')} Save karein</button></div>
    </form>`;

  const form = el.querySelector('#set-form');
  const changed = () => {
    const out = {};
    let n = 0;
    form.querySelectorAll('[data-path]').forEach((inp) => {
      const path = inp.dataset.path; const type = inp.dataset.type; const orig = getPath(s, path);
      let v;
      if (type === 'bool') { v = inp.checked; if (v === !!orig) return; }
      else if (type === 'secret') { v = inp.value.trim(); if (!v) return; }
      else if (type === 'number') { if (inp.value === '') return; v = Number(inp.value); if (v === Number(orig)) return; }
      else if (type === 'list') {
        v = inp.value.split(/[,\s]+/).map((x) => x.trim().replace(/^\+/, '')).filter(Boolean);
        if (inp.dataset.numeric) v = v.map((x) => (/^\d+$/.test(x) ? Number(x) : x));
        if (JSON.stringify(v) === JSON.stringify(orig || [])) return;
      } else { v = inp.value.trim(); if (v === (orig ?? '')) return; }
      setPath(out, path, v); n++;
    });
    return { out, n };
  };
  const refresh = () => { const { n } = changed(); el.querySelector('#save').disabled = !n; el.querySelector('#dirty-note').textContent = n ? `${n} change${n > 1 ? 's' : ''} save karne baaki` : 'Koi change nahi'; };
  form.addEventListener('input', refresh); form.addEventListener('change', refresh);
  form.addEventListener('click', async (e) => {
    const r = e.target.closest('[data-reveal]');
    if (r) { const i = el.querySelector('#' + r.dataset.reveal); i.type = i.type === 'password' ? 'text' : 'password'; }
    const c = e.target.closest('[data-copy]');
    if (c) { try { await navigator.clipboard.writeText(c.dataset.copy); toast('Copy ho gaya ✓', 'success', 1500); } catch { /* ignore */ } }
  });
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const { out, n } = changed(); if (!n) return;
    const pin = getPath(out, 'app.app_pin');
    if (pin !== undefined && !/^\d{4,8}$/.test(pin)) return toast('PIN 4–8 digits ka hona chahiye', 'error');
    const lim = getPath(out, 'app.big_amount_limit');
    if (lim !== undefined && !(lim > 0)) return toast('Big amount limit 0 se zyada honi chahiye', 'error');
    const restore = busy(el.querySelector('#save'), 'Save…');
    try {
      const r = await api('/settings', { method: 'PUT', body: out });
      toast('Settings save ho gayi ✓', 'success');
      s = (r && typeof r === 'object' && !Array.isArray(r) && Object.keys(r).some((k) => ['app', 'whatsapp', 'ai', 'tally'].includes(k))) ? r : await api('/settings');
      settings({ el });
    } catch (ex) { restore(); errorToast(ex); }
  });
}
