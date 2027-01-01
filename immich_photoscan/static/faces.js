// People: the picker, the field in the form and the boxes on top of the photo.
import {h, api, guard, toast, modal, ask, t, LANG} from './lib.js';

const newId = () => 'c' + Math.random().toString(36).slice(2, 10);
const fold = s => s.toLocaleLowerCase(LANG).normalize('NFD').replace(/[\u0300-\u036f]/g, '');

export function avatar(p) {
  const initials = () => h('span', {class: 'av'}, p.name.split(' ').map(x => x[0]).slice(0, 2).join('').toUpperCase());
  if (!p.linked) return initials();
  const i = h('img', {class: 'av', alt: '', loading: 'lazy', src: `/api/people/${p.id}/thumb.jpg?v=${p.thumb || 0}`});
  i.addEventListener('error', () => i.replaceWith(initials()), {once: true});
  return i;
}

/** Was the person born when the photo was taken? date is the photo's {y, m, d} */
export function born(p, date) {
  if (!p.birth || !date?.y) return true;
  const two = n => String(n).padStart(2, '0');
  return p.birth <= `${date.y}-${two(date.m || 12)}-${two(date.d || 31)}`;
}

/** Search field with the most recently used as buttons. onpick(id) */
export function picker(L, {date, exclude = () => [], onpick, placeholder = t('Name')}) {
  const q = h('input', {type: 'text', placeholder, 'aria-label': t('Search for a person'), autocomplete: 'off', maxLength: 100}), out = h('div', {class: 'plist'});
  let first = null;
  const pick = id => { q.value = ''; draw(); onpick(id); };
  const create = guard(async name => {
    const {id} = await api('POST', '/people', {name});
    if (!L.people.some(p => p.id === id)) L.people.push({id, name, linked: 0});
    pick(id);
  });
  function draw() {
    const typed = fold(q.value.trim()), ex = exclude(), all = L.people.filter(p => !p.hidden && !ex.includes(p.id));
    const row = p => h('button', {type: 'button', class: born(p, date?.()) ? '' : 'unborn', onclick: () => pick(p.id)}, avatar(p), h('span', {}, p.name), !born(p, date?.()) && h('small', {}, t('not born yet')));
    if (!typed) {
      const live = all.filter(p => born(p, date?.()));
      const rec = live.filter(p => p.used_at).sort((a, b) => a.used_at < b.used_at ? 1 : -1).slice(0, 8);
      const show = [...rec, ...live.filter(p => p.linked && !rec.includes(p))].slice(0, 8);
      first = null;
      return out.replaceChildren(...show.map(row));
    }
    const hits = all.filter(p => fold(p.name).split(' ').some(w => w.startsWith(typed)) || fold(p.name).includes(typed))
      .sort((a, b) => born(b, date?.()) - born(a, date?.()) || fold(b.name).startsWith(typed) - fold(a.name).startsWith(typed) || a.name.localeCompare(b.name, LANG)).slice(0, 8);
    const name = q.value.trim().replace(/\s+/g, ' '), exact = L.people.some(p => fold(p.name) === fold(name));
    first = hits.length ? () => pick(hits[0].id) : () => create(name);
    out.replaceChildren(...hits.map(row), h('button', {type: 'button', class: 'new', onclick: () => create(name)}, exact ? t('Create another person called {name}', {name}) : t('Create {name}', {name})));
  }
  q.addEventListener('input', draw);
  q.addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.ctrlKey && !e.metaKey) { e.preventDefault(); first?.(); }
    if (e.key === 'ArrowDown') { e.preventDefault(); out.querySelector('button')?.focus(); }
  });
  out.addEventListener('keydown', e => {
    const s = {ArrowDown: 'nextElementSibling', ArrowUp: 'previousElementSibling'}[e.key];
    if (s) { e.preventDefault(); e.stopPropagation(); (document.activeElement[s] || q).focus(); }
  });
  draw();
  const el = h('div', {class: 'picker'}, q, out);
  el.focusInput = () => q.focus({preventScroll: true});
  el.redraw = draw;
  return el;
}

/** The People field. ctl: {people(): [{id, boxed}], add(id), remove(id), date?()} */
export function peopleField(L, ctl) {
  const chosen = h('div', {class: 'chips'});
  const pick = picker(L, {date: ctl.date, exclude: () => ctl.people().map(p => p.id), placeholder: ctl.boxes ? t('Add without a box') : t('Add person'), onpick: id => { ctl.add(id); draw(); }});
  function draw() {
    chosen.replaceChildren(...ctl.people().map(({id, boxed}) => {
      const p = L.people.find(x => x.id === id);
      return p && h('span', {class: 'token person'}, avatar(p), p.name, ctl.boxes && !boxed && h('small', {class: 'dim', title: t('Becomes a tag in Immich, not a face')}, t('without a box')), h('button', {type: 'button', 'aria-label': t('Remove {name}', {name: p.name}), onclick: () => { ctl.remove(id); draw(); }}, '×'));
    }).filter(Boolean));
    chosen.hidden = !chosen.children.length;
    pick.redraw();
  }
  draw();
  const el = h('fieldset', {}, h('legend', {}, t('People')), h('div', {class: 'stack tight'}, ctl.boxes && h('p', {class: 'dim small'}, t('Click a face on the photo, or drag a new box.')), chosen, pick));
  el.redraw = draw;
  return el;
}

/** Photo with boxes, which can be zoomed. get(): faces, set(list): save, date(): the photo's date, size: the finished photo's pixels, full: its address in full resolution */
export function faceStage(src, alt, L, {get, set, date, size, full}) {
  const im = h('img', {src, alt, draggable: false}), layer = h('div', {class: 'faces'}), wrap = h('div', {class: 'facewrap'}, im, layer);
  const pct = h('span', {class: 'bigpct'}), note = h('span', {class: 'bignote', role: 'status'});
  const btn = (text, title, onclick) => h('button', {type: 'button', title, 'aria-label': title, onclick}, text);
  const bOut = btn('−', t('Zoom out'), () => zoomTo(zoom() / 1.5)), bIn = btn('+', t('Zoom in'), () => zoomTo(zoom() * 1.5)), bFit = btn(t('Fit'), t('Show the whole image'), () => { z = 0; layout(); }), bOne = btn('1:1', t('One image pixel per screen pixel'), () => zoomTo(one()));
  const bNew = btn(t('Mark a face'), t('Drag a box around a face. Without this, dragging moves the image while it is zoomed in.'), () => { drawing = !drawing; layout(); });
  const bar = h('div', {class: 'bigbar'}, bOut, pct, bIn, bFit, bOne, bNew), mapBox = h('i'), map = h('div', {class: 'bigmap facemap', hidden: true, 'aria-label': t('Thumbnail: drag to move the view')}, h('img', {src, alt: '', draggable: false}), mapBox);
  const el = h('div', {class: 'facestage'}, wrap, note, bar, map);
  let sel = null, pop = null, drag = null, z = 0, cx = 0.5, cy = 0.5, natural = 0, drawing = false, loading = null; // z = CSS pixels per image pixel, 0 = fit
  const fingers = new Map();
  const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
  const one = () => 1 / (devicePixelRatio || 1);
  const fit = () => Math.min(el.clientWidth / size[0], el.clientHeight / size[1], 1.6 * natural / size[0]);
  const zoom = () => z || fit(), max = () => Math.max(fit(), 2 * one()), zoomed = () => zoom() > fit() * 1.02;
  function layout() { // the layer with the boxes follows the photo exactly
    if (!natural || !el.clientWidth) return;
    const k = zoom(), W = el.clientWidth, H = el.clientHeight, w = size[0] * k, ht = size[1] * k, u = W / w / 2, v = H / ht / 2, on = zoomed();
    cx = u >= 0.5 ? 0.5 : clamp(cx, u, 1 - u); cy = v >= 0.5 ? 0.5 : clamp(cy, v, 1 - v);
    if (!on) drawing = false;
    Object.assign(wrap.style, {width: w + 'px', height: ht + 'px', left: W / 2 - cx * w + 'px', top: H / 2 - cy * ht + 'px'});
    el.classList.toggle('pan', on && !drawing);
    pct.textContent = Math.round(k / one() * 100) + ' %';
    bOut.disabled = k <= fit() * 1.001; bIn.disabled = k >= max() * 0.999; bFit.className = on ? '' : 'on'; bOne.className = Math.abs(k / one() - 1) < 1e-3 ? 'on' : '';
    bNew.hidden = !on; bNew.className = drawing ? 'on' : ''; bNew.setAttribute('aria-pressed', String(drawing));
    map.hidden = !on;
    if (on) {
      const m = Math.min(170, W * 0.3) / Math.max(...size);
      Object.assign(map.style, {width: size[0] * m + 'px', height: size[1] * m + 'px'});
      pos(mapBox, [Math.max(0, cx - u), Math.max(0, cy - v), Math.min(1, 2 * u), Math.min(1, 2 * v)]);
    }
    if (on && !loading && k / one() * size[0] > natural * 1.05) sharpen();
    place();
  }
  function sharpen() { // full resolution is only fetched when it can be seen
    const big = loading = new Image();
    note.textContent = t('Loading full resolution …');
    big.onload = () => { im.src = full; note.textContent = ''; };
    big.onerror = () => { note.textContent = t('Full resolution could not be loaded.'); };
    big.src = full;
  }
  /** Zoom so that the point (x, y) in the stage stays put. Without a point: the centre. */
  function zoomTo(v, x = el.clientWidth / 2, y = el.clientHeight / 2) {
    if (!natural) return;
    const old = zoom(), n = clamp(v, fit(), max()), dx = x - el.clientWidth / 2, dy = y - el.clientHeight / 2;
    cx += dx / size[0] * (1 / old - 1 / n); cy += dy / size[1] * (1 / old - 1 / n);
    z = n / fit() < 1.01 ? 0 : n;
    layout();
  }
  const spot = e => { const r = el.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
  im.addEventListener('load', () => { natural ||= im.naturalWidth; layout(); });
  const ro = new ResizeObserver(layout); ro.observe(el);
  el.addEventListener('wheel', e => { e.preventDefault(); if (!map.contains(e.target)) zoomTo(zoom() * Math.exp(-clamp(e.deltaY * (e.deltaMode ? 30 : 1), -120, 120) / 300), ...spot(e)); }, {passive: false});
  layer.addEventListener('dblclick', e => { if (e.target.closest('.face')) return; if (z) { z = 0; layout(); } else zoomTo(one(), ...spot(e)); });
  const jump = e => { const r = map.getBoundingClientRect(); cx = (e.clientX - r.left) / r.width; cy = (e.clientY - r.top) / r.height; layout(); };
  map.addEventListener('pointerdown', e => { e.preventDefault(); map.setPointerCapture(e.pointerId); jump(e); });
  map.addEventListener('pointermove', e => { if (map.hasPointerCapture(e.pointerId)) jump(e); });
  const boxes = () => get().filter(f => f.rect);
  const close = () => { pop?.remove(); pop = null; };
  const pos = (e, r) => Object.assign(e.style, {left: r[0] * 100 + '%', top: r[1] * 100 + '%', width: r[2] * 100 + '%', height: r[3] * 100 + '%'});
  function draw() {
    layer.replaceChildren(...boxes().map(f => {
      const p = L.people.find(x => x.id === f.person), on = f.id === sel;
      const b = h('div', {class: 'face' + (p ? ' named' : '') + (on ? ' on' : ''), 'data-id': f.id, role: 'button', tabIndex: 0, 'aria-label': p ? p.name : t('Face without a name'), onkeydown: e => { if (e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); open(f.id); } }},
        h('span', {class: 'fname'}, p ? p.name : '?'), on && ['nw', 'ne', 'sw', 'se'].map(c => h('i', {class: 'grip ' + c, 'data-grip': c})));
      pos(b, f.rect);
      return b;
    }));
  }
  function place() {
    const b = pop && layer.querySelector(`[data-id="${sel}"]`);
    if (!b) return;
    const r = b.getBoundingClientRect(), w = pop.offsetWidth, ht = pop.offsetHeight;
    if (innerWidth <= 820) { // phone: below the face, so it can still be seen
      pop.style.left = clamp(r.left, 8, innerWidth - w - 8) + 'px'; pop.style.top = r.bottom + 30 + 'px'; return;
    }
    const x = r.right + 10 + w < innerWidth ? r.right + 10 : r.left - 10 - w > 0 ? r.left - 10 - w : clamp(r.left, 8, innerWidth - w - 8);
    pop.style.left = x + 'px'; pop.style.top = clamp(r.top, 8, Math.max(8, innerHeight - ht - 8)) + 'px';
  }
  const change = (id, v) => set(get().map(f => f.id === id ? {...f, ...v} : f));
  function assign(id, person) {
    // If the person was listed without a box, they move here. The same person can only have one face on a photo.
    set(get().filter(f => f.id === id || f.rect || f.person !== person).map(f => f.id === id ? {...f, person} : person && f.person === person ? {...f, person: null} : f));
    const next = boxes().find(f => !f.person);
    close(); sel = null; draw();
    if (person && next) open(next.id);
  }
  const removeBox = id => { set(get().filter(f => f.id !== id)); close(); sel = null; draw(); };
  function open(id) {
    close(); sel = id; draw();
    const f = get().find(x => x.id === id);
    if (!f) return;
    const pick = picker(L, {date, onpick: p => assign(id, p), exclude: () => f.person ? [f.person] : [], placeholder: t('Who is it?')});
    pop = h('div', {class: 'facepop', role: 'dialog', 'aria-label': t('Who is it?'), onkeydown: e => { if (e.key === 'Escape') { e.stopPropagation(); close(); sel = null; draw(); } }}, pick,
      h('div', {class: 'row'}, f.person && h('button', {type: 'button', onclick: () => assign(id, null)}, t('Remove name')), h('button', {type: 'button', onclick: () => removeBox(id)}, t('Remove box'))));
    document.body.append(pop);
    if (f.rect && zoomed()) { // a face outside the view is brought into it
      const x = f.rect[0] + f.rect[2] / 2, y = f.rect[1] + f.rect[3] / 2;
      if (Math.abs(x - cx) * size[0] * zoom() > el.clientWidth * 0.45 || Math.abs(y - cy) * size[1] * zoom() > el.clientHeight * 0.45) { cx = x; cy = y; }
    }
    layout(); place(); pick.focusInput();
  }
  const at = e => { const r = layer.getBoundingClientRect(); return [clamp((e.clientX - r.left) / r.width, 0, 1), clamp((e.clientY - r.top) / r.height, 0, 1)]; };
  layer.addEventListener('pointerdown', e => {
    if (e.button) return;
    e.preventDefault();
    fingers.set(e.pointerId, spot(e));
    if (fingers.size === 2) { drag = null; close(); sel = null; draw(); layer.setPointerCapture(e.pointerId); return; } // two fingers zoom
    if (drag || fingers.size > 2) return;
    const b = e.target.closest('.face'), f = b && get().find(x => x.id === b.dataset.id);
    drag = {from: at(e), px: [e.clientX, e.clientY], f, r: f && [...f.rect], grip: e.target.dataset.grip, moved: false, el: b, pan: !f && zoomed() && !drawing && !e.shiftKey && [cx, cy]};
    layer.setPointerCapture(e.pointerId);
  });
  layer.addEventListener('pointermove', e => {
    const old = fingers.get(e.pointerId);
    if (old) fingers.set(e.pointerId, spot(e));
    if (old && fingers.size === 2) {
      const o = [...fingers].find(([i]) => i !== e.pointerId)[1], now = spot(e), d = p => Math.hypot(p[0] - o[0], p[1] - o[1]);
      return zoomTo(zoom() * d(now) / Math.max(1, d(old)), (now[0] + o[0]) / 2, (now[1] + o[1]) / 2);
    }
    if (!drag) return;
    if (!drag.moved && Math.hypot(e.clientX - drag.px[0], e.clientY - drag.px[1]) < 5) return;
    if (drag.pan) {
      drag.moved = true;
      cx = drag.pan[0] - (e.clientX - drag.px[0]) / size[0] / zoom(); cy = drag.pan[1] - (e.clientY - drag.px[1]) / size[1] / zoom();
      return layout();
    }
    if (!drag.moved) { drag.moved = true; close(); }
    const [x, y] = at(e), [a, b] = drag.from;
    if (!drag.f) {
      drag.el ??= layer.appendChild(h('div', {class: 'face on'}));
      drag.now = [Math.min(a, x), Math.min(b, y), Math.abs(x - a), Math.abs(y - b)];
    } else {
      const r = drag.r;
      if (!drag.grip) drag.now = [clamp(r[0] + x - a, 0, 1 - r[2]), clamp(r[1] + y - b, 0, 1 - r[3]), r[2], r[3]];
      else {
        const l = drag.grip.includes('w') ? x : r[0], T = drag.grip.includes('n') ? y : r[1], R = drag.grip.includes('e') ? x : r[0] + r[2], B = drag.grip.includes('s') ? y : r[1] + r[3];
        drag.now = [Math.min(l, R), Math.min(T, B), Math.abs(R - l), Math.abs(B - T)];
      }
    }
    pos(drag.el, drag.now);
  });
  const end = e => {
    fingers.delete(e.pointerId);
    const d = drag; drag = null;
    if (!d || d.pan && d.moved) return;
    if (!d.moved) { if (d.f) open(d.f.id); else { close(); sel = null; draw(); } return; }
    if (e.type === 'pointercancel' || Math.min(d.now[2] * layer.clientWidth, d.now[3] * layer.clientHeight) < 8) return draw();
    if (d.f) { change(d.f.id, {rect: d.now}); sel = d.f.id; draw(); }
    else { const id = newId(); drawing = false; set([...get(), {id, person: null, rect: d.now}]); open(id); }
  };
  layer.addEventListener('pointerup', end); layer.addEventListener('pointercancel', end);
  const outside = e => { if (pop && !pop.contains(e.target) && !layer.contains(e.target) && !bar.contains(e.target) && !map.contains(e.target)) { close(); sel = null; draw(); } };
  document.addEventListener('pointerdown', outside);
  draw();
  return Object.assign(el, {
    busy: () => !!drag || !!pop, redraw() { if (!drag) { draw(); place(); } },
    openNext() { const f = boxes().find(x => !x.person); if (f) open(f.id); },
    zoomKey(k) {
      if (k === '+') zoomTo(zoom() * 1.5); else if (k === '-') zoomTo(zoom() / 1.5); else if (k === '1') zoomTo(one()); else if (k === '0' || k === 'Escape' && z) { z = 0; layout(); } else return false;
      return true;
    },
    removeSelected() { if (sel) removeBox(sel); },
    destroy() { close(); ro.disconnect(); document.removeEventListener('pointerdown', outside); },
  });
}

/** One line about what has to be sorted out before people can be uploaded */
export async function peopleNote() {
  const s = await api('GET', '/people').catch(() => null);
  const text = s?.error ? t('People could not be fetched from Immich.') : s?.unresolved.length ? s.unresolved.length === 1 ? t('1 person needs to be linked to Immich.') : t('{n} people need to be linked to Immich.', {n: s.unresolved.length}) : '';
  return text ? h('p', {class: 'note warn small'}, text, ' ', h('a', {href: '#settings', style: 'color:var(--acc)'}, t('See Settings'))) : null;
}

/** The People section under Settings */
export function peopleSettings(app) {
  const L = app.lists, body = h('div', {class: 'stack'});
  const load = guard(async () => {
    const s = await api('GET', '/people'); await app.reload();
    const n = L.people.filter(p => p.linked).length;
    body.replaceChildren(...[
      h('p', {class: 'dim'}, n ? t('{n} named people fetched from Immich.', {n}) : t('No people have been fetched from Immich yet.')),
      s.error && h('p', {class: 'err'}, s.error, /permission|403/i.test(s.error) ? t(' The API key also needs: {list}.', {list: 'person.read, person.create, person.update, face.read, face.create, face.update, face.delete'}) : ''),
      ...s.unresolved.map(u => {
        const sel = h('select', {'aria-label': t('Who is {name}?', {name: u.name})}, h('option', {value: ''}, t('Create {name} as a new person', {name: u.name})), L.people.filter(p => p.linked).sort((a, b) => u.candidates.includes(b.id) - u.candidates.includes(a.id)).map(p => h('option', {value: p.id, selected: u.candidates.length === 1 && u.candidates[0] === p.id}, p.name + (p.birth ? ` (${t('b. {year}', {year: p.birth.slice(0, 4)})})` : ''))));
        const face = h('span', {}), show = () => { const p = L.people.find(x => x.id === +sel.value); face.replaceChildren(p ? avatar(p) : ''); };
        sel.onchange = show; show();
        return h('div', {class: 'note stack tight'}, h('strong', {}, u.name), h('p', {class: 'small dim'}, u.lost ? t('The person no longer exists in Immich. Have they been merged with someone else?') : t('Is this the same person as in Immich?')),
          h('div', {class: 'row'}, face, h('div', {class: 'grow'}, sel), h('button', {class: 'primary', onclick: guard(async () => { await api('POST', `/people/${u.id}/link`, {target: +sel.value || null}); await load(); app.poll(); })}, t('Save'))));
      }),
      s.local.length && h('div', {class: 'stack tight'}, h('h3', {}, t('Only created here')), h('p', {class: 'dim small'}, t('These people are not in Immich yet, so they can be corrected or deleted here. Afterwards, change the name in Immich and fetch people again.')),
        ...s.local.map(p => h('div', {class: 'row local'}, h('span', {class: 'grow'}, p.name, ' ', h('span', {class: 'dim small'}, p.photos === 1 ? t('on 1 photo') : t('on {n} photos', {n: p.photos}))), h('button', {onclick: () => rename(p)}, t('Edit name')), h('button', {onclick: guard(async () => {
          if (!await ask(t('Delete {name}?', p), p.photos ? t('The name is removed from the photos. Boxes around faces are kept.') : t('The person is not on any photos.'), t('Delete'))) return;
          await api('DELETE', '/people/' + p.id); toast(t('{name} has been deleted.', p)); await load(); app.poll();
        })}, t('Delete'))))),
      h('div', {class: 'row'}, h('button', {onclick: guard(async e => { const b = e.currentTarget; b.disabled = true; try { const r = await api('POST', '/people/sync'); toast(t('{n} people fetched.', {n: r.count})); } finally { b.disabled = false; await load(); } })}, t('Fetch people again'))),
    ].filter(Boolean));
  });
  function rename(p) {
    const name = h('input', {value: p.name, maxLength: 100, 'aria-label': t('Name')}), err = h('p', {class: 'err', role: 'alert'}), more = h('div', {class: 'stack tight'});
    const done = async () => { d.close(); await load(); app.poll(); };
    const save = async both => {
      err.textContent = ''; more.replaceChildren();
      try {
        const {same} = await api('PUT', '/people/' + p.id, {name: name.value, both});
        if (!same) return await done();
        more.replaceChildren(h('p', {}, t('There is already a person called {name}. Is it the same person?', {name: name.value.trim()})), h('div', {class: 'row'},
          h('button', {type: 'button', class: 'primary', onclick: async () => { try { await api('POST', `/people/${p.id}/link`, {target: same}); await done(); } catch (x) { err.textContent = x.message; } }}, t('Yes, merge them')), h('button', {type: 'button', onclick: () => save(true)}, t('No, keep both'))));
      } catch (x) { err.textContent = x.message; }
    };
    const d = modal(t('Edit name'), h('form', {class: 'stack', onsubmit: e => { e.preventDefault(); save(false); }}, name, err, more, h('div', {class: 'row'}, h('button', {class: 'primary'}, t('Save')), h('button', {type: 'button', onclick: () => d.close()}, t('Cancel')))), 'slim');
    name.focus(); name.select();
  }
  load();
  return h('section', {class: 'stack'}, h('h2', {}, t('People')), h('div', {style: 'max-width:560px'}, body));
}
