// Large image on top of the scan: follows the colour sliders, zooms to 1:1 and can be moved with a thumbnail.
import {h, api, store, t} from './lib.js';

/** Same calculation as adjust() in imaging.py. levels: [[low, high] for R, G, B] for Auto. */
export function luts(adj, levels) {
  const w = adj.warmth / 100 * 0.25, bright = 2 ** (-adj.brightness / 100), k = 1 + adj.contrast / 100 * (adj.contrast > 0 ? 0.8 : 0.6), t = adj.auto / 100;
  return [1 + w, 1, 1 - w].map((g, c) => {
    const [lo, hi] = levels?.[c] || [0, 255], out = new Uint8ClampedArray(256);
    for (let x = 0; x < 256; x++) {
      const y = t && hi - lo > 20 ? (1 - t) * x + t * (x - lo) * 255 / (hi - lo) : x;
      let v = (Math.min(255, Math.max(0, y * g)) / 255) ** bright;
      v += adj.shadows / 100 * (adj.shadows > 0 ? 3 : 0.9) * v * (1 - v) ** 3;
      out[x] = ((v - 0.5) * k + 0.5) * 255;
    }
    return out;
  });
}
export function recolor(px, adj, levels) {
  if (!Object.entries(adj).some(([k, v]) => v && k !== 'dust')) return;
  const [R, G, B] = luts(adj, levels), d = px.data, s = 1 + adj.saturation / 100;
  for (let i = 0; i < d.length; i += 4) {
    const r = R[d[i]], g = G[d[i + 1]], b = B[d[i + 2]];
    if (s === 1) { d[i] = r; d[i + 1] = g; d[i + 2] = b; continue; }
    const y = (0.299 * r + 0.587 * g + 0.114 * b) * (1 - s);
    d[i] = r * s + y; d[i + 1] = g * s + y; d[i + 2] = b * s + y;
  }
}

export function bigView() {
  const cv = h('canvas', {class: 'bigcanvas'}), g = cv.getContext('2d', {willReadFrequently: true});
  const map = h('canvas', {class: 'bigmap', 'aria-label': t('Thumbnail: drag to move the view')}), mg = map.getContext('2d', {willReadFrequently: true});
  const pct = h('span', {class: 'bigpct'}), note = h('span', {class: 'bignote', role: 'status'});
  const bOut = h('button', {'aria-label': t('Zoom out'), title: t('Zoom out'), onclick: () => zoomBy(1 / 1.5)}, '−'), bIn = h('button', {'aria-label': t('Zoom in'), title: t('Zoom in'), onclick: () => zoomBy(1.5)}, '+');
  const bFit = h('button', {title: t('Show the whole image'), onclick: () => { z = 0; draw(); }}, t('Fit')), bOne = h('button', {title: t('One image pixel per screen pixel'), onclick: () => zoomTo(1)}, '1:1');
  const bar = h('div', {class: 'bigbar'}, bOut, pct, bIn, bFit, bOne), el = h('div', {class: 'bigview', hidden: true}, cv, note, bar, map);
  let photo = null, adj = null, levels = null, base = null, full = null, outline = null, fill = 'white', key = null, size = null, ctl = null, prefetch;
  let pinned = store.get('big', false), holding = false, z = 0, cx = 0.5, cy = 0.5; // z = screen pixels per image pixel, 0 = fit
  let raf = 0, rest, W = 0, H = 0, onpin = () => {};

  const open = () => pinned || holding, src = () => full || base;
  const fit = () => size ? Math.min(W / size[0], H / size[1]) : 1;
  const zoom = () => z || fit(), min = () => Math.min(fit(), 1), max = () => Math.max(fit(), 1);
  const inside = () => { // the view must not leave the image
    const u = W / size[0] / zoom() / 2, v = H / size[1] / zoom() / 2;
    cx = u >= 0.5 ? 0.5 : Math.min(1 - u, Math.max(u, cx)); cy = v >= 0.5 ? 0.5 : Math.min(1 - v, Math.max(v, cy));
  };

  async function bitmap(url, signal) {
    const r = await fetch(url, {signal});
    if (!r.ok) throw new Error();
    return createImageBitmap(await r.blob());
  }
  async function loadFull(me) {
    try { const b = await bitmap(`/api/photos/${photo.id}/base.jpg?full=1&v=${photo.cut}`, me.signal); if (me === ctl) { full = b; note.textContent = ''; draw(); } }
    catch (e) { if (me === ctl && e.name !== 'AbortError') note.textContent = t('Full resolution could not be loaded.'); }
  }
  async function set(p, colors) {
    adj = colors;
    const k = p && p.id + p.cut;
    if (k !== key) {
      ctl?.abort(); clearTimeout(prefetch);
      const other = photo?.id !== p?.id;
      key = k; photo = p; full = null;
      if (other) { z = 0; cx = cy = 0.5; }
      if (other || !p) { base = null; size = null; }
      if (p) {
        const me = ctl = new AbortController();
        note.textContent = t('Loading …');
        try {
          const [b, info] = await Promise.all([bitmap(`/api/photos/${p.id}/base.jpg?v=${p.cut}`, me.signal), api('GET', `/photos/${p.id}/base`)]);
          if (me !== ctl) return;
          base = b; levels = info.levels; outline = info.outline; fill = info.fill; size = info.size; note.textContent = open() ? t('Loading full resolution …') : '';
          prefetch = setTimeout(() => loadFull(me), open() ? 0 : 500);
        } catch (e) { if (me === ctl && e.name !== 'AbortError') note.textContent = t('The image could not be loaded.'); }
      }
    }
    sync();
  }
  function sync() {
    el.hidden = !(open() && photo);
    el.classList.toggle('holding', holding);
    if (!el.hidden) { measure(); draw(); }
  }
  function measure(box) {
    const r = devicePixelRatio || 1;
    W = Math.max(1, box ? box.inlineSize : Math.round(el.clientWidth * r)); H = Math.max(1, box ? box.blockSize : Math.round(el.clientHeight * r));
  }
  const ro = new ResizeObserver(e => { if (el.hidden) return; measure(e[0].devicePixelContentBoxSize?.[0]); draw(); });
  try { ro.observe(el, {box: 'device-pixel-content-box'}); } catch { ro.observe(el); }

  function draw(quick) {
    clearTimeout(rest);
    if (quick) rest = setTimeout(draw, 140);
    cancelAnimationFrame(raf); raf = requestAnimationFrame(() => paint(quick));
  }
  function paint(quick) {
    const im = src();
    if (el.hidden || !W) return;
    if (!im || !size) { cv.width = cv.height = 1; map.hidden = true; pct.textContent = ''; return; }
    inside();
    // While moving, fewer pixels are calculated so the image keeps up
    const q = quick ? Math.min(1, Math.sqrt(1.6e6 / (W * H))) : 1, w = Math.round(W * q), ht = Math.round(H * q), s = zoom() * q;
    if (cv.width !== w || cv.height !== ht) { cv.width = w; cv.height = ht; } else g.clearRect(0, 0, w, ht);
    const dw = size[0] * s, dh = size[1] * s, x = Math.round(w / 2 - cx * dw), y = Math.round(ht / 2 - cy * dh);
    const x0 = Math.max(0, x), y0 = Math.max(0, y), x1 = Math.min(w, Math.round(x + dw)), y1 = Math.min(ht, Math.round(y + dh));
    if (x1 <= x0 || y1 <= y0) return;
    const f = im.width / size[0];
    g.imageSmoothingEnabled = Math.abs(s - f) > 1e-3; g.imageSmoothingQuality = quick ? 'medium' : 'high';
    g.drawImage(im, (x0 - x) / s * f, (y0 - y) / s * f, (x1 - x0) / s * f, (y1 - y0) / s * f, x0, y0, x1 - x0, y1 - y0);
    const px = g.getImageData(x0, y0, x1 - x0, y1 - y0); recolor(px, adj, levels); g.putImageData(px, x0, y0);
    blank(g, x, y, dw, dh, x0, y0, x1, y1);
    const zoomed = zoom() > fit() * 1.02;
    pct.textContent = Math.round(zoom() * 100) + ' %'; cv.classList.toggle('grab', zoomed);
    bOut.disabled = zoom() <= min() * 1.001; bIn.disabled = zoom() >= max() * 0.999; bFit.className = zoomed || zoom() < fit() * 0.98 ? '' : 'on'; bOne.className = Math.abs(zoom() - 1) < 1e-3 ? 'on' : '';
    map.hidden = !zoomed;
    if (zoomed) drawMap();
  }
  /** Empty corners are painted after the colours, as in _paint() in imaging.py */
  function blank(c, x, y, w, ht, x0, y0, x1, y1) {
    if (!outline) return;
    c.save(); c.beginPath(); c.rect(x0, y0, x1 - x0, y1 - y0); c.clip();
    c.beginPath(); c.rect(x0, y0, x1 - x0, y1 - y0);
    outline.forEach(([u, v], i) => c[i ? 'lineTo' : 'moveTo'](x + u * w, y + v * ht));
    c.closePath(); c.fillStyle = fill; c.fill('evenodd'); c.restore();
  }
  function drawMap() {
    const m = Math.min(190, el.clientWidth * 0.3) / Math.max(...size), w = Math.max(1, Math.round(size[0] * m)), ht = Math.max(1, Math.round(size[1] * m));
    if (map.width !== w || map.height !== ht) { map.width = w; map.height = ht; }
    mg.drawImage(base || full, 0, 0, w, ht);
    const px = mg.getImageData(0, 0, w, ht); recolor(px, adj, levels); mg.putImageData(px, 0, 0);
    blank(mg, 0, 0, w, ht, 0, 0, w, ht);
    const vw = Math.min(1, W / size[0] / zoom()) * w, vh = Math.min(1, H / size[1] / zoom()) * ht, x = cx * w - vw / 2, y = cy * ht - vh / 2;
    mg.fillStyle = 'rgba(0,0,0,.5)'; mg.beginPath(); mg.rect(0, 0, w, ht); mg.rect(x, y, vw, vh); mg.fill('evenodd');
    mg.strokeStyle = '#ff9a4d'; mg.lineWidth = 2; mg.strokeRect(Math.max(1, x), Math.max(1, y), Math.min(w - 2, vw), Math.min(ht - 2, vh));
  }

  /** Zoom so that the point (px, py) on the screen stays put. Without a point: the centre. */
  function zoomTo(v, px = W / 2, py = H / 2) {
    if (!size) return;
    inside();
    const old = zoom(), n = Math.min(max(), Math.max(min(), v)), dx = px - W / 2, dy = py - H / 2;
    cx += dx / size[0] * (1 / old - 1 / n); cy += dy / size[1] * (1 / old - 1 / n);
    z = Math.abs(n / fit() - 1) < 0.01 ? 0 : n;
    draw(true);
  }
  const zoomBy = f => zoomTo(zoom() * f);
  const at = e => { const r = cv.getBoundingClientRect(); return [(e.clientX - r.left) / r.width * W, (e.clientY - r.top) / r.height * H]; };
  el.addEventListener('wheel', e => { e.preventDefault(); if (e.target !== map) zoomTo(zoom() * Math.exp(-Math.max(-120, Math.min(120, e.deltaY * (e.deltaMode ? 30 : 1))) / 300), ...at(e)); }, {passive: false});
  const fingers = new Map();
  cv.addEventListener('pointerdown', e => { if (e.button) return; cv.setPointerCapture(e.pointerId); fingers.set(e.pointerId, at(e)); });
  cv.addEventListener('pointermove', e => {
    const old = fingers.get(e.pointerId);
    if (!old || !size) return;
    const now = at(e);
    if (fingers.size === 2) {
      const o = [...fingers].find(([i]) => i !== e.pointerId)[1], d = p => Math.hypot(p[0] - o[0], p[1] - o[1]);
      zoomTo(zoom() * d(now) / Math.max(1, d(old)), (now[0] + o[0]) / 2, (now[1] + o[1]) / 2);
    } else { cx -= (now[0] - old[0]) / size[0] / zoom(); cy -= (now[1] - old[1]) / size[1] / zoom(); draw(true); }
    fingers.set(e.pointerId, now);
  });
  for (const t of ['pointerup', 'pointercancel']) cv.addEventListener(t, e => fingers.delete(e.pointerId));
  cv.addEventListener('dblclick', e => z ? (z = 0, draw()) : zoomTo(1, ...at(e)));
  const jump = e => { const r = map.getBoundingClientRect(); cx = (e.clientX - r.left) / r.width; cy = (e.clientY - r.top) / r.height; draw(true); };
  map.addEventListener('pointerdown', e => { e.preventDefault(); map.setPointerCapture(e.pointerId); jump(e); });
  map.addEventListener('pointermove', e => { if (map.hasPointerCapture(e.pointerId)) jump(e); });

  const release = () => { if (holding) { holding = false; if (!pinned) z = 0; sync(); } };
  const pin = on => { pinned = on; store.set('big', on); if (!on) z = 0; sync(); onpin(on); };
  const keys = e => {
    if (el.hidden || !pinned || document.querySelector('dialog') || e.target.closest?.('input,textarea,select')) return;
    if (e.key === 'Escape') pin(false); else if (e.key === '+') zoomBy(1.5); else if (e.key === '-') zoomBy(1 / 1.5); else if (e.key === '0') { z = 0; draw(); } else if (e.key === '1') zoomTo(1);
  };
  for (const t of ['pointerup', 'pointercancel', 'blur']) addEventListener(t, release);
  document.addEventListener('keydown', keys);

  return {
    el, set, get pinned() { return pinned; }, onpin(f) { onpin = f; }, toggle() { pin(!pinned); },
    colors(a) { adj = a; if (!el.hidden) draw(true); },
    /** Show the image while a slider in box is held down or moved with the arrow keys */
    follow(box) {
      const hold = low => { holding = true; el.classList.toggle('low', low); sync(); };
      box.addEventListener('pointerdown', e => { if (e.target.type === 'range' && !e.button) hold(e.clientY < innerHeight / 2); });
      box.addEventListener('keydown', e => { if (e.target.type === 'range' && /^(Arrow|Page|Home|End)/.test(e.key)) hold(e.target.getBoundingClientRect().top < innerHeight / 2); });
      box.addEventListener('keyup', release);
    },
    destroy() { ctl?.abort(); clearTimeout(prefetch); clearTimeout(rest); ro.disconnect(); for (const t of ['pointerup', 'pointercancel', 'blur']) removeEventListener(t, release); document.removeEventListener('keydown', keys); },
  };
}
