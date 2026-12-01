// PWA: service worker registration + install prompt handling.
import { modal, toast, icon } from './ui.js';

let deferred = null;
const listeners = new Set();
const notify = () => listeners.forEach((fn) => fn(installState()));

export const isStandalone = () => window.matchMedia('(display-mode: standalone)').matches || window.matchMedia('(display-mode: window-controls-overlay)').matches || window.navigator.standalone === true;
export const isIOS = () => /iphone|ipad|ipod/i.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);

export function installState() {
  if (isStandalone()) return 'installed';
  if (deferred) return 'available';
  if (isIOS()) return 'ios';
  return 'manual';
}
export function onInstallChange(fn) { listeners.add(fn); return () => listeners.delete(fn); }

window.addEventListener('beforeinstallprompt', (e) => { e.preventDefault(); deferred = e; notify(); });
window.addEventListener('appinstalled', () => { deferred = null; toast('App install ho gaya ✓', 'success'); notify(); });

export async function promptInstall() {
  const st = installState();
  if (st === 'available') {
    deferred.prompt();
    const { outcome } = await deferred.userChoice.catch(() => ({ outcome: 'dismissed' }));
    deferred = null; notify();
    if (outcome === 'accepted') toast('Install ho raha hai…', 'success');
    return;
  }
  if (st === 'installed') { toast('App pehle se install hai ✓', 'success'); return; }
  const ios = st === 'ios';
  await modal({
    title: 'App install kaise karein',
    body: ios
      ? `<ol class="steps">
          <li>Safari mein ye page kholein (Chrome iPhone par install nahi karta).</li>
          <li>Neeche <strong>Share</strong> button dabaayein <span class="share-ic" aria-hidden="true">⬆︎</span>.</li>
          <li><strong>"Add to Home Screen"</strong> chunein, phir <strong>Add</strong>.</li>
          <li>Home screen par <strong>CA Office</strong> icon se kholein.</li></ol>`
      : `<ol class="steps">
          <li><strong>PC (Chrome/Edge):</strong> address bar ke right mein ${icon('install')} <em>Install</em> icon dabaayein, ya menu ⋮ → <strong>"Install AI CA Office"</strong> / <em>Apps → Install this site as an app</em>.</li>
          <li><strong>Android (Chrome):</strong> menu ⋮ → <strong>"Install app"</strong> / <em>"Add to Home screen"</em>.</li>
          <li>Install option na dikhe to page HTTPS (tunnel URL) ya <code>localhost</code> se kholein — LAN IP (http://192.168…) par browser install allow nahi karta.</li></ol>`,
    actions: [{ label: 'Theek hai', value: true, cls: 'btn-primary' }],
  });
}

export function registerSW() {
  if (!('serviceWorker' in navigator)) return;
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js', { scope: '/' }).then((reg) => {
      reg.addEventListener('updatefound', () => {
        const nw = reg.installing;
        nw?.addEventListener('statechange', () => {
          if (nw.state === 'installed' && navigator.serviceWorker.controller) toast('Naya version aa gaya — page refresh karein.', 'info', 6000);
        });
      });
    }).catch((e) => console.warn('SW register failed', e));
  });
}
