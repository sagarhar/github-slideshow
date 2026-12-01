// API helper + formatters. Token in localStorage, sent as X-Auth-Token.
const TOKEN_KEY = 'ca_token';

function safeGet(k) { try { return localStorage.getItem(k); } catch { return null; } }
function safeSet(k, v) { try { v == null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch { /* ignore */ } }

export const store = {
  get: (k, d = null) => { const v = safeGet('ca_' + k); if (v == null) return d; try { return JSON.parse(v); } catch { return d; } },
  set: (k, v) => safeSet('ca_' + k, JSON.stringify(v)),
};

export function getToken() { return safeGet(TOKEN_KEY); }
export function setToken(t) { safeSet(TOKEN_KEY, t); }

export class ApiError extends Error {
  constructor(message, status, body) { super(message); this.status = status; this.body = body; }
}

function errMessage(body, status) {
  if (!body) return `Error ${status}`;
  if (typeof body === 'string') return body.slice(0, 300);
  const d = body.detail ?? body.text ?? body.message ?? body.error;
  if (Array.isArray(d)) return d.map((x) => x.msg || JSON.stringify(x)).join(', ');
  if (d) return typeof d === 'string' ? d : JSON.stringify(d);
  return `Error ${status}`;
}

/**
 * api('/drafts', {query:{status}}) / api('/login', {method:'POST', body:{pin}}) / api('/upload', {method:'POST', form})
 */
export async function api(path, { method = 'GET', body, form, query, raw = false, auth = true, signal } = {}) {
  let url = '/api' + path;
  if (query) {
    const qs = new URLSearchParams();
    for (const [k, v] of Object.entries(query)) if (v !== undefined && v !== null && v !== '') qs.set(k, v);
    const s = qs.toString();
    if (s) url += (url.includes('?') ? '&' : '?') + s;
  }
  const headers = {};
  const token = getToken();
  if (auth && token) headers['X-Auth-Token'] = token;
  let payload;
  if (form) payload = form;
  else if (body !== undefined) { headers['Content-Type'] = 'application/json'; payload = JSON.stringify(body); }
  let res;
  try {
    res = await fetch(url, { method, headers, body: payload, signal });
  } catch (e) {
    if (e.name === 'AbortError') throw e;
    throw new ApiError('Server se connect nahi ho pa raha. Network check karein.', 0, null);
  }
  if (res.status === 401 && auth && path !== '/login') {
    setToken(null);
    window.dispatchEvent(new CustomEvent('auth:logout'));
    throw new ApiError('Session khatam — dobara PIN daalein.', 401, null);
  }
  if (raw) return res;
  const ct = res.headers.get('content-type') || '';
  const data = ct.includes('json') ? await res.json().catch(() => null) : await res.text().catch(() => '');
  if (!res.ok) throw new ApiError(errMessage(data, res.status), res.status, data);
  return data;
}

/** Link for downloading generated files: /api/files?path=...&token=... */
export function fileUrl(path) {
  if (!path) return '#';
  if (/^https?:|^\/api\//.test(path)) {
    const u = new URL(path, location.origin);
    if (!u.searchParams.has('token') && getToken()) u.searchParams.set('token', getToken());
    return u.pathname + u.search;
  }
  return `/api/files?path=${encodeURIComponent(path)}&token=${encodeURIComponent(getToken() || '')}`;
}

export function authUrl(p) { return `${p}${p.includes('?') ? '&' : '?'}token=${encodeURIComponent(getToken() || '')}`; }

// ---------- formatters ----------
const inrFmt = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', minimumFractionDigits: 2, maximumFractionDigits: 2 });
const numFmt = new Intl.NumberFormat('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
export const inr = (n) => (n === null || n === undefined || n === '' || isNaN(+n)) ? '—' : inrFmt.format(+n);
export const num = (n) => (n === null || n === undefined || n === '' || isNaN(+n) || +n === 0) ? '' : numFmt.format(+n);

export function parseDate(s) {
  if (!s) return null;
  const d = new Date(/^\d{4}-\d{2}-\d{2}$/.test(s) ? s + 'T00:00:00' : s);
  return isNaN(d) ? null : d;
}
export function fmtDate(s) {
  const d = parseDate(s); if (!d) return s || '—';
  return d.toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' });
}
export function fmtDateTime(s) {
  const d = parseDate(s); if (!d) return s || '—';
  return d.toLocaleString('en-IN', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' });
}
export function fmtTime(s) {
  const d = parseDate(s); if (!d) return '';
  const today = new Date();
  if (d.toDateString() === today.toDateString()) return d.toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit' });
  return fmtDateTime(s);
}
export function daysFromToday(s) {
  const d = parseDate(s); if (!d) return null;
  const t = new Date(); t.setHours(0, 0, 0, 0);
  const x = new Date(d); x.setHours(0, 0, 0, 0);
  return Math.round((x - t) / 86400000);
}
export function relDays(s) {
  const n = daysFromToday(s);
  if (n === null) return '';
  if (n === 0) return 'Aaj';
  if (n === 1) return 'Kal';
  if (n === -1) return 'Kal tha';
  return n > 0 ? `${n} din mein` : `${-n} din pehle`;
}
export function countdown(s) {
  const d = parseDate(s); if (!d) return null;
  const ms = d - Date.now();
  if (ms <= 0) return { text: 'Expired', expired: true, urgent: true };
  const h = Math.floor(ms / 3600000), m = Math.floor((ms % 3600000) / 60000);
  return { text: h > 0 ? `${h}h ${m}m baaki` : `${m}m baaki`, expired: false, urgent: ms < 3 * 3600000 };
}
export const todayISO = () => { const d = new Date(); d.setMinutes(d.getMinutes() - d.getTimezoneOffset()); return d.toISOString().slice(0, 10); };

// ---------- GSTIN checksum (client-side) ----------
const GST_CHARS = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ';
export function validGSTIN(g) {
  g = (g || '').trim().toUpperCase();
  if (!/^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$/.test(g)) return false;
  let sum = 0;
  for (let i = 0; i < 14; i++) {
    const v = GST_CHARS.indexOf(g[i]) * (i % 2 ? 2 : 1);
    sum += Math.floor(v / 36) + (v % 36);
  }
  const check = GST_CHARS[(36 - (sum % 36)) % 36];
  return check === g[14];
}
export const validPAN = (p) => /^[A-Z]{5}[0-9]{4}[A-Z]$/.test((p || '').trim().toUpperCase());

export const STATES = {
  '01': 'Jammu and Kashmir', '02': 'Himachal Pradesh', '03': 'Punjab', '04': 'Chandigarh', '05': 'Uttarakhand', '06': 'Haryana',
  '07': 'Delhi', '08': 'Rajasthan', '09': 'Uttar Pradesh', '10': 'Bihar', '11': 'Sikkim', '12': 'Arunachal Pradesh', '13': 'Nagaland',
  '14': 'Manipur', '15': 'Mizoram', '16': 'Tripura', '17': 'Meghalaya', '18': 'Assam', '19': 'West Bengal', '20': 'Jharkhand',
  '21': 'Odisha', '22': 'Chhattisgarh', '23': 'Madhya Pradesh', '24': 'Gujarat', '26': 'Dadra and Nagar Haveli and Daman and Diu',
  '27': 'Maharashtra', '29': 'Karnataka', '30': 'Goa', '31': 'Lakshadweep', '32': 'Kerala', '33': 'Tamil Nadu', '34': 'Puducherry',
  '35': 'Andaman and Nicobar Islands', '36': 'Telangana', '37': 'Andhra Pradesh', '38': 'Ladakh', '97': 'Other Territory',
};

export function currentFY() {
  const d = new Date(); const y = d.getMonth() >= 3 ? d.getFullYear() : d.getFullYear() - 1;
  return `${y}-${String((y + 1) % 100).padStart(2, '0')}`;
}

// Small shared cache for client list (used by many screens)
let clientsCache = null;
export async function getClients(force = false) {
  if (!clientsCache || force) clientsCache = await api('/clients').then((r) => Array.isArray(r) ? r : (r?.clients || []));
  return clientsCache;
}
export function invalidateClients() { clientsCache = null; }
