// The screens. What is true comes from the server as one picture; here is only what the person looks at.
import { h, children } from './draw.js';
import { HOLDS, TRUCK, YOU, box, cube, head, lookOf, picture, swings, worker } from './figures.js';
import { mover } from './move.js';
import { inboxWindow, jobWindow, macWindow, personWindow, sentWindow } from './windows.js';

// The only bright colours: how far the work is. Yellow is kept for the person.
export const ROOMS = [['Waiting', '#a3aab4', '#1f2428'], ['Workshop', '#62a8f7', '#17212f'], ['Inspection', '#a58bef', '#221d2f'], ['Loading dock', '#7fd6a0', '#17271e']];
const PACE = { 1: 1, 4: 1.5, 20: 2.5 };
export const many = (n, one, more = one + 's') => `${n} ${n === 1 ? one : more}`;

export const state = { view: 'floor', open: null, find: '', all: false, draft: {}, sure: null, first: null, later: [], said: [], note: '', lost: false };
let pic = null;
const place = document.getElementById('forge');
place.replaceChildren();
const root = document.createElement('div'), air = document.createElement('div');
root.className = 'page'; air.className = 'air'; air.setAttribute('aria-hidden', 'true');
place.append(root, air);
const carry = mover(place, air);

export function show(change) { Object.assign(state, change); draw(); }
export const open = (id) => () => show({ open: id, sure: null });
export const shut = () => show({ open: null, sure: null, later: [], first: null, said: [] });

// ---- telling the engine

async function send(ask) {
  const answer = await fetch('/act', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(ask) });
  if (!answer.ok) throw new Error(answer.status);
  return (await answer.json()).result;
}
export async function act(ask) {
  try {
    const result = await send(ask);
    show({ note: result === 'gone' ? 'That was no longer possible, so nothing changed.' : '' });
    return result;
  } catch { show({ note: 'Forge did not hear that. Please try again.' }); }
}

// ---- the picture, with what the screens need added

function dress(p) {
  const jobs = new Map(p.jobs.map((j) => [j.id, j])), projects = new Map(p.projects.map((x) => [x.id, x]));
  p.jobs.forEach((j) => {
    j.where = projects.get(j.project).name; j.art = cube(ROOMS[j.room][1], j); j.move = j.nap && !j.ask ? 'sleep' : '';
    j.rank = j.ask ? 0 : j.working ? 1 : 2;
  });
  p.agents.forEach((a) => {
    const look = lookOf(a), stopped = !p.running, mood = a.busy ? 'busy' : a.away || stopped ? 'sleep' : 'happy';
    a.look = look; a.on = a.job && jobs.get(a.job); a.art = worker(look, mood, a.busy && !!a.job && a.role !== 'manager'); a.whole = worker(look, mood);
    a.move = mood === 'happy' ? '' : mood; a.tool = a.busy && a.job ? HOLDS[look.holds] : []; a.swing = swings(look); a.more = a.queue.length;
  });
  p.agent = new Map(p.agents.map((a) => [a.id, a]));
  p.projects.forEach((x) => {
    const mine = p.jobs.filter((j) => j.project === x.id), boss = p.agent.get(x.boss);
    x.jobs = mine; x.asks = p.questions.filter((q) => q.project === x.id);
    const mood = boss && boss.busy ? 'busy' : x.dark ? 'sleep' : x.asks.length ? 'worried' : 'open';
    x.art = worker(boss ? boss.look : lookOf({ name: x.name, role: 'manager' }), mood); x.move = { busy: 'busy', sleep: 'sleep' }[mood] || '';
  });
  // What is hidden is only out of sight: its jobs, its agents and its questions are all still in the picture.
  p.inSight = (x) => !projects.get(x.project).hidden;
  p.shipped.forEach((s) => { s.where = projects.get(s.project).name; s.art = cube(ROOMS[3][1], { going: true }); });
  // The person is on the floor too, next to work under way that waits for them.
  const mine = p.jobs.filter((j) => j.ask).sort((a, b) => b.room - a.room);
  p.you = { id: 'you', name: 'You', job: mine.length && mine[0].room ? mine[0].id : null, art: worker(YOU, p.running ? 'open' : 'rest'), tool: [], swing: '', move: '', more: 0, waits: mine };
  p.crew = (j) => [...j.on.map((id) => p.agent.get(id)).filter(Boolean), ...(p.you.job === j.id ? [p.you] : [])];
  return p;
}

// ---- factory floor

const unit = (j) => h('button', { key: j.id, class: 'unit', 'data-move': j.id, onclick: open(j.id), 'aria-haspopup': 'dialog', 'aria-label': j.title, title: j.title }, box(j.art, j.move));
const figure = (a) => h('button', { key: a.id, class: 'hand', 'data-move': a.id, 'data-walks': '', onclick: open(a.id), 'aria-haspopup': 'dialog' },
  h('span', { class: 'body' }, picture(a.art, a.move), h('span', { class: 'tool' }, picture(a.tool, a.swing))),
  h('strong', { class: a.id === 'you' ? 'you' : '' }, a.name, a.more ? h('span', {}, ` +${a.more}`) : ''));

// Waiting boxes stand in piles of four, the next one closest to the agents. What does not fit is a number.
function pile(list, cap) {
  const shown = list.slice(0, cap), piles = [];
  for (let k = 0; k < shown.length; k += 4) piles.unshift(h('div', { class: 'pile', key: 'pile' + k }, shown.slice(k, k + 4).map(unit)));
  return h('div', { class: 'belt' }, h('div', { class: 'piles' }, piles), h('span', { class: 'extra' }, list.length > cap ? `+${list.length - cap}` : ' '));
}

function room(p, i, sent) {
  const [name, ink, wall] = ROOMS[i], here = p.jobs.filter((j) => j.room === i), who = (j) => i && pic.crew(j).length, held = here.filter(who), going = here.filter((j) => j.going && !who(j)), belt = here.filter((j) => !j.going && !who(j));
  // Under the line: what somebody is on, what needs the person and what is leaving. The rest is a number.
  const main = i ? here.filter((j) => j.ask || j.broke || who(j) || j.going).slice(0, 5) : here.filter((j) => j.ask).slice(0, 3), named = main.length ? main : here.slice(0, 1), rest = here.length - named.length;
  return h('div', { key: p.id + i, 'data-zone': p.id + i, class: 'room' + (here.length ? '' : ' empty') + (p.dark && !here.length ? ' dim' : ''), style: `background:${wall}` },
    h('div', { class: 'stage', style: `padding-right:${i === 3 ? 74 + going.length * 25 : 6}px` }, h('strong', { class: 'label', style: `color:${ink}` }, name), h('div', { class: 'ground', 'aria-hidden': 'true' }),
      belt.length ? pile(belt, i ? (held.length > 2 ? 4 : 8) : 12) : '',
      held.length ? h('div', { class: 'groups' }, held.map((j) => h('div', { class: 'group', key: j.id }, pic.crew(j).map(figure), h('div', { class: 'beside' }, unit(j))))) : '',
      i === 3 ? h('div', { class: 'leaving' }, going.map(unit)) : '',
      i === 3 ? h('button', { class: 'truck', 'data-truck': p.id + i, onclick: open('sent:' + p.id), 'aria-haspopup': 'dialog', 'aria-label': `Shipped today in ${p.name}`, title: 'Shipped today' }, picture(TRUCK, '', 'truck')) : ''),
    h('div', { class: 'under' }, named.map((j) => h('strong', { key: j.id, class: j.ask ? 'you' : '' }, j.title)), rest ? h('span', { class: 'soft' }, `+ ${rest} more`) : '',
      sent ? h('button', { class: 'link', onclick: open('sent:' + p.id), 'aria-haspopup': 'dialog' }, `${sent} shipped today`) : ''));
}

const ELSEWHERE = { scan: 'Watch', check: 'Tests the main version', ready: 'Gets packages ready' };
function floor() {
  const resting = pic.agents.filter((a) => !a.busy && a.role !== 'manager');
  return h('div', { class: 'land' }, pic.projects.filter((p) => !p.hidden).map((p) => h('article', { key: p.id, 'data-land': p.id },
    h('div', { class: 'strip', 'data-zone': p.id + 'desk' }, h('button', { class: 'boss', onclick: open(p.id), 'aria-haspopup': 'dialog' }, picture(p.art, p.move), h('span', {}, h('strong', {}, p.name), h('span', { class: 'soft small' }, p.manager ? `${p.manager}, manager` : 'No manager'))), h('p', {}, p.says),
      pic.agents.filter((a) => a.busy && !a.on && a.role !== 'manager' && a.project === p.id).map((a) => h('button', { key: a.id, class: 'post', 'data-move': a.id, 'data-walks': '', onclick: open(a.id), 'aria-haspopup': 'dialog' }, picture(a.whole, a.move), h('span', {}, h('strong', {}, a.name), h('br'), h('span', { class: 'soft' }, ELSEWHERE[a.task] || 'At work'))))),
    h('div', { class: 'floor' }, ROOMS.map((_, i) => room(p, i, i === 3 && pic.shipped.filter((s) => s.project === p.id).length))))),
  h('section', { class: 'break', 'data-land': 'break', 'data-zone': 'break' }, h('div', { class: 'stage' }, h('div', { class: 'what' }, h('h2', {}, 'Break room'), h('span', { class: 'soft small' }, 'No memory, no model cost')),
    resting.map((a) => h('button', { key: a.id, class: 'rests', 'data-move': a.id, 'data-walks': '', onclick: open(a.id), 'aria-haspopup': 'dialog' }, picture(a.whole, a.move), h('span', {}, h('strong', {}, a.name), h('br'), h('span', { class: 'small' }, a.away || a.trade)))))));
}

// ---- board

function board() {
  // Every word has to match somewhere: name, project, what happens now, who has it, issue number.
  const words = state.find.toLowerCase().split(/\s+/).filter(Boolean), fits = (...x) => { const all = x.join(' ').toLowerCase(); return words.every((w) => all.includes(w)); };
  const sent = pic.shipped.filter((s) => pic.inSight(s) && fits(s.title, s.where)).length;
  const columns = ROOMS.map(([name, ink, wall], i) => {
    const here = pic.jobs.filter((j) => j.room === i && pic.inSight(j) && fits(j.title, j.where, j.line, j.from)).sort((a, b) => a.rank - b.rank), long = !words.length && !i && here.length > 5 && !state.all;
    return { here: here.length || (i === 3 && sent), at: h('section', { key: name, 'data-zone': name, class: 'column' + (words.length && !here.length && !(i === 3 && sent) ? ' dim' : ''), style: `background:${wall}` },
      h('h2', { style: `color:${ink}` }, name, ' ', h('span', {}, String(here.length))),
      (long ? here.slice(0, 5) : here).map((j) => {
        const on = j.working && j.on.length && pic.agent.get(j.on[0]);
        return h('button', { key: j.id, 'data-move': j.id, 'data-whole': '', class: 'card' + (on ? ' faced' : ''), style: `border-color:${j.working ? ink : 'transparent'}`, onclick: open(j.id), 'aria-haspopup': 'dialog' },
          h('strong', { class: j.ask ? 'you' : '' }, j.title), h('span', { class: 'line' + (j.working || j.ask ? '' : ' soft') }, j.still && !j.ask ? 'Stopped' : j.line),
          h('span', { class: 'foot' }, h('span', {}, j.where), h('span', { class: 'worked' }, j.worked)), on ? head(on.art) : '');
      }),
      long ? h('button', { class: 'plain', onclick: () => show({ all: true }) }, `Show ${here.length - 5} more`) : '',
      i === 3 && sent ? h('button', { class: 'plain', 'data-truck': 'board', onclick: open('sent'), 'aria-haspopup': 'dialog' }, `${sent} shipped today`) : '') };
  });
  return [words.length && columns.every((c) => !c.here) ? h('p', { class: 'missed', role: 'status' }, `No job matches \u201c${state.find.trim()}\u201d.`) : '', h('div', { class: 'board' }, columns.map((c) => c.at))];
}

// ---- the whole page

function hidden() {
  const away = pic.projects.filter((p) => p.hidden);
  return away.length ? h('p', { class: 'hidden soft' }, 'Hidden:', away.map((p) => h('button', { class: 'link', onclick: () => act({ do: 'hide', project: p.send, on: false }), 'aria-label': `Show ${p.name} again`, title: 'Show again' }, p.name))) : '';
}

function player() {
  const { sim } = pic, told = pic.log[0];
  const words = state.lost ? 'Forge does not answer. This is how it was; the page goes on by itself when Forge is back.' : state.note || (told ? `${told.who} ${told.did}` : '');
  if (!sim && !state.lost && !state.note) return '';
  return h('div', { class: 'player' + (state.lost ? ' lost' : '') }, sim ? h('strong', { class: 'mark' }, 'Simulation') : '', h('strong', {}, pic.time), h('span', { class: 'told', role: state.lost || state.note ? 'status' : null }, words),
    sim && !state.lost ? h('span', { class: 'keys' }, h('span', { class: 'pace' }, sim.speed > 1 ? `${sim.speed} minutes a second` : '1 minute a second'), h('button', { class: 'pill dark', onclick: () => act({ do: 'play', on: !sim.playing }) }, sim.playing ? 'Pause' : 'Play'),
      h('button', { class: 'pill', onclick: () => act({ do: 'speed' }) }, sim.speed === 20 ? 'Slower' : 'Faster'), h('button', { class: 'pill', onclick: () => act({ do: 'step' }) }, 'One step')) : '');
}

function whole() {
  const at = pic.agents.filter((a) => a.busy).length, asks = pic.questions.length, view = (id, name) => h('button', { 'aria-pressed': String(state.view === id), onclick: () => show({ view: id, open: null }) }, name);
  return [
    h('header', { key: 'top' }, h('strong', { class: 'name' }, 'Forge'), h('button', { class: 'link busyness', onclick: open('mac'), 'aria-haspopup': 'dialog' }, `${pic.ready ? `Getting ready: ${pic.ready[0]} of ${pic.ready[1]}` : `${at} of ${pic.agents.length} at work`}, ${pic.mac.used / 1024} of ${pic.mac.total / 1024} GB memory`),
      h('div', { class: 'views', role: 'group', 'aria-label': 'View' }, view('floor', 'Factory'), view('board', 'Board')),
      h('button', { class: 'pill stop' + (pic.running ? '' : ' light'), onclick: () => act({ do: 'switch', on: !pic.running }) }, pic.running ? 'Stop everything' : 'Start again')),
    h('main', { key: 'main', inert: state.open ? true : null }, h('div', { class: 'title' }, h('h1', {}, state.view === 'board' ? 'Board' : 'Factory floor'),
        asks ? h('button', { class: 'pill yellow', onclick: open('inbox'), 'aria-haspopup': 'dialog' }, `Answer ${many(asks, 'question')}`) : '',
        pic.running ? '' : h('span', { class: 'soft' }, 'Everything is stopped until you start it again.'),
        state.view === 'board' ? h('input', { class: 'find', type: 'search', 'aria-label': 'Search jobs', placeholder: 'Search jobs', value: state.find, oninput: (e) => show({ find: e.target.value }) }) : ''),
      player(), state.view === 'board' ? board() : floor(), hidden(),
      h('section', { class: 'log' }, h('h2', {}, 'Decided without you'),
        (pic.settled || []).filter(pic.inSight).map((s) => h('div', { key: `settled-${s.id}` }, h('span', { class: 'soft' }, s.at), h('span', {}, h('strong', {}, s.did), ' ', s.text, ' ',
          s.back.map((b) => h('button', { class: 'link', title: b.then, onclick: () => act({ do: 'answer', question: s.id, choice: b.choice }) }, `${b.text} instead`)), ' ',
          h('button', { class: 'link', onclick: () => act({ do: 'answer', question: s.id, choice: s.choice }) }, 'Fine')))),
        pic.log.filter((l) => l.who !== 'You' && !l.did.startsWith('asks you')).slice(0, 4).map((l) => h('div', {}, h('span', { class: 'soft' }, l.at), h('span', {}, h('strong', {}, l.who), ' ', l.did))))),
    windows()];
}

function windows() {
  const id = state.open;
  if (!id) return '';
  if (id === 'inbox') return inboxWindow(pic);
  if (id === 'mac') return macWindow(pic);
  if (id === 'sent' || id.startsWith('sent:')) return sentWindow(pic, id.slice(5));
  const job = pic.jobs.find((j) => j.id === id);
  if (job) return jobWindow(pic, job);
  const agent = pic.agent.get(id), project = pic.projects.find((p) => p.id === (agent && agent.role === 'manager' ? pic.projects.find((x) => x.boss === id)?.id : id));
  return id === 'you' ? personWindow(pic, pic.you) : project || agent ? personWindow(pic, project ? pic.agent.get(project.boss) : agent, project) : '';
}

let opened = null, from = null, seen = null;
export function draw(rate, fresh) {
  if (!pic) return;
  if (state.open && !['inbox', 'mac', 'you', 'sent'].includes(state.open) && !state.open.startsWith('sent:') && !pic.jobs.some((j) => j.id === state.open) && !pic.agent.has(state.open) && !pic.projects.some((p) => p.id === state.open)) {
    // An issue became a job, or the job shipped, while its window was open.
    state.open = pic.jobs.find((j) => j.was === state.open)?.id || null;
  }
  if (state.open && !opened) from = document.activeElement;
  carry(() => children(root, whole().filter(Boolean)), { picture: pic, rate, fresh: fresh || seen !== state.view });
  seen = state.view;
  document.title = pic.questions.length ? `(${pic.questions.length}) Forge` : 'Forge';
  if (state.open !== opened) {
    opened = state.open;
    const first = opened ? root.querySelector('[role=dialog] [data-first]') : from && from.isConnected ? from : null;
    if (first) first.focus({ preventScroll: true });
  }
}
document.addEventListener('keydown', (e) => {
  if (!state.open) return;
  if (e.key === 'Escape') return shut();
  if (e.key !== 'Tab') return;
  const all = [...root.querySelectorAll('[role=dialog] :is(button, textarea)')], [a, z] = [all[0], all.at(-1)];
  if (e.shiftKey ? document.activeElement === a : document.activeElement === z) { e.preventDefault(); (e.shiftKey ? z : a).focus(); }
});

// ---- staying in touch

let line = null, silent = null;
function listen() {
  line = new EventSource('/events');
  line.onmessage = (e) => {
    clearTimeout(silent); silent = null;
    const next = dress(JSON.parse(e.data)), goesOn = pic && !state.lost && pic.run === next.run;
    if (pic && pic.run !== next.run) Object.assign(state, { open: null, later: [], said: [], note: '' });
    pic = next; state.lost = false;
    draw(PACE[next.sim ? next.sim.speed : 1] || 1, !goesOn);
  };
  line.onerror = () => {
    silent ||= setTimeout(() => show({ lost: true }), 1500);
  };
}
listen();
// The browser tries again by itself, but may give up, or hang on to an attempt that leads nowhere.
setInterval(() => { if (state.lost && line.readyState !== 1) { line.close(); listen(); } }, 5000);
