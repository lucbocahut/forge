// Describes elements, and changes on the page only what differs, so that typing, focus and movement go on.
const SVG = 'http://www.w3.org/2000/svg';
export const h = (tag, props, ...kids) => ({ tag, props: props || {}, kids: kids.flat(Infinity).filter((k) => k != null && k !== false && k !== '') });

function set(el, name, value, old) {
  if (name === 'key' || value === old) return;
  if (name === 'style') el.style.cssText = value || '';
  else if (name === 'value') { if (el.value !== value) el.value = value; }
  else if (name.startsWith('on')) el[name] = value || null;
  else if (value == null || value === false) el.removeAttribute(name);
  else el.setAttribute(name, value === true ? '' : value);
}

function make(v) {
  if (typeof v !== 'object') return document.createTextNode(v);
  const el = v.tag === 'svg' || v.tag === 'path' ? document.createElementNS(SVG, v.tag) : document.createElement(v.tag);
  el.was = { tag: v.tag, props: {} }; el.own = [];
  update(el, v);
  return el;
}

function update(el, v) {
  if (typeof v !== 'object') { if (el.data !== String(v)) el.data = v; return; }
  const old = el.was.props;
  for (const name in old) if (!(name in v.props)) set(el, name, null, old[name]);
  for (const name in v.props) if (name !== 'value') set(el, name, v.props[name], old[name]);
  el.was = v;
  children(el, v.kids);
  if ('value' in v.props) set(el, 'value', v.props.value);
}

// Things with a key are only ever themselves again. The rest is matched in order. What movement added is left alone.
export function children(el, list) {
  const kind = (v) => typeof v === 'object' ? v.tag : '#', keyed = new Map(), loose = [];
  for (const n of el.own || []) { const k = n.was && n.was.props.key; if (k != null) keyed.set(k, n); else loose.push(n); }
  const next = list.map((v) => {
    const k = typeof v === 'object' ? v.props.key : null, mine = k != null ? keyed.get(k) : loose.find((n) => (n.was ? n.was.tag : '#') === kind(v));
    if (!mine || (mine.was ? mine.was.tag : '#') !== kind(v)) return make(v);
    if (k != null) keyed.delete(k); else loose.splice(0, loose.indexOf(mine) + 1).forEach((n) => n !== mine && n.remove());
    update(mine, v);
    return mine;
  });
  [...keyed.values(), ...loose].forEach((n) => n.remove());
  let at = el.firstChild;
  for (const n of next) { if (n === at) at = at.nextSibling; else el.insertBefore(n, at); }
  el.own = next;
}
