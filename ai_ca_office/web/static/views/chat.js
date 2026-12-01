import { api, fileUrl, fmtTime, inr } from '../api.js';
import { esc, icon, toast, errorToast, richText, channelBadge, confirmDialog, promptDialog, typeYesDialog, empty, spinner } from '../ui.js';

const POLL_MS = 4000;

export default async function chat({ el, go, refreshBadges }) {
  let alive = true;
  let lastId = 0;
  let filter = 'all';
  const msgs = [];
  let pollTimer; let polling = false;
  let rec = null; let recChunks = []; let recStart = 0; let recTimer;

  el.classList.add('view-chat');
  el.innerHTML = `
    <div class="chat">
      <div class="chat-filter seg" role="tablist" aria-label="Channel filter">
        ${[['all', 'Sab'], ['whatsapp', 'WhatsApp'], ['web', 'App'], ['telegram', 'Telegram']].map(([k, l]) => `<button role="tab" class="seg-btn" data-ch="${k}" aria-selected="${k === filter}">${l}</button>`).join('')}
      </div>
      <div class="chat-feed" id="feed" role="log" aria-live="polite" aria-label="Messages">${spinner('Messages load ho rahe hain…')}</div>
      <div class="chat-hints" id="hints">
        ${['/pending', '/due', 'HDFC se rent 12000', '/ledgers', '/help'].map((h) => `<button class="chip chip-btn" data-hint="${esc(h)}">${esc(h)}</button>`).join('')}
      </div>
      <form class="composer" id="composer" autocomplete="off">
        <input type="file" id="file-in" accept="image/*,application/pdf,.xlsx,.xls,.csv" hidden>
        <input type="file" id="cam-in" accept="image/*" capture="environment" hidden>
        <button type="button" class="icon-btn" data-act="attach" aria-label="File attach karein" title="File attach">${icon('clip')}</button>
        <button type="button" class="icon-btn only-touch" data-act="camera" aria-label="Camera se photo" title="Camera">${icon('camera')}</button>
        <label class="sr-only" for="msg">Message</label>
        <textarea id="msg" rows="1" placeholder="Command likhein… e.g. “HDFC se rent 12000”" enterkeyhint="send"></textarea>
        <button type="button" class="icon-btn" data-act="mic" aria-label="Voice record karein" title="Voice">${icon('mic')}</button>
        <button type="submit" class="icon-btn icon-btn-primary" aria-label="Bhejein" title="Bhejein">${icon('send')}</button>
      </form>
      <div class="rec-bar" id="rec-bar" hidden><span class="rec-dot" aria-hidden="true"></span><span id="rec-time">0:00</span> Recording… <button class="btn btn-sm btn-ghost" data-act="rec-cancel">Cancel</button><button class="btn btn-sm btn-primary" data-act="rec-stop">${icon('stop')} Bhejein</button></div>
    </div>`;

  const feed = el.querySelector('#feed');
  const input = el.querySelector('#msg');

  const nearBottom = () => feed.scrollHeight - feed.scrollTop - feed.clientHeight < 120;
  const toBottom = () => { feed.scrollTop = feed.scrollHeight; };

  function bubble(m) {
    const meta = m.meta || {};
    const mine = m.direction === 'in';
    const buttons = (meta.buttons || []).map((b) => `<button class="btn btn-sm btn-ghost msg-btn" data-btn="${esc(b.id)}">${esc(b.title || b.id)}</button>`).join('');
    const file = meta.file ? `<a class="msg-file" href="${fileUrl(meta.file)}" target="_blank" rel="noopener">${icon('file')} ${esc(String(meta.file).split(/[\\/]/).pop())}</a>` : '';
    const draft = meta.draft_id ? `<a class="link small" href="#/entries/${encodeURIComponent(meta.draft_id)}">Entry #${esc(meta.draft_id)} kholein →</a>` : '';
    const who = mine ? (m.peer && m.peer !== 'web' ? esc(m.peer) : 'Aap') : 'AI Office';
    return `<div class="msg ${mine ? 'msg-in' : 'msg-out'} ${m._local ? 'msg-local' : ''} ${m._pending ? 'msg-pending' : ''}" data-id="${esc(m.id)}">
      <div class="msg-head">${channelBadge(m.channel)}<span class="msg-who">${who}</span><time class="muted">${esc(m._pending ? 'bhej rahe…' : fmtTime(m.created_at))}</time></div>
      ${m.text ? `<div class="msg-text">${richText(m.text)}</div>` : ''}
      ${m._html || ''}
      ${file}${draft}
      ${buttons ? `<div class="msg-btns">${buttons}</div>` : ''}
    </div>`;
  }

  function paint() {
    const stick = nearBottom();
    const shown = msgs.filter((m) => filter === 'all' || m.channel === filter);
    feed.innerHTML = shown.length ? shown.map(bubble).join('') : empty('Abhi koi message nahi', 'Neeche command likhein ya bill attach karein. WhatsApp messages bhi yahin dikhenge.', 'chat');
    if (stick) toBottom();
  }

  async function poll(first = false) {
    if (polling || !alive) return;
    polling = true;
    try {
      const rows = await api('/messages', { query: { since_id: lastId || undefined, limit: first ? 100 : 50 } });
      if (!alive) return;
      const fresh = (rows || []).filter((r) => r.id > lastId);
      if (fresh.length) {
        for (const r of fresh) {
          if (typeof r.meta === 'string') { try { r.meta = JSON.parse(r.meta); } catch { r.meta = {}; } }
          // drop optimistic copies that are now confirmed by the server
          const dup = msgs.findIndex((m) => m._pending !== undefined && m._local && m.direction === r.direction && m.text === r.text);
          if (dup >= 0) msgs.splice(dup, 1);
          msgs.push(r);
          lastId = Math.max(lastId, r.id);
        }
        paint();
      } else if (first) paint();
    } catch (e) {
      if (first) { feed.innerHTML = `<div class="empty error"><p class="empty-title">Messages load nahi hue</p><p class="muted">${esc(e.message)}</p></div>`; }
    } finally { polling = false; }
  }

  function addLocal(m) { const x = { id: 'l' + Date.now() + Math.random(), created_at: new Date().toISOString(), channel: 'web', _local: true, meta: {}, ...m }; msgs.push(x); paint(); toBottom(); return x; }

  function addResult(r, before) {
    // Show agent reply only if the server did not log an outgoing message for it.
    setTimeout(async () => {
      await poll();
      const gotOut = msgs.some((m) => !m._local && m.direction === 'out' && m.id > before);
      if (!gotOut && r) {
        const btns = (r.draft_ids || []).flatMap((id) => [{ id: `approve:${id}`, title: '✅ Approve' }, { id: `edit:${id}`, title: '✏️ Dekhein' }]);
        addLocal({ direction: 'out', text: [r.text, r.needs_input].filter(Boolean).join('\n\n') || (r.ok ? 'Ho gaya ✓' : 'Nahi ho paya'),
          meta: { buttons: btns }, _html: (r.files || []).map((f) => `<a class="msg-file" href="${fileUrl(f)}" target="_blank" rel="noopener">${icon('download')} ${esc(f.split(/[\\/]/).pop())}</a>`).join('') });
      }
    }, 300);
  }

  async function sendText(text) {
    text = text.trim(); if (!text) return;
    const before = lastId;
    const local = addLocal({ direction: 'in', text, _pending: true });
    try {
      const r = await api('/chat', { method: 'POST', body: { text } });
      local._pending = false; paint();
      addResult(r, before);
      if (r?.draft_ids?.length) refreshBadges?.();
    } catch (e) {
      local._pending = false; local.text += '\n⚠️ Nahi gaya: ' + e.message; paint();
    }
  }

  async function sendFile(file) {
    if (!file) return;
    if (file.size > 25 * 1024 * 1024) return toast('File 25 MB se badi hai', 'error');
    const before = lastId;
    const local = addLocal({ direction: 'in', text: `📎 ${file.name}`, _pending: true });
    const fd = new FormData(); fd.append('file', file, file.name);
    try {
      const r = await api('/upload', { method: 'POST', form: fd });
      local._pending = false; paint();
      addResult(r, before);
      if (r?.draft_ids?.length) refreshBadges?.();
    } catch (e) { local._pending = false; local.text += '\n⚠️ Upload fail: ' + e.message; paint(); }
  }

  // ---- voice ----
  async function startRec() {
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') return toast('Is browser mein voice recording support nahi hai (HTTPS chahiye).', 'error');
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const type = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg'].find((t) => MediaRecorder.isTypeSupported?.(t)) || '';
      rec = new MediaRecorder(stream, type ? { mimeType: type } : undefined);
      recChunks = [];
      rec.ondataavailable = (e) => e.data.size && recChunks.push(e.data);
      rec.start();
      recStart = Date.now();
      el.querySelector('#rec-bar').hidden = false; el.querySelector('#composer').hidden = true;
      recTimer = setInterval(() => { const s = Math.floor((Date.now() - recStart) / 1000); el.querySelector('#rec-time').textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`; if (s >= 120) stopRec(true); }, 500);
    } catch (e) { toast('Mic permission nahi mili: ' + e.message, 'error'); }
  }
  function stopRec(send) {
    if (!rec) return;
    const r = rec; rec = null; clearInterval(recTimer);
    el.querySelector('#rec-bar').hidden = true; el.querySelector('#composer').hidden = false;
    r.onstop = async () => {
      r.stream.getTracks().forEach((t) => t.stop());
      if (!send) return;
      const mime = r.mimeType || 'audio/webm';
      const blob = new Blob(recChunks, { type: mime });
      if (blob.size < 500) return toast('Recording bahut chhoti thi', 'error');
      const ext = mime.includes('mp4') ? 'm4a' : mime.includes('ogg') ? 'ogg' : 'webm';
      const before = lastId;
      const local = addLocal({ direction: 'in', text: '🎤 Voice note…', _pending: true });
      const fd = new FormData(); fd.append('audio', blob, `voice.${ext}`);
      try {
        const res = await api('/voice', { method: 'POST', form: fd });
        local._pending = false; local.text = `🎤 “${res?.text || '(samajh nahi aaya)'}”`;
        if (res?.data?.confirm) local.text += `\n⚠️ ${res.data.confirm}`;
        paint();
        const reply = res?.data?.reply;
        addResult(typeof reply === 'string' ? { ok: true, text: reply } : (reply || null), before);
      } catch (e) { local._pending = false; local.text = '🎤 Voice fail: ' + e.message; paint(); }
    };
    r.stop();
  }

  // ---- action buttons from meta ----
  async function handleButton(id, btn) {
    const [act, arg] = String(id).split(':');
    try {
      if (act === 'approve' || act === 'yes') {
        const d = await api(`/drafts/${arg}`);
        let confirm;
        if (d.needs_big_confirm && !d.big_confirmed) { confirm = await typeYesDialog(d.amount, `${d.voucher_type} · ${d.voucher?.party || ''}`); if (confirm !== 'YES') return; }
        else if (!(await confirmDialog(`Entry #${arg} approve karein?`, `${d.voucher_type} · ${d.voucher?.party || ''} · ${inr(d.amount)}\nTally mein post hogi.`, { okLabel: 'Approve karein' }))) return;
        btn.disabled = true;
        const r = await api(`/drafts/${arg}/approve`, { method: 'POST', body: confirm ? { confirm } : {} });
        toast(r?.text || 'Approve ho gaya ✓', r?.ok === false ? 'error' : 'success', 5000);
        refreshBadges?.(); poll();
      } else if (act === 'reject') {
        const reason = await promptDialog(`Entry #${arg} reject karein`, 'Reason (optional)', { okLabel: 'Reject karein' });
        if (reason === null) return;
        btn.disabled = true;
        const r = await api(`/drafts/${arg}/reject`, { method: 'POST', body: { reason } });
        toast(r?.text || 'Reject ho gaya', r?.ok === false ? 'error' : 'success'); refreshBadges?.(); poll();
      } else if (act === 'edit' || act === 'view' || act === 'draft') {
        go(`entries/${arg}`);
      } else if (act === 'undo') {
        if (!(await confirmDialog(`Entry #${arg} undo karein?`, 'Voucher Tally se delete hoga.', { okLabel: 'Undo karein', danger: true }))) return;
        const r = await api(`/drafts/${arg}/undo`, { method: 'POST', body: { confirm: true } });
        toast(r?.text || 'Undo ho gaya', r?.ok === false ? 'error' : 'success'); poll();
      } else {
        await sendText(btn.textContent.trim() || id);
      }
    } catch (e) { btn.disabled = false; errorToast(e); }
  }

  // ---- events ----
  el.addEventListener('click', (e) => {
    const b = e.target.closest('button'); if (!b) return;
    if (b.dataset.ch) { filter = b.dataset.ch; el.querySelectorAll('[data-ch]').forEach((x) => x.setAttribute('aria-selected', String(x === b))); paint(); toBottom(); }
    if (b.dataset.hint) { input.value = b.dataset.hint; input.focus(); autosize(); }
    if (b.dataset.btn) handleButton(b.dataset.btn, b);
    const act = b.dataset.act;
    if (act === 'attach') el.querySelector('#file-in').click();
    if (act === 'camera') el.querySelector('#cam-in').click();
    if (act === 'mic') startRec();
    if (act === 'rec-stop') stopRec(true);
    if (act === 'rec-cancel') stopRec(false);
  });
  ['#file-in', '#cam-in'].forEach((s) => el.querySelector(s).addEventListener('change', (e) => { sendFile(e.target.files[0]); e.target.value = ''; }));
  const autosize = () => { input.style.height = 'auto'; input.style.height = Math.min(input.scrollHeight, 140) + 'px'; };
  input.addEventListener('input', autosize);
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); el.querySelector('#composer').requestSubmit(); } });
  el.querySelector('#composer').addEventListener('submit', (e) => { e.preventDefault(); const t = input.value; input.value = ''; autosize(); sendText(t); });

  // drag & drop file onto chat
  feed.addEventListener('dragover', (e) => { e.preventDefault(); feed.classList.add('drag'); });
  feed.addEventListener('dragleave', () => feed.classList.remove('drag'));
  feed.addEventListener('drop', (e) => { e.preventDefault(); feed.classList.remove('drag'); sendFile(e.dataTransfer.files[0]); });

  await poll(true);
  toBottom();
  pollTimer = setInterval(() => { if (document.visibilityState === 'visible') poll(); }, POLL_MS);
  return () => { alive = false; clearInterval(pollTimer); if (rec) stopRec(false); el.classList.remove('view-chat'); };
}
