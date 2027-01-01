import {h, api, guard, toast, ask, img, store, t} from './lib.js';
import {tokens} from './form.js';

const NAME = {new: t('Not uploaded'), uploaded: t('✓ Uploaded'), changed: t('Changed since upload'), failed: t('Failed'), missing: t('Deleted in Immich'), queued: t('Queued'), uploading: t('Uploading …')};
const FILTERS = [['all', t('All')], ['new', t('Not uploaded')], ['changed', t('Changed')], ['failed', t('Failed')], ['uploaded', t('Uploaded')], ['missing', t('Deleted in Immich')]];

export async function uploadPage(root, app) {
  let all = [], sel = new Set(), filter = 'all', alive = true, tags = [];
  const std = (await api('GET', '/settings')).tags, tagBox = h('div', {style: 'max-width:620px'});
  const drawTags = () => { tags = [...std]; tagBox.replaceChildren(tokens(t('Tags for this upload'), 'tags', {tags}, app.lists.tags, x => { tags = x.tags; }), h('p', {class: 'dim small', style: 'margin-top:6px'}, t('Added to every selected photo, including those already uploaded. '), h('a', {href: '#settings', style: 'color:var(--acc)'}, t('Edit default tags')))); };
  drawTags();
  const conn = h('p', {class: 'dim small'}, t('Checking the connection to Immich …')), chips = h('div', {class: 'chips'}), grid = h('div', {class: 'grid'}), info = h('span', {class: 'dim'});
  const send = h('button', {class: 'primary'}, t('Upload selected'));
  const del = h('button', {}, t('Delete selected'));
  const busy = p => p.status === 'queued' || p.status === 'uploading';
  const shown = () => all.filter(p => filter === 'all' || p.status === filter);
  const choose = f => { sel = new Set(shown().filter(p => !busy(p) && f(p)).map(p => p.id)); draw(); };
  root.replaceChildren(h('div', {class: 'page'}, h('div', {class: 'row'}, h('h1', {class: 'grow'}, t('Upload to Immich')), h('button', {onclick: guard(async e => {
    const b = e.currentTarget; b.disabled = true;
    try { const r = await api('POST', '/immich/check'); toast(r.untagged ? t('{n} photos lack tags in Immich and are marked as changed. Upload them again.', {n: r.untagged}) : r.missing ? t('{n} of {total} uploaded photos have been deleted in Immich.', {n: r.missing, total: r.checked}) : t('All {n} uploaded photos are still in Immich.', {n: r.checked})); app.poll(); } finally { b.disabled = false; }
  })}, t('Compare with Immich'))), conn,
    h('div', {class: 'stack', style: 'margin-top:14px'}, chips, h('div', {class: 'row'}, h('button', {onclick: () => choose(p => p.approved && p.status !== 'uploaded')}, t('Select all ready')), h('button', {onclick: () => choose(() => true)}, t('Select all shown')), h('button', {onclick: () => choose(() => false)}, t('Clear selection')), info), tagBox, h('div', {class: 'row'}, send, del)), grid));
  send.onclick = guard(async () => { const r = await api('POST', '/immich/upload', {ids: [...sel], tags}); sel.clear(); drawTags(); toast(r.queued === 1 ? t('1 photo has been queued.') : t('{n} photos have been queued.', {n: r.queued})); app.poll(); await load(); });
  del.onclick = guard(async () => {
    const ids = [...sel], n = ids.length;
    if (!await ask(n === 1 ? t('Delete 1 photo?') : t('Delete {n} photos?', {n}), t('They are deleted here only. Photos that are already in Immich stay there.'), t('Delete'))) return;
    await api('POST', '/photos/delete', {ids}); sel.clear();
    toast(n === 1 ? t('1 photo deleted here.') : t('{n} photos deleted here.', {n}), t('Undo'), guard(async () => { await api('POST', '/photos/restore', {ids}); app.poll(); if (alive) await load(); }));
    app.poll(); await load();
  });
  function drawBar() {
    const c = {}; all.forEach(p => c[p.status] = (c[p.status] || 0) + 1); c.all = all.length;
    chips.replaceChildren(...FILTERS.filter(([k]) => k === 'all' || c[k] || k === filter).map(([k, name]) => h('button', {class: k === filter ? 'on' : '', 'aria-pressed': String(k === filter), onclick: () => { filter = k; draw(); }}, `${name} (${c[k] || 0})`)));
    const raw = all.filter(p => sel.has(p.id) && !p.approved).length;
    send.disabled = !sel.size || !app.lists.immich; send.textContent = sel.size ? t('Upload {n} selected', {n: sel.size}) : t('Upload selected');
    del.disabled = !sel.size; del.textContent = sel.size ? t('Delete {n} selected', {n: sel.size}) : t('Delete selected');
    info.textContent = raw ? (raw === 1 ? t('1 of the selected photos has not been reviewed.') : t('{n} of the selected photos have not been reviewed.', {n: raw})) : '';
  }
  function draw() {
    drawBar();
    const l = shown();
    grid.replaceChildren(...(l.length ? l.map(p => h('label', {class: 'card ' + p.status}, h('div', {class: 'im'}, h('img', {src: img(p), alt: p.full_description || t('Photo {n}', {n: p.id}), loading: 'lazy'})),
      h('input', {type: 'checkbox', checked: sel.has(p.id), disabled: busy(p), onchange: e => { e.target.checked ? sel.add(p.id) : sel.delete(p.id); drawBar(); }}),
      h('div', {class: 'tx'}, h('span', {class: 'badge ' + p.status}, NAME[p.status]), h('span', {}, p.full_description || t('No description')), p.place && h('span', {class: 'dim'}, p.place), !p.approved && h('span', {class: 'dim'}, t('Not reviewed')), p.error && h('span', {class: 'err'}, p.error),
        p.immich_url && h('a', {href: p.immich_url, target: '_blank', rel: 'noopener', style: 'color:var(--acc)', onclick: e => e.stopPropagation()}, t('Open in Immich')),
        h('a', {href: '#review', style: 'color:var(--acc)', onclick: e => { e.stopPropagation(); store.set('show', p.id); }}, p.approved ? t('Edit details') : t('Review')))))
      : [h('p', {class: 'dim'}, all.length ? t('No photos with that status.') : t('No photos have been sent to review yet.'))]));
  }
  async function load() {
    const x = await api('GET', '/photos'); if (!alive) return;
    all = x; const ok = new Set(all.filter(p => !busy(p)).map(p => p.id)); sel = new Set([...sel].filter(i => ok.has(i))); draw();
  }
  await load();
  api('GET', '/immich/test').then(r => conn.textContent = t('Connected to {url} (Immich {version})', r), e => { conn.className = 'err'; conn.textContent = e.message; });
  return {refresh: c => c && load(), leave() { alive = false; }};
}
