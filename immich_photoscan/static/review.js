import {h, api, guard, toast, img, store, t} from './lib.js';
import {metaForm} from './form.js';
import {faceStage, peopleNote} from './faces.js';

const FIELD = {date: t('Date'), place: t('Place'), people: t('People'), description: t('Description')};

export async function reviewPage(root, app) {
  let all = [], list = [], cur = null, form = null, view = null, pending = 0, note = null, filter = store.get('filter', 'todo'), alive = true, saving = Promise.resolve();
  const stage = h('div', {class: 'stage'}), strip = h('div', {class: 'strip', 'aria-label': t('Photos')}), panel = h('aside', {class: 'side right stack', 'aria-label': t('Details')});
  const pick = h('select', {style: 'width:auto', 'aria-label': t('Show'), onchange: guard(async () => { await flush(); filter = pick.value; store.set('filter', filter); apply(); show(list[0]); })}), count = h('span', {class: 'dim small'});
  root.classList.add('review');
  root.replaceChildren(h('section', {class: 'center'}, h('div', {class: 'tools'}, pick, count, h('span', {style: 'flex:1'}), h('button', {onclick: () => step(-1), 'aria-label': t('Previous photo')}, '←'), h('button', {onclick: () => step(1), 'aria-label': t('Next photo')}, '→'),
    h('button', {onclick: () => turn(-1), 'aria-label': t('Rotate left')}, '↺'), h('button', {onclick: () => turn(1), 'aria-label': t('Rotate right')}, '↻')), stage, strip), panel);

  const drawPick = () => {
    const o = [['todo', t('To be reviewed')], ['all', t('All photos')], ...app.lists.stacks.map(s => ['s' + s.id, s.name])];
    if (!o.some(x => x[0] === filter)) filter = 'todo';
    pick.replaceChildren(...o.map(([v, name]) => h('option', {value: v, selected: v === filter}, name)));
  };
  // The current photo stays in the list even if it has just been approved
  const apply = () => { list = all.filter(p => filter === 'all' || (filter === 'todo' ? !p.approved || p.id === cur?.id : p.stack_id === +filter.slice(1))); };
  const flush = async () => { await form?.flush(); await saving; };
  // Edits are sent in order, so the latest always wins
  const save = b => { const id = cur.id; pending++; return saving = saving.then(guard(async () => { try { const p = await api('PATCH', '/photos/' + id, b); pending--; merge(p); } catch (e) { pending--; throw e; } app.poll(); })); };
  const setFaces = faces => { cur.faces = faces; save({faces}); form?.redrawPeople(); };
  const people = {boxes: true, date: () => cur?.date, people: () => (cur?.faces || []).filter(f => f.person).map(f => ({id: f.person, boxed: !!f.rect})),
    add(id) { setFaces([...cur.faces, {id: 'c' + Math.random().toString(36).slice(2, 10), person: id, rect: null}]); view?.redraw(); },
    remove(id) { setFaces(cur.faces.filter(f => f.person !== id || f.rect).map(f => f.person === id ? {...f, person: null} : f)); view?.redraw(); }};
  const merge = p => { const i = all.findIndex(x => x.id === p.id); if (i >= 0) all[i] = p; if (cur?.id === p.id) { const k = cur.key; if (pending) p.faces = cur.faces; cur = p; if (k !== p.key) drawStage(); else view?.redraw(); form?.redrawPeople(); drawTop(); } apply(); drawStrip(); };
  const turn = guard(async n => { if (cur) await save({quarter: (cur.quarter + n + 4) % 4}); });
  const step = guard(async n => { await flush(); const i = list.findIndex(p => p.id === cur?.id), to = list[i + n]; if (to) { show(to); apply(); drawStrip(); } });
  const approve = guard(async () => {
    if (!cur) return;
    await flush();
    if (!cur.approved && cur.missing.length) { form.point(cur.missing); return toast(t('Still missing: {list}.', {list: cur.missing.map(k => FIELD[k]).join(', ')})); }
    const id = cur.id, i = list.findIndex(p => p.id === id);
    merge(await api('PATCH', '/photos/' + id, {approved: true}));
    const next = list.slice(i + 1).find(p => !p.approved) || list.find(p => !p.approved);
    await app.reload();
    cur = null; apply(); show(next); app.poll();
    if (!next) toast(t('All photos in this view have been reviewed.'));
  });
  const remove = guard(async () => {
    await flush();
    const p = cur, i = list.findIndex(x => x.id === p.id);
    await api('DELETE', '/photos/' + p.id);
    all = all.filter(x => x.id !== p.id); cur = null; apply(); show(list[Math.min(i, list.length - 1)]);
    toast(p.immich_url ? t('Photo deleted here. It is still in Immich.') : t('Photo deleted.'), t('Undo'), guard(async () => { await api('POST', `/photos/${p.id}/restore`); all = await api('GET', '/photos'); show(all.find(x => x.id === p.id)); apply(); drawStrip(); }));
  });
  const top = h('div', {class: 'stack tight'}), ok = h('button', {class: 'primary', onclick: () => approve(), title: 'Ctrl + Enter'});
  function drawTop() {
    ok.textContent = cur.approved ? t('Next') : t('Approve and next');
    form?.querySelectorAll('.lacks').forEach(f => cur.missing.includes(f.dataset.field) || f.classList.remove('lacks'));
    top.replaceChildren(...[
      cur.dups.length && h('div', {class: 'note warn stack tight'}, h('strong', {}, t('Looks like a photo you already have')), h('div', {class: 'pthumbs'}, cur.dups.slice(0, 3).map(i => { const d = all.find(x => x.id === i); return d && h('button', {'aria-label': t('Show photo {n}', {n: i}), onclick: guard(async () => { await flush(); show(d); })}, h('img', {src: img(d), alt: ''})); })),
        h('div', {class: 'row'}, h('button', {onclick: remove}, t('Delete this one')), h('button', {onclick: guard(async () => { await api('POST', `/photos/${cur.id}/not-duplicate`, {ids: cur.dups}); cur.dups = []; drawTop(); })}, t('Keep both')))),
      cur.approved && h('p', {class: 'dim small'}, t('✓ Reviewed. Edits are saved as you go.'))].filter(Boolean));
    top.hidden = !top.children.length;
  }
  function drawStage() {
    view?.destroy();
    view = cur ? faceStage(img(cur, 1600), cur.full_description || t('Photo'), app.lists, {get: () => cur?.faces || [], set: setFaces, date: () => cur?.date, size: (cur.quarter % 2 ? [cur.box.h, cur.box.w] : [cur.box.w, cur.box.h]).map(x => Math.max(1, Math.round(x))), full: `/api/photos/${cur.id}/image?full=1&v=${cur.key}`}) : null;
    stage.replaceChildren(view || h('div', {class: 'empty'}, h('h2', {}, all.length ? t('Nothing left to review here') : t('No photos yet')), h('p', {}, all.length ? t('Choose All photos to edit them, or go to Upload.') : t('Prepare a scan on the Scan page and send it to review.'))));
  }
  function drawStrip() {
    const x = strip.scrollLeft;
    strip.replaceChildren(...list.map(p => h('button', {'aria-label': p.full_description || t('Photo {n}', {n: p.id}), 'aria-current': p.id === cur?.id ? 'true' : null, onclick: guard(async () => { await flush(); show(p); })}, h('img', {src: img(p), alt: '', loading: 'lazy'}), p.approved && h('span', {class: 'tick', 'aria-label': t('Reviewed')}, '✓'))));
    strip.scrollLeft = x;
    count.textContent = cur ? t('{n} of {total}', {n: list.findIndex(p => p.id === cur.id) + 1, total: list.length}) : '';
  }
  function show(p) {
    cur = p ? all.find(x => x.id === p.id) || p : null;
    drawStage(); drawStrip();
    strip.querySelector('[aria-current]')?.scrollIntoView({block: 'nearest', inline: 'center'});
    panel.hidden = !cur;
    if (!cur) { form = null; return panel.replaceChildren(); }
    drawTop();
    form = metaForm(cur, app.lists, save, app.reload, {people, rules: app.lists.required});
    panel.scrollTop = 0;
    panel.replaceChildren(top, note || '', form, ok, h('div', {class: 'row'}, h('a', {class: 'btn', href: `/api/photos/${cur.id}/file`}, t('Get file')), h('button', {onclick: remove}, t('Delete photo')),
        h('button', {title: t('Send the whole scan back so crop and colours can be edited'), onclick: guard(async () => { await flush(); const id = cur.scan_id; await api('POST', `/scans/${id}/ready`, {ready: false}); store.set('open', id); location.hash = '#scan'; })}, t('Edit crop'))),
      h('p', {class: 'dim small'}, t('Shortcuts: Ctrl+Enter approves, ← → changes photo, R rotates, P names the next face, + and − zoom.')));
  }
  const keys = e => {
    if (document.querySelector('dialog')) return;
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); document.activeElement?.blur(); return approve(); }
    if (e.target.closest('input,textarea,select') || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === 'ArrowLeft') step(-1); else if (e.key === 'ArrowRight') step(1); else if (e.key.toLowerCase() === 'r') turn(e.shiftKey ? -1 : 1);
    else if (e.key.toLowerCase() === 'p') { e.preventDefault(); view?.openNext(); } else if (e.key === 'Delete' || e.key === 'Backspace') view?.removeSelected();
    else if (view?.zoomKey(e.key)) e.preventDefault();
  };
  document.addEventListener('keydown', keys);
  drawPick();
  all = await api('GET', '/photos');
  const want = all.find(p => p.id === store.get('show', null)); store.set('show', null); // opened from the Upload page
  if (alive) {
    apply();
    if (want && !list.includes(want)) { filter = 'all'; store.set('filter', filter); drawPick(); apply(); }
    show(want || list[0]);
  }
  peopleNote().then(n => { note = n; if (alive && n && cur) panel.insertBefore(n, form); });
  return {
    async refresh(changed) {
      if (!changed) return;
      const x = await api('GET', '/photos');
      if (!alive) return;
      all = x;
      if (cur) { const n = all.find(p => p.id === cur.id); if (!n) { cur = null; apply(); return show(list[0]); } const k = cur.key; if (pending || view?.busy()) n.faces = cur.faces; cur = n; if (k !== n.key) drawStage(); else view?.redraw(); if (!panel.contains(document.activeElement)) form?.redrawPeople(); drawTop(); apply(); drawStrip(); }
      else { apply(); if (list.length) show(list[0]); }
    },
    leave() { alive = false; form?.flush(); view?.destroy(); document.removeEventListener('keydown', keys); root.classList.remove('review'); },
  };
}
