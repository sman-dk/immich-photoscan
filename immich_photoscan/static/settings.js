import {h, api, guard, toast, t, LANG} from './lib.js';
import {peopleSettings} from './faces.js';
import {tokens} from './form.js';

export const ADJ = [['auto', t('Auto'), 0], ['shadows', t('Shadows'), -100], ['brightness', t('Brightness'), -100], ['contrast', t('Contrast'), -100], ['saturation', t('Saturation'), -100], ['warmth', t('Warmth'), -100]];

export function slider(name, value, min, max, oninput, key) {
  const o = h('output', {}, value);
  return h('label', {class: 'slider'}, name, h('input', {type: 'range', min, max, value, 'data-k': key, oninput: e => { o.textContent = e.target.value; oninput(+e.target.value); }}), o);
}

export async function settingsPage(root, app) {
  const s = await api('GET', '/settings');
  const adj = s.adj, view = h('img', {class: 'big', alt: t('Your latest photo with these colours')}), sliders = h('div', {class: 'stack tight'});
  let timer, alive = true;
  const show = () => { if (s.sample) view.src = `/api/photos/${s.sample}/try.jpg?adj=${encodeURIComponent(JSON.stringify(adj))}`; };
  const langSelect = (name, key, done) => h('label', {class: 'fld'}, h('span', {}, name), h('select', {'data-k': key, onchange: guard(async e => { await api('PUT', '/settings', {[key]: e.target.value}); done(); })},
    Object.entries(s.languages).map(([k, n]) => h('option', {value: k, selected: k === s[key]}, n))));
  const draw = () => sliders.replaceChildren(...ADJ.map(([k, n, min]) => slider(n, adj[k], min, 100, v => { adj[k] = v; clearTimeout(timer); timer = setTimeout(show, 150); }, k)));
  const turn = h('div', {class: 'stack tight'}, h('p', {class: 'dim'}, t('Looking for scanners …'))), hw = h('div', {class: 'stack'}, h('p', {class: 'dim'}, t('Asking the scanner …')));
  draw(); show();
  root.replaceChildren(h('div', {class: 'page settings'}, h('h1', {}, t('Settings')),
    h('section', {class: 'stack'}, h('h2', {}, t('Language')), h('div', {class: 'stack', style: 'max-width:430px'},
      langSelect(t('Language of the app'), 'lang', () => location.reload()),
      langSelect(t('Language of dates and tags in Immich'), 'meta_lang', () => { toast(t('Saved.')); app.poll(); }),
      h('p', {class: 'dim small'}, t('Used for text the app writes itself, such as “June 1984” and “People/…”. If you change it, uploaded photos are marked as changed until you upload them again.')))),
    h('section', {class: 'stack'}, h('h2', {}, t('Default colours for new scans')),
      h('p', {class: 'dim'}, t('The original is not changed, and the colours can be edited on each photo. A batch with its own colours uses those.')),
      h('div', {class: 'two'}, h('div', {class: 'stack'}, sliders,
        h('div', {class: 'row'}, h('button', {class: 'primary', onclick: guard(async () => { await api('PUT', '/settings', {adj}); toast(t('New scans get these colours.')); })}, t('Save colours')),
          h('button', {onclick: () => { for (const [k] of ADJ) adj[k] = 0; draw(); show(); }}, t('Reset'))),
        h('button', {onclick: guard(async () => { await api('PUT', '/settings', {adj}); const r = await api('POST', '/settings/apply'); toast(r.count ? t('Applied to {n} photos that have not been prepared.', {n: r.count}) : t('There are no photos left to prepare.')); app.poll(); })}, t('Save, and apply to everything not prepared'))),
        h('div', {class: 'sample'}, s.sample ? view : h('p', {class: 'dim'}, t('Your latest photo is shown here once you have scanned something.'))))),
    h('section', {class: 'stack'}, h('h2', {}, t('Required information')), h('p', {class: 'dim'}, t('What has to be filled in before a photo can be approved under Review. “Or unknown” adds a button for saying that it is not known. That is only noted here, and nothing about it is sent to Immich, except that photos with an unknown date get a tag.')),
      h('div', {class: 'stack', style: 'max-width:430px'}, [['date', t('Date')], ['place', t('Place')], ['people', t('People')], ['description', t('Description')]].map(([k, n]) => h('label', {class: 'fld'}, h('span', {}, n), h('select', {'data-req': k, onchange: guard(async e => { await api('PUT', '/settings', {required: {[k]: e.target.value}}); await app.reload(); toast(t('Saved.')); })},
        [['', t('Optional')], ['yes', t('Required')], ['unknown', t('Required, or unknown')]].map(([v, x]) => h('option', {value: v, selected: s.required[k] === v}, x))))))),
    h('section', {class: 'stack'}, h('h2', {}, t('Empty corners')), h('p', {class: 'dim'}, t('If a frame is slanted and reaches past the edge of the scan, nothing was scanned in the corners. They get this colour. Uploaded photos are not changed.')),
      h('div', {class: 'row'}, [['white', t('White')], ['black', t('Black')]].map(([v, n]) => h('label', {class: 'check'}, h('input', {type: 'radio', name: 'fill', value: v, checked: s.fill === v, onchange: guard(async () => { await api('PUT', '/settings', {fill: v}); toast(v === 'white' ? t('White corners from now on.') : t('Black corners from now on.')); })}), n)))),
    h('section', {class: 'stack'}, h('h2', {}, t('Direction of the scanner')), h('p', {class: 'dim'}, t('Some scanners deliver the image upside down. Tick the box if yours does. The whole scan is turned before photos are found, without any loss. Scans you have already made are not changed.')), turn),
    h('section', {class: 'stack'}, h('h2', {}, t('The scanner’s own processing')), hw), h('section', {class: 'stack'}, h('h2', {}, t('Default tags for upload')),
      h('p', {class: 'dim'}, t('Filled in beforehand on the upload page, where you can add or remove tags. A slash makes sub-tags. {date} becomes the day of upload and {batch} the name of the batch, e.g. Photoscan/{date}.')),
      h('div', {style: 'max-width:560px'}, tokens('Tags', 'tags', {tags: s.tags}, ['Photoscan', 'Photoscan/{date}', `${t('Batch')}/{batch}`], guard(async x => { await api('PUT', '/settings', x); toast(t('Default tags saved.')); })))), peopleSettings(app)));
  (async () => {
    let list = [], o;
    const drawTurn = () => turn.replaceChildren(...(list.length ? list.map(d => h('label', {class: 'check'}, h('input', {type: 'checkbox', checked: !!s.flip[d.key], onchange: guard(async e => {
      const box = e.target, on = box.checked;
      try { await api('PUT', '/settings', {flip: {[d.key]: on}}); s.flip[d.key] = on; toast(on ? t('New scans will be turned 180°.') : t('New scans will not be turned.')); } catch (x) { box.checked = !on; throw x; }
    })}), t('Turn 180° – {name}', {name: d.name}))) : [h('p', {class: 'dim'}, t('No scanner found.'))]));
    try { list = await api('GET', '/scanners'); if (alive) drawTurn(); if (list.length) o = await api('GET', '/scanners/options?device=' + encodeURIComponent(list[0].id)); } catch (e) { if (alive) { hw.replaceChildren(h('p', {class: 'err'}, e.message)); if (!list.length) drawTurn(); } return; }
    if (!alive) return;
    const keys = Object.keys(o?.tune || {});
    if (!keys.length) return hw.replaceChildren(h('p', {class: 'dim'}, list.length ? t('{name} has no settings for brightness or contrast.', {name: list[0].name}) : t('No scanner found.')));
    const v = Object.fromEntries(keys.map(k => [k, s.scanner[list[0].key]?.[k] ?? o.tune[k].default]));
    const box = h('div', {class: 'stack tight', style: 'max-width:430px'});
    const drawHw = () => box.replaceChildren(...keys.map(k => slider({brightness: t('Brightness'), contrast: t('Contrast')}[k], v[k], o.tune[k].min, o.tune[k].max, x => { v[k] = x; }, 'hw-' + k)));
    drawHw();
    hw.replaceChildren(h('p', {class: 'dim'}, t('Applies to {name}. The processing happens in the scanner before the original is saved, and cannot be undone afterwards. Try one photo at a time, and check that the bright areas do not turn completely white.', {name: list[0].name})), box,
      h('div', {class: 'row'}, h('button', {class: 'primary', onclick: guard(async () => { await api('PUT', '/settings', {scanner: {[list[0].key]: v}}); toast(t('Applies from the next scan.')); })}, t('Save for the scanner')),
        h('button', {onclick: () => { for (const k of keys) v[k] = o.tune[k].default; drawHw(); }}, t('The scanner’s defaults'))));
  })();
  return {refresh() {}, leave() { alive = false; }};
}
