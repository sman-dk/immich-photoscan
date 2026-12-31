import {t} from './lib.js';
// Cropping frames on top of the scan. Coordinates are raw scan pixels.
const NS = 'http://www.w3.org/2000/svg';
const s = (t, a, ...k) => { const e = document.createElementNS(NS, t); for (const n in a) e.setAttribute(n, a[n]); e.append(...k); return e; };
const rad = d => d * Math.PI / 180;

/** How far each side [l, t, r, b] has to move in to touch the scan. null if the frame is entirely outside. */
function excess(b, W, H) {
  const a = rad(b.angle), c = Math.cos(a), n = Math.sin(a), w = b.w / 2, h = b.h / 2;
  let p = [[0, 0], [W, 0], [W, H], [0, H]].map(([x, y]) => [(x - b.cx) * c + (y - b.cy) * n, -(x - b.cx) * n + (y - b.cy) * c]);
  for (const [ax, lim, sign] of [[0, w, 1], [0, w, -1], [1, h, 1], [1, h, -1]]) {
    const out = [];
    p.forEach((q, i) => {
      const o = p.at(i - 1), dq = lim - sign * q[ax], dp = lim - sign * o[ax], f = dp / (dp - dq);
      if ((dq >= 0) !== (dp >= 0)) out.push([o[0] + (q[0] - o[0]) * f, o[1] + (q[1] - o[1]) * f]);
      if (dq >= 0) out.push(q);
    });
    p = out;
    if (!p.length) return null;
  }
  const x = p.map(q => q[0]), y = p.map(q => q[1]);
  return [Math.min(...x) + w, Math.min(...y) + h, w - Math.max(...x), h - Math.max(...y)];
}
const shift = (b, x, y) => { const a = rad(b.angle); return {...b, cx: b.cx + x * Math.cos(a) - y * Math.sin(a), cy: b.cy + x * Math.sin(a) + y * Math.cos(a)}; };
/** Pull the frame in until all four sides touch the scan. Same calculation as fit_page() in imaging.py. */
export function fit(b, W, H) {
  const e = excess(b, W, H);
  if (!e) return null;
  if (Math.max(...e) < 0.01) return b;
  const [l, t, r, d] = e;
  return {...shift(b, (l - r) / 2, (t - d) / 2), w: b.w - l - r, h: b.h - t - d};
}
/** Push the frame back without making it smaller */
function push(b, W, H) {
  for (let i = 0; i < 12; i++) {
    const e = excess(b, W, H);
    if (!e) return null;
    if (Math.max(...e) < 0.01) break;
    b = shift(b, e[0] - e[2], e[1] - e[3]);
  }
  return fit(b, W, H);
}

export function editor(scan, {selected, onselect, onchange, locked}) {
  const W = scan.width, H = scan.height;
  const svg = s('svg', {class: 'editor', viewBox: `0 0 ${W} ${H}`, role: 'application', 'aria-label': t('Cropping frames on the scan')});
  const layer = s('g', {}), blank = s('g', {});
  svg.append(blank, s('image', {href: `/api/scans/${scan.id}/preview.jpg?v=${encodeURIComponent(scan.created)}`, width: W, height: H}), layer);
  let photos = scan.photos, sel = new Set(selected), drag = null;
  const px = () => { const m = svg.getScreenCTM(); return m ? 1 / m.a : W / 800; };
  const point = e => new DOMPoint(e.clientX, e.clientY).matrixTransform(svg.getScreenCTM().inverse());

  function draw() {
    const u = px();
    // Lies below the scan and only shows where nothing was scanned
    blank.replaceChildren(...photos.map(({box: b}) => s('rect', {class: 'blank', fill: scan.fill, x: -b.w / 2, y: -b.h / 2, width: b.w, height: b.h, transform: `translate(${b.cx} ${b.cy}) rotate(${b.angle})`})));
    layer.replaceChildren(...photos.map((p, i) => {
      const b = p.box, x = -b.w / 2, y = -b.h / 2, on = sel.has(p.id);
      const g = s('g', {transform: `translate(${b.cx} ${b.cy}) rotate(${b.angle})`, class: on ? 'sel' : '', 'data-id': p.id});
      g.append(s('rect', {class: 'under', x, y, width: b.w, height: b.h}), s('rect', {class: 'box', x, y, width: b.w, height: b.h, 'data-act': 'move'}));
      // The thick line shows which side will be up on the finished photo
      const edge = [[x, y, -x, y], [x, y, x, -y], [x, -y, -x, -y], [-x, y, -x, -y]][p.quarter];
      g.append(s('line', {class: 'up', x1: edge[0], y1: edge[1], x2: edge[2], y2: edge[3]}));
      const n = s('text', {class: 'num', x: x + 10 * u, y: y + 24 * u, 'font-size': 18 * u, 'stroke-width': 4 * u}); n.textContent = i + 1; g.append(n);
      if (on && sel.size === 1 && !locked) {
        for (const [sx, sy] of [[-1, -1], [0, -1], [1, -1], [1, 0], [1, 1], [0, 1], [-1, 1], [-1, 0]]) {
          const c = {cx: sx * b.w / 2, cy: sy * b.h / 2};
          g.append(s('circle', {class: 'h', ...c, r: (sx && sy ? 7 : 5) * u, 'stroke-width': u}), s('circle', {class: 'hit', ...c, r: 18 * u, 'data-act': 'size', 'data-sx': sx, 'data-sy': sy, style: 'cursor:crosshair'}));
        }
        const inside = b.cy - b.h / 2 < 40 * u, ry = inside ? y + 40 * u : y - 32 * u;
        g.append(s('line', {x1: 0, y1: y, x2: 0, y2: ry, stroke: '#ff9a4d', 'stroke-width': 1.5 * u}), s('circle', {class: 'h', cx: 0, cy: ry, r: 8 * u, 'stroke-width': u}),
          s('circle', {class: 'hit', cx: 0, cy: ry, r: 20 * u, 'data-act': 'turn', style: 'cursor:grab'}));
      }
      return g;
    }));
  }
  svg.addEventListener('pointerdown', e => {
    if (e.button) return;
    const g = e.target.closest('[data-id]');
    if (!g) { if (e.target.tagName === 'image' && sel.size) { sel.clear(); draw(); onselect([]); } return; }
    const id = +g.dataset.id, p = photos.find(x => x.id === id);
    if (e.shiftKey || e.ctrlKey || e.metaKey) { sel.has(id) ? sel.delete(id) : sel.add(id); draw(); return onselect([...sel]); }
    const changed = !(sel.size === 1 && sel.has(id));
    if (locked) { sel = new Set([id]); draw(); return onselect([id]); }
    drag = {p, act: e.target.dataset.act, sx: +e.target.dataset.sx, sy: +e.target.dataset.sy, from: point(e), b: {...p.box}, moved: false};
    svg.setPointerCapture(e.pointerId);
    if (changed) { sel = new Set([id]); draw(); onselect([id]); }
  });
  svg.addEventListener('pointermove', e => {
    if (!drag) return;
    const q = point(e), {b, p, from} = drag, dx = q.x - from.x, dy = q.y - from.y, a = rad(b.angle), c = Math.cos(a), n = Math.sin(a);
    if (!drag.moved && Math.hypot(dx, dy) < 4 * px()) return;
    drag.moved = true;
    let to = null;
    if (drag.act === 'move') to = push({...b, cx: Math.min(W, Math.max(0, b.cx + dx)), cy: Math.min(H, Math.max(0, b.cy + dy))}, W, H);
    if (drag.act === 'size') { // the opposite corner/edge stays fixed
      const min = 25 * px(), w = Math.max(min, b.w + drag.sx * (dx * c + dy * n)), hh = Math.max(min, b.h + drag.sy * (-dx * n + dy * c));
      const u = drag.sx * (w - b.w) / 2, v = drag.sy * (hh - b.h) / 2;
      to = fit({...b, w, h: hh, cx: b.cx + u * c - v * n, cy: b.cy + u * n + v * c}, W, H);
    }
    if (drag.act === 'turn') {
      const t = q => Math.atan2(q.y - b.cy, q.x - b.cx) * 180 / Math.PI;
      let ang = b.angle + t(q) - t(from);
      if (e.shiftKey || Math.abs(ang) < 0.3) ang = Math.round(ang);
      to = fit({...b, angle: ang}, W, H);
    }
    if (to && Math.min(to.w, to.h) >= 20) p.box = to;
    draw();
  });
  const end = () => { if (drag?.moved) onchange(drag.p); drag = null; };
  svg.addEventListener('pointerup', end); svg.addEventListener('pointercancel', end);
  new ResizeObserver(draw).observe(svg);
  svg.busy = () => !!drag;
  svg.update = (ph, ids) => { photos = ph; sel = new Set(ids); draw(); };
  draw();
  return svg;
}
