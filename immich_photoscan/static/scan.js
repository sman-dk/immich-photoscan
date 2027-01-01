import {h, api, guard, toast, store, img, ask, same, t, LANG} from './lib.js';
import {editor} from './editor.js';
import {stackDialog} from './form.js';
import {ADJ, slider} from './settings.js';
import {bigView} from './big.js';

const MAC = /Mac|iPhone|iPad/.test(navigator.platform), UNDO = MAC ? '⌘Z' : 'Ctrl+Z', REDO = MAC ? '⇧⌘Z' : 'Ctrl+Y';
const history = new Map(); // scan -> {last, undo, redo, at, what}; survives switching between pages
const isFilm = s => /transpar|\btpu|\btma|film|slide|negative|positive/i.test(s || ''); // as is_film() in scanner.py
const WHOLE = 1200; // as in worker.py: above this, only the frames are scanned
const snap = photos => photos.map(p => ({id: p.id, box: {...p.box}, quarter: p.quarter, adj: {...p.adj}}));
const near = v => JSON.stringify(v, (k, x) => typeof x === 'number' ? Math.round(x * 100) / 100 : x);
/** What differs between two states, e.g. ['12.adj.contrast'] */
function diff(a, b) {
  const A = new Map(a.map(p => [p.id, p])), B = new Map(b.map(p => [p.id, p])), out = [];
  for (const id of new Set([...A.keys(), ...B.keys()])) {
    const x = A.get(id), y = B.get(id);
    if (!x || !y) { out.push(id + '.felt'); continue; }
    if (near(x.box) !== near(y.box)) out.push(id + '.box');
    if (x.quarter !== y.quarter) out.push(id + '.quarter');
    for (const k in y.adj) if (x.adj[k] !== y.adj[k]) out.push(`${id}.adj.${k}`);
  }
  return out;
}

export async function scanPage(root, app) {
  let scans = [], scan = null, sel = [], ed = null, follow = null, devices = [], opts = null, timer, alive = true, loading = false;
  const device = h('select', {'aria-label': t('Scanner')}), dpi = h('select', {}), source = h('select', {}), stack = h('select', {}), passes = h('select', {}, [[1, t('Normal')], [2, t('Good, 2 passes')], [4, t('Thorough, 4 passes')]].map(([v, name]) => h('option', {value: v, selected: v === store.get('passes', 1)}, name)));
  const go = h('button', {class: 'primary scanbtn', disabled: true}, t('Scan')), msg = h('div'), list = h('div', {class: 'scans stack tight'}), todo = h('div', {class: 'scans stack tight'}), todoBox = h('section', {class: 'todo stack tight', hidden: true}, h('h3', {}, t('Not prepared')), todo);
  const passF = h('label', {class: 'fld'}, h('span', {}, t('Quality')), passes), srcF = h('label', {class: 'fld'}, h('span', {}, t('Source')), source), dpiF = h('label', {class: 'fld'}, h('span', {}, t('Resolution')), dpi), editStack = h('button', {}, t('Edit'));
  const bright = h('input', {type: 'checkbox', checked: store.get('bright', true), onchange: () => store.set('bright', bright.checked)}), brightF = h('label', {class: 'check', title: t('Film comes out of most scanners very dark. Turn this off if yours becomes too light.')}, bright, t('Brighten the film')), hint = h('p', {class: 'dim small'});
  const tools = h('div', {class: 'tools'}), stage = h('div', {class: 'stage'}), panel = h('aside', {class: 'side right stack', 'aria-label': t('Selected photo')}), big = bigView();
  const bigBtn = h('button', {class: 'bigtoggle', title: t('Show the photo large instead of the scan'), onclick: () => big.toggle()});
  const drawBig = () => { bigBtn.textContent = big.pinned ? t('Hide large image') : t('Show large image'); bigBtn.classList.toggle('on', big.pinned); bigBtn.setAttribute('aria-pressed', big.pinned); };
  big.onpin(drawBig); drawBig(); big.follow(panel);
  root.replaceChildren(h('aside', {class: 'side stack'},
    h('div', {class: 'fld'}, h('span', {}, t('Scanner')), h('div', {class: 'row'}, h('div', {class: 'grow'}, device), h('button', {title: t('Look for scanners again'), onclick: () => loadDevices(true)}, t('Search')))),
    srcF, dpiF, passF, brightF, hint,
    h('div', {class: 'fld'}, h('span', {}, t('Batch')), h('div', {class: 'row'}, h('div', {class: 'grow'}, stack), editStack, h('button', {onclick: () => newStack()}, t('New')))),
    go, msg, todoBox, h('h3', {}, t('Sent to review')), list),
    h('section', {class: 'center'}, tools, h('div', {class: 'stagewrap'}, stage, big.el)), panel);

  const loadDevices = async refresh => {
    device.disabled = go.disabled = true; device.replaceChildren(h('option', {}, t('Searching …')));
    try { devices = await api('GET', '/scanners' + (refresh ? '?refresh=true' : '')); } catch (e) { devices = []; toast(e.message); }
    device.replaceChildren(...(devices.length ? devices.map(d => h('option', {value: d.id}, d.name)) : [h('option', {value: ''}, t('No scanner found'))]));
    device.disabled = !devices.length;
    // The one last chosen here, otherwise the one last used. If it is turned off, the choice is still remembered.
    const want = store.get('scanner', null), d = devices.find(x => x.id === want?.id) || devices.find(x => x.key === want?.key) || devices.find(x => x.used);
    if (d) device.value = d.id;
    await loadOptions();
  };
  const loadOptions = async src => {
    opts = null; go.disabled = true;
    if (device.value) {
      try { opts = await api('GET', `/scanners/options?device=${encodeURIComponent(device.value)}` + (src ? '&source=' + encodeURIComponent(src) : '')); }
      catch (e) { toast(e.message); }
    }
    if (!src) { srcF.hidden = !(opts?.sources.length > 1); const films = opts?.films || []; source.replaceChildren(...(opts?.sources || []).map(x => h('option', {value: x, selected: x === opts.source}, films.includes(x) ? t('Slides and film') + (films.length > 1 ? ` (${x})` : '') : x))); }
    const want = store.get('dpi', opts?.dpi);
    dpi.replaceChildren(...(opts?.dpis || []).map(x => h('option', {value: x, selected: x === (opts.dpis.includes(want) ? want : opts.dpi)}, x + ' DPI')));
    drawJob();
  };
  const film = () => isFilm(source.value), areas = () => film() || (+dpi.value > WHOLE && !feeder()); // a preview first
  const feeder = () => /feeder|adf|duplex/i.test(source.value);
  passes.onchange = () => store.set('passes', +passes.value);
  device.onchange = () => { const d = devices.find(x => x.id === device.value); if (d) store.set('scanner', {id: d.id, key: d.key}); loadOptions(); }; source.onchange = () => loadOptions(source.value); dpi.onchange = () => { store.set('dpi', +dpi.value); drawJob(); };
  const drawStacks = () => {
    const cur = store.get('stack', null);
    stack.replaceChildren(h('option', {value: ''}, t('No batch')), ...app.lists.stacks.map(x => h('option', {value: x.id, selected: x.id === cur}, x.name)));
    editStack.hidden = !stack.value;
  };
  stack.onchange = () => { store.set('stack', +stack.value || null); drawStacks(); };
  const afterStack = async id => { store.set('stack', id); await app.reload(); drawStacks(); };
  const newStack = () => stackDialog(app.lists, null, app.reload, afterStack);
  editStack.onclick = () => stackDialog(app.lists, app.lists.stacks.find(x => x.id === +stack.value), app.reload, afterStack);

  go.onclick = guard(async () => {
    go.disabled = true;
    try { follow = (await api('POST', '/scans', {device: device.value, dpi: +dpi.value, source: source.value || null, stack_id: +stack.value || null, passes: feeder() || areas() ? 1 : +passes.value, bright: bright.checked})).id; app.poll(); }
    catch (e) { drawJob(); throw e; }
  });
  function drawJob() {
    const st = app.status, j = st.job;
    go.disabled = j.active || !opts; go.textContent = j.active ? t('Scanning …') : areas() ? t('Preview') : t('Scan');
    passF.hidden = feeder() || areas(); dpiF.hidden = film(); brightF.hidden = !film(); hint.hidden = !areas();
    hint.textContent = film() ? t('Take the white sheet out of the lid and use the film holder. A quick preview comes first, and then only the slides are scanned in high resolution.') : t('At this resolution a quick preview comes first, and then only the frames are scanned. The whole glass would take up several GB.');
    msg.replaceChildren(...(j.active ? [h('div', {class: 'stack tight'}, j.parent && h('span', {class: 'small'}, t('Frame {n} of {total}', {n: j.step, total: j.steps})), h('progress', {max: 100, value: j.progress, 'aria-label': t('Scanning in progress')}), h('button', {onclick: guard(() => api('POST', '/scans/cancel'))}, t('Stop')))]
      : st.processing ? [h('p', {class: 'dim small'}, t('Finding photos. You can start the next scan now.'))] : []));
  }
  // The history follows from what changes, so every action can be undone without special handling
  function record(silent) {
    if (!scan || scan.status !== 'done' || (app.status.job.active && app.status.job.parent === scan.id)) return;
    const state = snap(scan.photos), e = history.get(scan.id);
    if (!e) return void history.set(scan.id, {last: state, undo: [], redo: [], at: 0, what: ''});
    const d = diff(e.last, state);
    if (!d.length) return;
    if (!silent) {
      const what = d.join(), now = Date.now();
      // Quick presses of the arrow keys on the same slider are one step
      if (!(what === e.what && what.includes('.adj.') && now - e.at < 900)) e.undo.push(e.last);
      if (e.undo.length > 200) e.undo.shift();
      e.redo = []; e.what = what; e.at = now;
    }
    e.last = state;
    drawTools();
  }
  let stepping = false, framing = 0; // framing: the number of frames being scanned right now
  const step = guard(async back => {
    if (stepping || !scan || scan.ready || scan.status !== 'done' || ed?.busy() || panel.querySelector('input:active')) return;
    stepping = true;
    try {
      const id = scan.id;
      await flush(); await load(id); // the last change has to enter the history first
      const e = history.get(id), from = back ? e.undo : e.redo, to = back ? e.redo : e.undo, s = from.at(-1);
      if (!s) return;
      const ids = [...new Set(diff(e.last, s).map(x => +x.split('.')[0]))].filter(i => s.some(p => p.id === i));
      await api('PUT', `/scans/${id}/state`, s);
      from.pop(); to.push(e.last); e.what = '';
      const fresh = await api('GET', '/scans/' + id);
      if (scan?.id !== id) { e.last = snap(fresh.photos); return; }
      scan = fresh; record(true);
      sel = ids.length === 1 ? ids : sel.filter(i => scan.photos.some(p => p.id === i)); // show what happened
      drawStage(); drawScans(); app.poll();
    } finally { stepping = false; }
  });
  let unsent = null, sending = Promise.resolve(); // colours not sent yet, and those on their way
  const flush = () => { clearTimeout(timer); const f = unsent; unsent = null; return f ? sending = sending.then(f) : sending; };
  const keys = e => {
    if (!(e.ctrlKey || e.metaKey) || e.altKey || document.querySelector('dialog') || e.target.closest?.('textarea, input:not([type=range],[type=checkbox])')) return;
    const k = e.key.toLowerCase(), back = k === 'z' && !e.shiftKey;
    if (back || k === 'z' || (k === 'y' && !MAC)) { e.preventDefault(); if (!e.repeat || !stepping) step(back); }
  };
  document.addEventListener('keydown', keys);
  const patch = guard(async (id, b) => { await api('PATCH', '/photos/' + id, b); await load(scan.id); app.poll(); });
  const act = (label, fn, extra = {}) => h('button', {onclick: guard(async () => { const r = await fn(); if (r?.id) sel = [r.id]; await load(scan.id); app.poll(); }), ...extra}, label);
  const remove = async ids => {
    for (const i of ids) await api('DELETE', '/photos/' + i);
    sel = [];
    toast(ids.length > 1 ? t('{n} frames deleted. {key} undoes it.', {n: ids.length, key: UNDO}) : t('Frame deleted. {key} undoes it.', {key: UNDO}));
  };
  const setReady = guard(async ready => {
    const id = scan.id;
    await api('POST', `/scans/${id}/ready`, {ready});
    sel = [];
    scans = await api('GET', '/scans');
    const next = ready && scans.filter(s => !s.ready && s.status === 'done').pop(); // oldest first
    await load(next ? next.id : id);
    if (ready) toast(next ? t('Sent to review. Here is the next one.') : t('Sent to review.'), t('Undo'), guard(async () => { await api('POST', `/scans/${id}/ready`, {ready: false}); sel = []; scans = await api('GET', '/scans'); await load(id); app.poll(); }));
    app.poll();
  });
  const delScan = () => h('button', {onclick: guard(async () => {
    const s = scan, text = s.ready || s.photos.some(p => p.approved || p.immich_url) ? t('The original and all photos on it are deleted here for good, including the reviewed ones. Photos that are already in Immich stay there.') : t('The original and all frames on it are deleted for good.');
    if (await ask(t('Delete the scan?'), text, t('Delete for good'))) { await api('DELETE', '/scans/' + s.id); scan = null; sel = []; await loadScans(true); app.poll(); }
  })}, t('Delete scan'));
  /** On a preview: choose the resolution and scan the frames one by one */
  function frameTools() {
    const a = scan.area, mm = scan.photos.reduce((s, {box: b}) => { const r = b.angle * Math.PI / 180, c = Math.abs(Math.cos(r)), n = Math.abs(Math.sin(r)), k = 25.4 / scan.dpi; return s + ((b.w * c + b.h * n) * k + 3) * ((b.w * n + b.h * c) * k + 3); }, 0);
    const size = keep => { const gb = mm * (keep / 25.4) ** 2 * (a.film ? 6 : 3) / 1e9; return gb >= 1 ? gb.toFixed(1).replace('.', LANG === 'en' ? '.' : ',') + ' GB' : Math.max(1, Math.round(gb * 1000)) + ' MB'; };
    const list = a.dpis.flatMap(d => d >= 4800 && a.dpis.includes(d / 2) ? [[d, d / 2], [d, d]] : [[d, d]]);
    const key = a.film ? 'filmdpi' : 'framedpi', best = a.film ? (list.find(([d, k]) => d === 4800 && k < d) || list.filter(([d]) => d <= 2400).at(-1) || list[0]) : [a.dpi, a.dpi];
    const want = (a.film ? store.get(key, null) : null) || best.join('/');
    const pick = h('select', {style: 'width:auto', 'aria-label': t('Resolution'), onchange: () => { if (a.film) store.set(key, pick.value); }}, list.map(([d, k]) => h('option', {value: d + '/' + k, selected: d + '/' + k === want}, (k < d ? t('{dpi} DPI, saved as {keep}', {dpi: d, keep: k}) : d + ' DPI') + (mm ? ' · ' + t('up to {size}', {size: size(k)}) : ''))));
    const dust = h('input', {type: 'checkbox', checked: store.get('dust', true), onchange: () => store.set('dust', dust.checked)});
    const n = scan.photos.length, busy = app.status.job.active;
    return [a.ir && h('label', {class: 'check', title: t('An extra pass with infrared light shows where the dust is. It does not work with Kodachrome and black-and-white film.')}, dust, t('Remove dust')), pick,
      h('button', {class: 'primary', disabled: !n || busy, onclick: guard(async () => {
        const id = scan.id, [d, k] = pick.value.split('/').map(Number);
        await flush();
        await api('POST', `/scans/${id}/frames`, {dpi: d, keep: k, dust: !!a.ir && dust.checked});
        history.delete(id); await app.poll(); drawTools();
      })}, busy ? t('Scanning …') : n === 1 ? t('Scan the frame →') : t('Scan {n} frames →', {n}))];
  }
  function drawTools() {
    if (scan.ready) return tools.replaceChildren(h('span', {class: 'dim'}, t('✓ Sent to review. Crop and colours are locked.')), h('span', {style: 'flex:1'}), delScan(), h('button', {onclick: () => setReady(false)}, t('Back to preparation')));
    const one = sel.length === 1, id = sel[0];
    const hist = history.get(scan.id);
    tools.replaceChildren(...[
      h('button', {'aria-label': t('Undo'), title: t('Undo ({key})', {key: UNDO}), disabled: !hist?.undo.length, onclick: () => step(true)}, '↶'), h('button', {'aria-label': t('Redo'), title: t('Redo ({key})', {key: REDO}), disabled: !hist?.redo.length, onclick: () => step(false)}, '↷'),
      act(t('Add frame'), () => api('POST', `/scans/${scan.id}/photos`, {cx: scan.width / 2, cy: scan.height / 2, w: scan.width * .4, h: scan.height * .3, angle: 0})),
      act(t('Delete'), () => remove(sel), {disabled: !sel.length}),
      act(t('Split vertically'), () => api('POST', `/photos/${id}/split`, {axis: 'x'}), {disabled: !one}), act(t('Split horizontally'), () => api('POST', `/photos/${id}/split`, {axis: 'y'}), {disabled: !one}),
      act(t('Merge'), () => api('POST', '/photos/merge', {ids: sel}), {disabled: sel.length < 2, title: t('Select several frames with Ctrl or Shift')}),
      act(t('Find photos again'), async () => { if (await ask(t('Find photos again?'), t('All frames on the scan are replaced, and the new ones do not include what you have written. This can be undone.'), t('Find again'))) { sel = []; await api('POST', `/scans/${scan.id}/redetect`); } }),
      delScan(),
      h('span', {style: 'flex:1'}), ...(scan.area ? frameTools() : [h('button', {class: 'primary', disabled: !scan.photos.length, onclick: () => setReady(true)}, t('Send to review →'))])].filter(Boolean));
  }
  const refit = guard(async (p, what, done) => {
    await api('POST', `/photos/${p.id}/${what}`);
    await load(scan.id);
    toast(done);
  });
  function drawPanel() {
    if (!scan) return panel.replaceChildren();
    const p = scan.photos.find(x => x.id === sel[0]);
    const thumbs = h('div', {class: 'pthumbs'}, scan.photos.map((x, i) => h('button', {'aria-label': t('Photo {n}', {n: i + 1}), 'aria-pressed': String(sel.includes(x.id)), onclick: () => select([x.id])}, h('img', {src: img(x), alt: ''}))));
    big.set(p || null, p ? {...p.adj} : null);
    if (!p) return panel.replaceChildren(scan.error ? h('p', {class: 'note warn'}, scan.error) : '', h('h2', {}, scan.photos.length === 1 ? t('1 photo found') : t('{n} photos found', {n: scan.photos.length})), thumbs, h('p', {class: 'dim small'}, scan.ready ? t('Details of the photos are edited under Review.') : t('Select a photo to edit crop, rotation and colours.')));
    if (scan.ready) return panel.replaceChildren(h('div', {class: 'pimg'}, h('img', {src: img(p), alt: t('Finished photo')})), bigBtn, thumbs);
    const adj = {...p.adj}, view = h('img', {src: img(p), alt: t('Finished photo')});
    const send = guard(async () => { const id = p.id, r = await api('PATCH', '/photos/' + id, {adj}); const x = scan?.photos.find(y => y.id === id); if (x) { Object.assign(x, r); view.src = img(r); } });
    const slide = ([k, name, min]) => {
      const e = slider(name, adj[k], min, 100, v => { adj[k] = v; big.colors(adj); clearTimeout(timer); unsent = send; timer = setTimeout(flush, 200); }, k);
      e.addEventListener('change', async () => { await flush(); record(); }); // released: one step in the history
      return e;
    };
    const turn = n => patch(p.id, {quarter: (p.quarter + n + 4) % 4});
    const st = app.lists.stacks.find(x => x.id === scan.stack_id);
    const dust = p.dust && h('label', {class: 'check'}, h('input', {type: 'checkbox', checked: !!p.adj.dust, onchange: e => patch(p.id, {adj: {...adj, dust: +e.target.checked}})}), t('Remove dust'));
    panel.replaceChildren(h('div', {class: 'pimg'}, view), bigBtn, dust || '', h('div', {class: 'row'}, h('button', {class: 'grow', onclick: () => turn(-1)}, t('↺ Left')), h('button', {class: 'grow', onclick: () => turn(1)}, t('Right ↻')), h('button', {class: 'grow', onclick: () => turn(2)}, '180°')),
      scan.area?.film || isFilm(scan.source) ? '' : h('div', {class: 'row'}, h('button', {class: 'grow', title: t('Turn the frame so it follows the edges of the photo'), onclick: () => refit(p, 'straighten', t('Straightened. {key} undoes it.', {key: UNDO}))}, t('Straighten')),
        h('button', {class: 'grow', title: t('Remove lid and pale paper border all the way round'), onclick: () => refit(p, 'trim', t('Border trimmed. {key} undoes it.', {key: UNDO}))}, t('Trim border'))),
      p.empty ? h('button', {title: t('Make the frame just small enough to contain only scanned image'), onclick: () => refit(p, 'cut-empty', t('Empty corners trimmed. {key} undoes it.', {key: UNDO}))}, t('Trim empty corners')) : '',
      h('div', {class: 'stack tight'}, h('div', {class: 'row'}, h('h2', {class: 'grow'}, t('Colours')), h('button', {class: 'link', onclick: () => patch(p.id, {adj: {dust: p.adj.dust}})}, t('Reset'))), ADJ.map(slide)),
      h('div', {class: 'row'}, h('button', {onclick: guard(async () => { await api('POST', `/scans/${scan.id}/adjust`, adj); await load(scan.id); toast(t('The colours have been applied to the whole scan.')); })}, t('Apply to whole scan')),
        h('button', {onclick: guard(async () => { await api('PUT', '/settings', {adj}); toast(t('New scans get these colours.')); })}, t('Save as default')),
        st && h('button', {onclick: guard(async () => { await api('PUT', '/stacks/' + st.id, {name: st.name, ...st.defaults, adj}); await app.reload(); toast(t('New scans in {name} get these colours.', {name: st.name})); })}, t('Save as the batch’s colours'))),
      thumbs);
  }
  function select(ids) { sel = ids; ed?.update(scan.photos, sel); drawTools(); drawPanel(); }
  function drawStage(rebuild) {
    if (scan?.status !== 'done') big.set(null, null);
    if (!scan) { tools.hidden = panel.hidden = true; ed = null; return stage.replaceChildren(h('div', {class: 'empty'}, h('h2', {}, t('Ready for the first scan')), h('p', {}, t('You can put several photos on the glass, about 1 cm apart, and press Scan.')))); }
    const ready = scan.status === 'done'; tools.hidden = panel.hidden = !ready;
    if (!ready) { ed = null; return stage.replaceChildren(h('div', {class: 'empty'}, h('h2', {}, {failed: t('The scan failed'), cancelled: t('The scan was stopped'), processing: t('Finding photos …'), scanning: t('Scanning …')}[scan.status]), h('p', {}, scan.error || ''),
      scan.status === 'failed' && h('button', {style: 'margin-top:14px', onclick: guard(async () => { await api('DELETE', '/scans/' + scan.id); scan = null; await loadScans(true); })}, t('Remove')))); }
    if (rebuild || !ed) { ed = editor(scan, {locked: !!scan.ready, selected: sel, onselect: ids => { sel = ids; drawTools(); drawPanel(); }, onchange: p => patch(p.id, {box: p.box})}); stage.replaceChildren(ed); }
    else ed.update(scan.photos, sel);
    drawTools(); drawPanel();
  }
  async function load(id) {
    const old = scan, s = await api('GET', '/scans/' + id);
    if (!alive || ed?.busy() || panel.querySelector('input:active')) return;
    if (unsent && s.id === old?.id) return; // our own colours are on their way
    scan = s; sel = sel.filter(i => s.photos.some(p => p.id === i));
    if (!s.ready) record();
    if (!(old && same(old, s) && ed)) drawStage(old?.id !== id || old?.status !== s.status || old?.ready !== s.ready);
    drawScans();
  }
  const item = s => h('button', {'aria-current': s.id === scan?.id ? 'true' : null, onclick: guard(() => { sel = []; return load(s.id); })},
    new Date(s.created).toLocaleString(LANG === 'en' ? 'en-GB' : LANG, {day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit'}), h('span', {class: 'dim'}, {done: s.photos === 1 ? t('1 photo') : t('{n} photos', {n: s.photos}), failed: t('Error'), scanning: t('Scanning'), processing: t('Processing')}[s.status]));
  const drawScans = () => { const open = scans.filter(s => !s.ready), d = scans.filter(s => s.ready); todo.replaceChildren(...open.map(item)); todoBox.hidden = !open.length; list.replaceChildren(...(d.length ? d.map(item) : [h('p', {class: 'dim small'}, t('None yet'))])); };
  async function loadScans(first) {
    scans = await api('GET', '/scans');
    if (!alive) return;
    if (first) { const want = store.get('open', null); store.set('open', null); const s = scans.find(x => x.id === want) || scans.find(x => !x.ready && x.status === 'done') || scans[0]; if (s) await load(s.id); else drawStage(); }
    drawScans();
  }
  drawStacks(); drawStage(); drawJob();
  await loadScans(true); loadDevices(false);
  return {
    async refresh(changed) {
      drawJob();
      const j = app.status.job, was = framing;
      framing = j.active && j.parent ? j.steps : 0;
      if (was !== framing && scan?.area) drawTools();
      if (!changed || loading) return;
      loading = true;
      try {
        await loadScans();
        const f = follow && scans.find(x => x.id === follow);
        if (follow && !f) follow = null; // stopped
        if (f && f.status !== 'scanning') { if (f.status !== 'processing') follow = null; 
          // Stay on the scan being prepared; the new one waits in the list
          const working = scan && scan.id !== f.id && !scan.ready && scan.status === 'done';
          if (working) { if (f.status === 'failed') toast(t('The scan failed: {error}', {error: f.error})); await load(scan.id); }
          else { sel = scan?.id === f.id ? sel : []; await load(f.id); }
        }
        else if (was && !framing) {
          const left = scans.find(x => x.id === j.parent);
          if (left?.error) toast(left.error); else if (!left) toast(was === 1 ? t('The photo has been scanned and sent to review.') : t('{n} photos have been scanned and sent to review.', {n: was}));
          await load(left ? left.id : scans[0].id);
        }
        else if (scan && !document.querySelector('dialog')) await load(scan.id).catch(async () => { scan = null; await loadScans(true); });
      } finally { loading = false; }
    },
    leave() { flush(); alive = false; big.destroy(); document.removeEventListener('keydown', keys); },
  };
}
