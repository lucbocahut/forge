// The characters: agents, their tools, the boxes of work and the truck. Looks only; who exists comes from the store.
import { h } from './draw.js';

const INK = '#0a0c0f', FACE = '#12151a', SHINE = 'rgba(255,255,255,.22)';
const rr = (x, y, w, h, r) => `M${x + r} ${y}h${w - 2 * r}a${r} ${r} 0 0 1 ${r} ${r}v${h - 2 * r}a${r} ${r} 0 0 1 ${-r} ${r}h${2 * r - w}a${r} ${r} 0 0 1 ${-r} ${-r}v${2 * r - h}a${r} ${r} 0 0 1 ${r} ${-r}Z`;
const dot = (x, y, r) => `M${x - r} ${y}a${r} ${r} 0 1 0 ${2 * r} 0a${r} ${r} 0 1 0 ${-2 * r} 0Z`;
const P = (d, f, k, w) => ({ d, f: f || 'none', k: k || 'none', w: w || 0 });
const ZZZ = P('M82 22h8l-8 9h8M92 6h6l-6 7h6', '', '#8b929c', 2.4);
const BOW = (x, y) => [P(`M${x} ${y}l-13 -8v16ZM${x} ${y}l13 -8v16Z`, '#efe3c8', INK, 2), P(dot(x, y, 4), '#fbf6ea', INK, 2)];
// eyes in a face of side c, standing on (x, y)
function face(x, y, c, mood) {
  const ex = c * .19, ey = y - c * .46, r = c * .075, my = y - c * .25;
  const eyes = (dx, dy) => P(dot(x - ex + dx, ey + dy, r) + dot(x + ex + dx, ey + dy, r), FACE);
  const shut = P(`M${x - ex - r * 1.4} ${ey}h${r * 2.8}M${x + ex - r * 1.4} ${ey}h${r * 2.8}`, '', FACE, c * .07);
  const line = (d) => P(d, '', FACE, c * .05);
  const flat = line(`M${x - c * .06} ${my}h${c * .12}`), smile = line(`M${x - c * .08} ${my - c * .03}q${c * .08} ${c * .08} ${c * .16} 0`);
  if (mood === 'sleep') return [shut, line(dot(x, my, c * .035))];
  if (mood === 'rest') return [shut, flat];
  if (mood === 'happy') return [P([-1, 1].map((s) => `M${x + s * ex - r * 1.3} ${ey + r * .5}q${r * 1.3} ${-r * 2} ${r * 2.6} 0`).join(''), '', FACE, c * .07), smile];
  if (mood === 'worried') return [eyes(0, 0), line(`M${x - c * .09} ${my}q${c * .045} ${-c * .05} ${c * .09} 0t${c * .09} 0M${x - ex - r * 1.8} ${ey - r * 2.2}l${r * 3} ${-r * 1.2}M${x + ex + r * 1.8} ${ey - r * 2.2}l${-r * 3} ${-r * 1.2}`)];
  return mood === 'busy' ? [eyes(0, c * .05), flat] : [eyes(c * .06, -c * .03), smile];
}
// A unit of work: a box without a face. Yellow with "!" means only one thing: it waits for the person.
export function cube(fill, { ask, nap, going, hurt } = {}) {
  return [P(rr(17, 39, 66, 66, 16), fill, INK, 2.6), P(rr(21, 43, 58, 16, 7), SHINE),
    ...(ask ? [P(dot(50, 74, 21), '#ffd27a', INK, 2.6), P('M50 63v12', '', INK, 6.4), P(dot(50, 84.5, 3.7), INK)] : []),
    ...(going ? BOW(30, 40) : []), ...(hurt ? [P('M58 41l18 16 5 -6 -18 -16Z', '#efe3c8', INK, 1.8)] : []),
    ...(nap ? [P('M35 67h15l-15 19h15M57 58h10l-10 12h10', '', FACE, 5)] : [])];
}
export const HOLDS = {
  hammer: [P('M86 88v-26', '', '#8a6a4c', 5), P(rr(75, 54, 24, 11, 3), '#d5dbe2', INK, 2.2)],
  wrench: [P('M87 90v-22', '', '#d5dbe2', 6), P('M79 58v8l8 6 8 -6v-8l-5 4h-6Z', '#d5dbe2', INK, 2)],
  lens: [P('M90 78l6 11', '', '#8a6a4c', 5), P(dot(86, 68, 10), 'rgba(240,235,225,.5)', '#d5dbe2', 4)],
  lock: [P('M80 68v-6a6 6 0 0 1 12 0v6', '', '#d5dbe2', 4), P(rr(75, 67, 22, 18, 4), '#c9b487', INK, 2.2), P(dot(86, 75, 2.5), INK)],
  shield: [P('M86 54c5 4 9 4 13 5v10c0 8 -6 13 -13 16 -7 -3 -13 -8 -13 -16v-10c4 -1 8 -1 13 -5Z', '#d5dbe2', INK, 2.4), P('M80 69l5 5 8 -9', '', INK, 3)],
  laptop: [P(rr(70, 60, 28, 19, 3), '#2a2f37', INK, 2.2), P('M66 82h36', '', '#d5dbe2', 5)],
  lantern: [P('M80 60a6 6 0 0 1 12 0', '', '#8a6a4c', 3), P(rr(76, 60, 20, 24, 5), '#c9b487', INK, 2.4), P('M76 68h20', '', INK, 2)],
  phone: [P(rr(77, 55, 18, 30, 4), '#2a2f37', INK, 2.2), P(rr(80, 59, 12, 19, 1), '#d5dbe2')],
  stopwatch: [P('M87 58v-6M82 51h10', '', '#d5dbe2', 4), P(dot(87, 71, 12), '#efe3c8', INK, 2.4), P('M87 64v7l5 3', '', FACE, 2.4)],
  none: [],
  clipboard: [P(rr(76, 58, 22, 28, 3), '#efe3c8', INK, 2.2), P('M81 66h12M81 72h12M81 78h7', '', FACE, 2)],
};
const TOPS = {
  spark: P('M50 2l5 13 13 5 -13 5 -5 9 -5 -9 -13 -5 13 -5Z', '#efe0c2', INK, 2.2), bolt: P('M57 2l-15 19h9l-4 13 16 -20h-9l7 -12Z', '#ddd8cd', INK, 2.2),
  cap: P('M27 35q1 -23 23 -23t23 23h17v-6q-8 -3 -18 -2', '#5d554e', INK, 2.4), leaf: P('M50 34q-2 -17 -22 -21 1 20 22 21 0 -21 21 -27 1 24 -21 27Z', '#a3a88a', INK, 2.4),
  helmet: P('M20 36v-8a30 22 0 0 1 60 0v8ZM50 8v28', '#5a5550', INK, 2.6), antenna: P('M38 34l-9 -19M62 34l9 -19' + dot(29, 13, 5) + dot(71, 13, 5), '#cfc4b4', INK, 2.6),
  ears: P('M18 50l3 -36 20 20M82 50l-3 -36 -20 20', '#77624f', INK, 2.4), bun: P(dot(34, 25, 11) + dot(66, 25, 11), '#6b4a3a', INK, 2.4), tuft: P('M50 34q-15 -7 -12 -25 9 4 12 12 3 -11 14 -15 2 19 -14 28Z', '#7a6148', INK, 2.4), beanie: P('M26 35q0 -23 24 -23t24 23Z' + dot(50, 10, 5.5), '#6d6a62', INK, 2.4), visor: P('M22 36v-7h56v7ZM34 29v-11h32v11', '#585c58', INK, 2.4), ribbon: P('M50 27l-17 -10v19ZM50 27l17 -10v19Z' + dot(50, 27, 4), '#a08a78', INK, 2.4),
  boss: P('M34 33q0 -21 16 -21t16 21Z', '#f4efe2', INK, 2.4),
};
const BODY = {
  box: rr(14, 32, 72, 50, 10), round: rr(14, 32, 72, 50, 24), slim: rr(22, 32, 56, 50, 12),
  dome: 'M14 77v-15a36 30 0 0 1 72 0v15a5 5 0 0 1 -5 5h-62a5 5 0 0 1 -5 -5Z',
  bell: 'M29 32h42a8 8 0 0 1 8 7l8 35a7 7 0 0 1 -7 8h-60a7 7 0 0 1 -7 -8l8 -35a8 8 0 0 1 8 -7Z',
  barrel: 'M24 32h52q18 25 0 50h-52q-18 -25 0 -50Z', gem: 'M27 32h46l14 14v22l-14 14h-46l-14 -14v-22Z',
};
export function worker(look, mood, empty) {
  return [P(rr(26, 74, 10, 24, 4) + rr(64, 74, 10, 24, 4), look.fill, INK, 2.6), P(rr(18, 96, 21, 9, 4) + rr(61, 96, 21, 9, 4), '#2a2f37', INK, 2.6), TOPS[look.top] || P(''),
    P(BODY[look.body], look.fill, INK, 2.8), P(rr(30, 36, 40, 7, 3), SHINE), ...face(50, 79, 58, mood), ...(empty ? [] : HOLDS[look.holds]), ...(mood === 'sleep' ? [ZZZ] : [])];
}
export const TRUCK = [P(rr(120, 84, 96, 68, 8), '#dfe5e1', INK, 3), P('M216 104h22l14 20v28h-36Z', '#8d979b', INK, 3), P('M224 111h11l8 12h-19Z', '#dfe5e1', INK, 2), P(dot(146, 155, 13) + dot(232, 155, 13), '#2a2f37', INK, 3), P(dot(146, 155, 4) + dot(232, 155, 4), '#acb7b9')];

const look = (fill, body, top, holds) => ({ fill, body, top, holds });
const LOOKS = {
  Ember: look('#bd8670', 'barrel', 'spark', 'hammer'),
  Bolt: look('#a8a097', 'gem', 'bolt', 'wrench'),
  Juno: look('#caa688', 'bell', 'bun', 'hammer'),
  Cleo: look('#b39c92', 'slim', 'beanie', 'wrench'),
  Dash: look('#d8c6a2', 'round', 'tuft', 'hammer'),
  Iris: look('#d2c3aa', 'slim', 'cap', 'lens'),
  Rune: look('#9d9b8e', 'gem', 'visor', 'lens'),
  Kit: look('#c6b3a3', 'dome', 'ribbon', 'phone'),
  Moss: look('#b3a58a', 'dome', 'leaf', 'lock'),
  Flint: look('#8b8580', 'box', 'helmet', 'shield'),
  Pixel: look('#e8e1d6', 'round', 'antenna', 'laptop'),
  Hoot: look('#95806f', 'round', 'ears', 'lantern'),
  Maud: look('#c9a98c', 'bell', 'boss', 'clipboard'),
  Otis: look('#b5a798', 'slim', 'boss', 'clipboard'),
  Pip: look('#c39a8b', 'dome', 'boss', 'clipboard'),
  Tick: look('#a9b0a2', 'box', 'antenna', 'stopwatch'), Tock: look('#c2b8ac', 'box', 'visor', 'stopwatch'),
};
export const YOU = look('#ffd27a', 'round', 'none', 'none');
const TOOL = { manager: 'clipboard', watch: 'lantern', test: 'stopwatch', code: 'lens', tryout: 'phone', privacy: 'lock', security: 'shield', simulator: 'laptop' };
const FILLS = ['#bd8670', '#a8a097', '#caa688', '#b39c92', '#d8c6a2', '#d2c3aa', '#9d9b8e', '#c6b3a3', '#b3a58a', '#8b8580', '#95806f'];
// Somebody new gets a look from the name, always the same one, and the tool of the trade.
export function lookOf(agent) {
  if (Object.hasOwn(LOOKS, agent.name)) return LOOKS[agent.name];
  const n = [...agent.name].reduce((s, c) => (s * 31 + c.charCodeAt(0)) >>> 0, 7), tops = Object.keys(TOPS).filter((t) => t !== 'boss'), bodies = Object.keys(BODY);
  return look(FILLS[n % FILLS.length], bodies[(n >>> 5) % bodies.length], agent.role === 'manager' ? 'boss' : tops[(n >>> 9) % tops.length], TOOL[agent.role] || (n % 2 ? 'hammer' : 'wrench'));
}
export const swings = (look) => ['hammer', 'wrench'].includes(look.holds) ? 'tap' : 'scan';

const VIEWS = { full: '0 0 100 108', box: '15 37 70 70', head: '8 6 84 84', truck: '118 82 122 88' };
export const picture = (paths, cls = '', view = 'full') => h('svg', { class: cls, viewBox: VIEWS[view], 'aria-hidden': 'true' },
  paths.map((p) => h('path', { d: p.d, fill: p.f, stroke: p.k, 'stroke-width': p.w, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' })));
export const box = (paths, cls = '') => picture(paths, 'box ' + cls, 'box');
export const head = (paths) => h('span', { class: 'head' }, picture(paths, '', 'head'));
