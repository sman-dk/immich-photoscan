import {$, api, toast, t} from './lib.js';
import {scanPage} from './scan.js';
import {reviewPage} from './review.js';
import {uploadPage} from './upload.js';
import {settingsPage} from './settings.js';

const PAGES = {scan: scanPage, review: reviewPage, upload: uploadPage, settings: settingsPage};
const app = {lists: null, status: null, poll, async reload() { const l = await api('GET', '/lists'); app.lists ? Object.assign(app.lists, l) : app.lists = l; }};
let page = null, rev = -1, timer, busy = false, again = false, nav = 0, offline = false;

async function poll() {
  if (busy) { again = true; return; }
  busy = true; clearTimeout(timer);
  try {
    app.status = await api('GET', '/status');
    loaded ??= app.status.version;
    $('#ver').textContent = 'v' + loaded;
    if (app.status.version !== loaded) newVersion();
    $('#n-scan').textContent = app.status.unprepared || '';
    const changed = app.status.rev !== rev;
    if (changed) { rev = app.status.rev; await app.reload(); badges(); }
    await page?.refresh(changed);
    offline = false;
  } catch (e) { if (!offline) toast(e.message); offline = true; }
  busy = false;
  const fast = app.status?.job.active || app.status?.processing;
  timer = setTimeout(poll, again ? 0 : document.hidden ? 15000 : fast ? 600 : 2500); again = false;
}
// The server was updated while the page was open: load the new interface, but do not interrupt anything in progress
let loaded = null, reloading = false;
async function newVersion() {
  if (reloading) return;
  if (document.querySelector('dialog, .facepop') || document.activeElement?.matches('input:not([type=range],[type=checkbox]), textarea')) return toast(t('immich-photoscan has been updated. The page needs to be reloaded.'), t('Reload'), () => location.reload());
  reloading = true;
  page?.leave(); page = null; // saves the last thing written
  setTimeout(() => location.reload(), 600);
}
async function badges() {
  const p = await api('GET', '/photos').catch(() => []);
  $('#n-review').textContent = p.filter(x => !x.approved).length || '';
  $('#n-upload').textContent = p.filter(x => x.approved && x.status !== 'uploaded').length || '';
}
async function route() {
  const n = ++nav, name = PAGES[location.hash.slice(1)] ? location.hash.slice(1) : 'scan';
  document.querySelectorAll('nav a').forEach(a => a.hash === '#' + name ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current'));
  page?.leave(); page = null;
  try { const p = await PAGES[name]($('#main'), app); if (n === nav) page = p; else p.leave(); } catch (e) { toast(e.message); }
}
addEventListener('hashchange', route);
document.addEventListener('visibilitychange', () => document.hidden || poll());
window.L.Icon.Default.imagePath = '/static/vendor/leaflet/images/';
(async () => { try { [app.status] = await Promise.all([api('GET', '/status'), app.reload()]); rev = app.status.rev; badges(); await route(); } catch (e) { toast(e.message); } poll(); })();
