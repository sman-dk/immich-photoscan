/** Texts are written in English in the code and looked up in locales/<language>.json. {name} is filled in from values. */
export const LANG = document.documentElement.lang || 'en';
const texts = LANG === 'en' ? {} : await fetch(`/static/locales/${LANG}.json`).then(r => r.ok ? r.json() : {}).catch(() => ({}));
export const t = (text, values) => (texts[text] ?? text).replace(/\{(\w+)\}/g, (m, k) => values?.[k] ?? m);

export const $ = (s, r = document) => r.querySelector(s);
export function h(tag, props = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k === 'class') e.className = v;
    else if (k in e && !k.startsWith('aria') && k !== 'list') e[k] = v;
    else e.setAttribute(k, v === true ? '' : v);
  }
  e.append(...kids.flat(9).filter(x => x != null && x !== false));
  return e;
}
export async function api(method, url, body) {
  let r;
  try {
    r = await fetch('/api' + url, {method, headers: body ? {'Content-Type': 'application/json'} : {}, body: body && JSON.stringify(body)});
  } catch { throw new Error(t('No connection to the immich-photoscan server.')); }
  if (r.status === 401) { location = '/login'; throw new Error(t('Log in again.')); }
  const j = await r.json().catch(() => null);
  if (!r.ok) throw new Error(typeof j?.detail === 'string' ? j.detail : t('The value was not accepted.'));
  return j;
}
let timer;
export function toast(msg, action, fn) {
  const el = $('#toast');
  el.replaceChildren(h('span', {}, msg), action ? h('button', {onclick: () => { el.classList.remove('show'); fn(); }}, action) : '');
  el.classList.add('show');
  clearTimeout(timer);
  timer = setTimeout(() => el.classList.remove('show'), action ? 9000 : 5000);
}
export const guard = fn => async (...a) => { try { return await fn(...a); } catch (e) { toast(e.message); } };
export const store = {
  get(k, d) { try { return JSON.parse(localStorage.getItem('fs-' + k)) ?? d; } catch { return d; } },
  set(k, v) { try { localStorage.setItem('fs-' + k, JSON.stringify(v)); } catch {} },
};
export const img = (p, size = 400) => `/api/photos/${p.id}/image?size=${size}&v=${p.key}`;
export function modal(title, body, cls = '') {
  const d = h('dialog', {class: cls, 'aria-label': title}, h('div', {class: 'stack'}, h('h2', {}, title), body));
  document.body.append(d);
  d.addEventListener('close', () => d.remove());
  d.showModal();
  return d;
}
export function ask(title, text, yes) {
  return new Promise(res => {
    let ok = false;
    const d = modal(title, [h('p', {}, text), h('div', {class: 'row'},
      h('button', {class: 'primary', onclick: () => { ok = true; d.close(); }}, yes), h('button', {onclick: () => d.close()}, t('Cancel')))], 'slim');
    d.addEventListener('close', () => res(ok));
  });
}
export const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
