// Shared form for date, place, people, tags and album. Used by both photos and batches.
import {h, api, modal, guard, toast, same, t, LANG} from './lib.js';
import {peopleField} from './faces.js';

const monthNames = month => Array.from({length: 12}, (_, i) => new Intl.DateTimeFormat(LANG, {month}).format(new Date(2000, i, 15)));
const MON = monthNames('short').map(x => x.replace('.', '')), MONTHS = monthNames('long');
const longDate = (y, m, d) => new Intl.DateTimeFormat(LANG === 'en' ? 'en-GB' : LANG, {dateStyle: 'long'}).format(new Date(y, m - 1, d));

/** The heading of a field, marked when it has to be filled in */
const legend = (text, rule) => h('legend', {}, text, rule && h('span', {class: 'req'}, t('Required')));

function dateField(v, L, save, rule) {
  const d = {prec: null, y: null, m: null, d: null, circa: false, ...v.date};
  const box = h('fieldset', {'data-field': 'date'}, legend(t('Date'), rule)), body = h('div', {class: 'stack tight'});
  box.append(body);
  const set = x => { Object.assign(d, x); draw(); save({date: {prec: d.prec, y: d.y, m: d.m, d: d.d, circa: d.circa}}); };
  const prec = x => x.d && x.m ? 'day' : x.m ? 'month' : 'year';
  function draw() {
    const focus = document.activeElement?.dataset?.f;
    const known = d.prec && d.prec !== 'unknown';
    const year = h('input', {type: 'text', inputMode: 'numeric', maxLength: 4, placeholder: t('Year'), 'data-f': 'y', 'aria-label': t('Year'), value: d.y ?? '',
      oninput: e => { const v = e.target.value; if (/^\d{4}$/.test(v) && +v !== d.y) set({y: +v, prec: prec({...d, y: +v})}); },
      onchange: e => { const v = e.target.value; if (v === '') { if (d.y) set({prec: null, y: null, m: null, d: null, circa: false}); } else if (!/^\d{4}$/.test(v)) toast(t('Write the year with four digits.')); }});
    const days = known && d.m ? new Date(d.y, d.m, 0).getDate() : 0;
    body.replaceChildren(...[
      L.recent_dates.length && h('div', {class: 'chips', role: 'group', 'aria-label': t('Recent dates')}, L.recent_dates.map(r => {
        const {text, ...x} = r;
        return h('button', {type: 'button', class: known && ['prec', 'y', 'm', 'd', 'circa'].every(k => (d[k] ?? null) === (x[k] ?? null)) ? 'on' : '', onclick: () => set(x)}, text);
      })),
      h('div', {class: 'row'}, h('div', {style: 'width:92px'}, year),
        h('label', {class: 'check'}, h('input', {type: 'checkbox', checked: d.circa, disabled: !known, 'data-f': 'c', onchange: e => set({circa: e.target.checked})}), t('Approx.')),
        (rule !== 'yes' || d.prec === 'unknown') && h('button', {type: 'button', class: d.prec === 'unknown' ? 'on' : '', onclick: () => set(d.prec === 'unknown' ? {prec: null} : {prec: 'unknown', y: null, m: null, d: null, circa: false})}, t('Unknown'))),
      h('div', {class: 'months', role: 'group', 'aria-label': t('Month')}, MON.map((n, i) => h('button', {type: 'button', disabled: !known, 'data-f': 'm' + i, 'aria-label': MONTHS[i],
        'aria-pressed': String(d.m === i + 1), class: d.m === i + 1 ? 'on' : '', onclick: () => { const x = {...d, m: d.m === i + 1 ? null : i + 1, d: null}; set({m: x.m, d: null, prec: prec(x)}); }}, n))),
      days > 0 && h('label', {class: 'row small'}, t('Day'), h('select', {style: 'width:110px', 'data-f': 'd', onchange: e => { const x = +e.target.value || null; set({d: x, prec: prec({...d, d: x})}); }},
        h('option', {value: ''}, t('Unknown')), Array.from({length: days}, (_, i) => h('option', {value: i + 1, selected: d.d === i + 1}, i + 1)))),
      known && h('p', {class: 'dim small'}, t('Saved as {date}, 12 noon', {date: longDate(d.y, d.m || 1, d.d || 1)})),
    ].filter(Boolean));
    if (focus) { const e = body.querySelector(`[data-f="${focus}"]`); e?.focus(); if (focus === 'y') e.setSelectionRange(9, 9); }
  }
  draw();
  return box;
}

export function placeDialog(L, place, done) {
  const last = L.places.find(p => p.id === L.recent_places[0]);
  const start = place || last;
  const label = h('input', {value: place?.label || '', maxLength: 100, placeholder: t('E.g. Grandma’s house')});
  const q = h('input', {type: 'search', placeholder: t('Search for an address, town or place')});
  const results = h('div', {class: 'results stack tight'}), err = h('p', {class: 'err', role: 'alert'}), mapEl = h('div', {id: 'map'});
  let pos = place ? [place.lat, place.lon] : null, marker;
  const search = async e => {
    e.preventDefault(); err.textContent = '';
    try {
      const r = await api('GET', '/geocode?q=' + encodeURIComponent(q.value));
      results.replaceChildren(...(r.length ? r.map(x => h('button', {type: 'button', onclick: () => { put([x.lat, x.lon]); map.setView(pos, 16); if (!label.value) label.value = x.name.split(',')[0]; results.replaceChildren(); }}, x.name)) : [h('p', {class: 'dim'}, t('No places found. Try another spelling, or click on the map.'))]));
    } catch (x) { err.textContent = x.message; }
  };
  const save = async () => {
    if (!pos) return err.textContent = t('Click on the map, or search for the place.');
    if (!label.value.trim()) { label.focus(); return err.textContent = t('Give the place a name so you can choose it again.'); }
    const b = {label: label.value, lat: pos[0], lon: pos[1]};
    try { const r = await api(place ? 'PUT' : 'POST', '/places' + (place ? '/' + place.id : ''), b); d.close(); done({...b, label: b.label.trim(), id: place?.id ?? r.id}); }
    catch (x) { err.textContent = x.message; }
  };
  const del = async () => { try { await api('DELETE', '/places/' + place.id); d.close(); done(null); } catch (x) { err.textContent = x.message; } };
  const d = modal(place ? t('Edit place') : t('New place'), [
    h('form', {class: 'row', onsubmit: search}, h('div', {class: 'grow'}, q), h('button', {}, t('Search'))), results, mapEl,
    h('label', {class: 'fld'}, h('span', {}, t('Name of the place')), label), err,
    h('div', {class: 'row'}, h('button', {class: 'primary', onclick: save}, t('Save place')), h('button', {onclick: () => d.close()}, t('Cancel')), place && h('button', {onclick: del}, t('Delete place')))]);
  const map = L_map(mapEl).setView(start ? [start.lat, start.lon] : [48, 10], start ? 13 : 4);
  function put(p) {
    pos = p;
    if (marker) marker.setLatLng(p);
    else marker = window.L.marker(p, {draggable: true}).addTo(map).on('dragend', () => { const m = marker.getLatLng().wrap(); pos = [m.lat, m.lng]; });
  }
  map.on('click', e => { const m = e.latlng.wrap(); put([m.lat, m.lng]); });
  if (pos) put(pos);
  q.focus();
}
function L_map(el) {
  const m = window.L.map(el, {zoomControl: false});
  window.L.control.zoom({zoomInTitle: t('Zoom in'), zoomOutTitle: t('Zoom out')}).addTo(m);
  window.L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {maxZoom: 19, attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'}).addTo(m);
  return m;
}

function placeField(v, L, save, reload, rule, skip) {
  let id = v.place_id ?? null;
  const body = h('div', {class: 'stack tight'}), set = x => { id = x; if (x) skip.off('place'); draw(); save({place_id: x}); };
  const dialog = place => placeDialog(L, place, async p => { await reload(); if (p) { const i = L.places.findIndex(x => x.id === p.id); if (i < 0) L.places.push(p); else L.places[i] = p; set(p.id); } else set(null); });
  function draw() {
    const rec = L.recent_places.map(i => L.places.find(p => p.id === i)).filter(Boolean);
    body.replaceChildren(...[
      rec.length && h('div', {class: 'chips', role: 'group', 'aria-label': t('Recent places')}, rec.map(p => h('button', {type: 'button', class: p.id === id ? 'on' : '', onclick: () => set(p.id)}, p.label))),
      h('div', {class: 'row'}, h('select', {class: 'grow', style: 'width:auto', 'aria-label': t('Choose place'), onchange: e => set(+e.target.value || null)}, h('option', {value: ''}, t('No place')), L.places.map(p => h('option', {value: p.id, selected: p.id === id}, p.label))),
        id && h('button', {type: 'button', onclick: () => dialog(L.places.find(p => p.id === id))}, t('Edit')), h('button', {type: 'button', onclick: () => dialog()}, t('New place'))),
      skip.button('place', t('Unknown place'), rule, !id, draw),
    ].filter(Boolean));
  }
  draw();
  return h('fieldset', {'data-field': 'place'}, legend(t('Place'), rule), body);
}

let uid = 0;
export function tokens(title, key, v, options, save) {
  let list = [...(v[key] || [])];
  const id = 'dl' + ++uid, body = h('div', {class: 'stack tight'});
  const set = x => { list = x; draw(); save({[key]: x}); };
  const inp = h('input', {list: id, placeholder: t('Type, and press Enter'), 'aria-label': t('Add: {what}', {what: title})});
  const add = () => { const x = inp.value.split(',').map(s => s.trim()).filter(s => s && !list.includes(s)); inp.value = ''; if (x.length) set([...list, ...x]); };
  inp.addEventListener('keydown', e => { if ((e.key === 'Enter' && !e.ctrlKey && !e.metaKey) || e.key === ',') { e.preventDefault(); add(); } });
  inp.addEventListener('change', add);
  const chosen = h('div', {class: 'chips'}), recent = h('div', {class: 'chips'});
  function draw() {
    chosen.replaceChildren(...list.map(x => h('span', {class: 'token'}, x, h('button', {type: 'button', 'aria-label': t('Remove {name}', {name: x}), onclick: () => set(list.filter(y => y !== x))}, '×'))));
    recent.replaceChildren(...options.filter(x => !list.includes(x)).slice(0, 5).map(x => h('button', {type: 'button', onclick: () => set([...list, x])}, x)));
    chosen.hidden = !list.length; recent.hidden = !recent.children.length;
  }
  draw();
  body.append(chosen, recent, inp, h('datalist', {id}, options.map(x => h('option', {value: x}))));
  return h('fieldset', {}, h('legend', {}, title), body);
}

/** v: values, L: lists, save(change), reload(): fetch the lists again */
export function metaForm(v, L, save, reload, {description = true, people, rules = {}} = {}) {
  // Fields deliberately marked as unknown. Only offered where the settings allow it.
  const marked = new Set(v.skipped || []);
  const skip = {off: k => marked.delete(k), button: (k, text, rule, empty, redraw) => rule === 'unknown' && h('button', {type: 'button', class: 'skip' + (marked.has(k) && empty ? ' on' : ''), disabled: !empty, 'aria-pressed': String(marked.has(k) && empty), onclick: () => { marked.has(k) ? marked.delete(k) : marked.add(k); redraw(); save({skipped: [...marked]}); }}, text)};
  let timer, pending = null;
  // Batches have people without boxes; photos pass in their own controller
  let ids = [...(v.people || [])];
  const ctl = people || {people: () => ids.map(id => ({id})), add(id) { ids = [...ids, id]; save({people: ids}); }, remove(id) { ids = ids.filter(x => x !== id); save({people: ids}); }};
  const persons = peopleField(L, ctl), noPeople = h('div', {hidden: rules.people !== 'unknown'});
  const drawNoPeople = () => { const n = ctl.people().length; if (n) skip.off('people'); noPeople.replaceChildren(skip.button('people', t('No one, or unknown'), rules.people, !n, drawNoPeople) || ''); };
  persons.dataset.field = 'people'; persons.querySelector('legend').replaceWith(legend(t('People'), rules.people)); persons.append(noPeople); drawNoPeople();
  const text = h('textarea', {value: v.description || '', 'aria-label': t('Description'), placeholder: t('Optional. The date is put in front automatically.'), oninput: e => { pending = e.target.value; if (pending.trim()) skip.off('description'); drawNoText(); clearTimeout(timer); timer = setTimeout(flush, 600); }, onblur: () => flush()});
  if (rules.description) text.placeholder = t('The date is put in front automatically.');
  const noText = h('div', {hidden: rules.description !== 'unknown', style: 'margin-top:6px'});
  const drawNoText = () => noText.replaceChildren(skip.button('description', t('Nothing to tell'), rules.description, !text.value.trim(), drawNoText) || '');
  drawNoText();
  const al = 'dl' + ++uid;
  const flush = () => { clearTimeout(timer); if (pending != null) { const x = pending; pending = null; return save({description: x}); } };
  const el = h('div', {class: 'stack'}, dateField(v, L, save, rules.date),
    description && h('fieldset', {'data-field': 'description'}, legend(t('Description'), rules.description), text, noText),
    placeField(v, L, save, reload, rules.place, skip), persons, tokens(t('Tags'), 'tags', v, L.tags, save),
    h('label', {class: 'fld'}, h('span', {class: 'leg'}, t('Album in Immich')), h('input', {value: v.album || '', list: al, placeholder: t('Optional'), onchange: e => save({album: e.target.value})}), h('datalist', {id: al}, L.albums.map(x => h('option', {value: x})))));
  el.flush = flush;
  el.redrawPeople = () => { persons.redraw(); drawNoPeople(); };
  /** Point out the fields that still have to be filled in */
  el.point = missing => {
    for (const f of el.querySelectorAll('[data-field]')) f.classList.toggle('lacks', missing.includes(f.dataset.field));
    el.querySelector('.lacks')?.scrollIntoView({block: 'center', behavior: 'smooth'});
  };
  return el;
}

export function stackDialog(L, stack, reload, done) {
  const v = {name: '', date: null, place_id: null, people: [], tags: [], album: '', ...(stack?.defaults || {}), ...(stack ? {name: stack.name} : {})};
  const name = h('input', {value: v.name, maxLength: 100, placeholder: t('E.g. Mum’s album 3')}), err = h('p', {class: 'err', role: 'alert'});
  const save = async () => {
    try { const r = await api(stack ? 'PUT' : 'POST', '/stacks' + (stack ? '/' + stack.id : ''), {...v, name: name.value}); d.close(); await done(stack?.id ?? r.id); }
    catch (e) { err.textContent = name.value.trim() ? e.message : t('Give the batch a name.'); }
  };
  const d = modal(stack ? t('Edit batch') : t('New batch'), [h('label', {class: 'fld'}, h('span', {}, t('Name')), name),
    h('p', {class: 'dim small'}, t('New scans in the batch get these values. They can be edited on each photo, and photos already scanned are not changed.')),
    metaForm(v, L, x => Object.assign(v, x), reload, {description: false}), err,
    h('div', {class: 'row'}, h('button', {class: 'primary', onclick: save}, t('Save batch')), h('button', {onclick: () => d.close()}, t('Cancel')))], 'slim');
}
