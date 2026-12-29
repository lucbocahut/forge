// The windows: a job, an agent, a manager, the person, the questions, what shipped, and the computer.
import { h } from './draw.js';
import { box, head, picture } from './figures.js';
import { ROOMS, act, many, open, show, shut, state } from './app.js';

const listed = (l) => l.length > 1 ? l.slice(0, -1).join(', ') + ' and ' + l.at(-1) : l[0] || '';
const frame = (name, cls, ...inside) => h('div', { key: 'window', class: 'over' }, h('button', { class: 'shade', onclick: shut, 'aria-label': 'Close', tabindex: '-1' }), h('div', { key: name, class: 'window ' + cls, role: 'dialog', 'aria-modal': 'true', 'aria-label': name }, inside));
const close = (light) => h('button', { class: 'pill ' + (light ? 'light' : ''), 'data-first': '', onclick: shut }, 'Close');
const ask = (id) => () => show({ open: 'inbox', first: id, later: [], said: [] });
const chip = (art, name, go) => h('button', { class: 'chip', onclick: go }, art, name);
const tiles = (list) => h('div', { class: 'tiles' }, list.map((x) => h('div', {}, h('span', { class: 'soft small' }, x.what), h('strong', {}, x.text))));

export function jobWindow(pic, j) {
  const p = pic.projects.find((x) => x.id === j.project), on = [...j.on.map((id) => pic.agent.get(id)).filter(Boolean), ...(j.ask ? [pic.you] : [])], one = (art, name, id) => h('button', { onclick: open(id) }, picture(art, '', 'head'), h('span', {}, name));
  return frame(j.title, '', h('div', { class: 'inside' },
    h('nav', { 'aria-label': 'Who has this job' }, one(p.art, p.name, p.id), on.length ? h('span', { class: 'soft', 'aria-hidden': 'true' }, '\u203a') : '', on.map((a) => one(a.art, a.name, a.id))),
    h('div', { class: 'jobhead' }, box(j.art), h('div', {}, h('h2', {}, j.title), h('span', { class: 'soft' }, j.from + (j.worked && j.worked !== 'just started' ? `. Worked on for ${j.worked}` : '')))),
    j.why ? h('p', {}, j.why) : '', h('ol', {}, j.steps.map((s) => h('li', { class: s.state.toLowerCase() }, h('strong', {}, s.state), h('span', {}, s.text))))),
  j.stops && state.sure === j.id ? h('div', { key: 'sure', class: 'keys', role: 'group', 'aria-label': 'Stop this job?' }, h('p', { role: 'status' }, `It stops at once, and nothing of it goes live. ${j.issue ? 'Its issue stays open, but Forge does not start it again by itself.' : 'Forge does not start it again by itself.'}`),
    h('button', { class: 'pill', onclick: () => show({ sure: null }) }, 'Go on with it'), h('button', { class: 'pill light', onclick: () => { shut(); act({ do: 'stop', work: +j.id.slice(1) }); } }, 'Stop this job'))
  : h('div', { key: 'keys', class: 'keys' }, j.stops ? h('button', { class: 'pill quiet', onclick: () => show({ sure: j.id }) }, 'Stop this job') : '', close(!j.ask), j.ask ? h('button', { class: 'pill yellow', onclick: ask(j.ask) }, 'Answer') : ''));
}

export function personWindow(pic, a, p) {
  const me = a && a.id === 'you', job = a && pic.jobs.find((j) => j.id === a.job), line = me ? a.waits.filter((j) => j !== job) : (a ? a.queue : []).map((id) => pic.jobs.find((j) => j.id === id)).filter(Boolean), away = !me && !p && !a.busy;
  const wall = p ? '#2b2826' : me ? '#2c2718' : away || !job ? '#15191c' : ROOMS[job.room][2], ink = p ? '#d8cfc4' : me ? '#ffd27a' : away || !job ? '#acb7b9' : ROOMS[job.room][1], name = p ? p.manager || p.name : a.name;
  const now = p ? p.says : me ? (a.waits.length ? `${a.waits[0].title} needs you.` : pic.questions.length ? 'Forge needs you.' : 'Nothing needs you.') : a.now;
  const can = me ? [{ what: 'Decides', text: 'What you want, and in which order' }, { what: 'Signs in', text: 'Models and other accounts' }] : p ? p.can : a.can;
  const crew = p ? pic.agents.filter((x) => x.busy && x.role !== 'manager' && x.project === p.id) : [], stages = p && p.jobs.length ? ROOMS.map(([n, i, w], k) => h('span', { style: `background:${k ? w : '#2a3035'}` }, h('strong', { style: `color:${i}` }, String(p.jobs.filter((j) => j.room === k).length)), h('span', {}, n))) : null;
  const jobs = (list, go) => list.map((j) => chip(box(j.art), j.title, go(j)));
  const gives = me || p ? [] : a.gives.map((id) => pic.jobs.find((j) => j.id === id)).filter(Boolean);
  return frame(name, 'meet', h('div', { class: 'wall', style: `background:${wall}` },
    h('div', { class: 'who' }, h('h2', {}, name), h('div', { style: `color:${ink}` }, p ? `Manager of ${p.name}` : me ? 'The one who decides' : a.trade), h('p', {}, now)),
    h('div', { class: 'stand' }, h('div', { class: 'fig' }, picture(p ? p.art : a.art, p ? p.move : a.move), !p && !me ? h('div', { class: 'tool' }, picture(a.tool, a.swing)) : ''), job ? h('button', { class: 'theirs', onclick: open(job.id), 'aria-label': job.title }, box(job.art)) : '')),
  h('div', { class: 'inside' },
    p && p.asks.length ? h('button', { class: 'asks', onclick: ask(p.asks[0].id) }, `Answer ${many(p.asks.length, 'question')} about ${p.name}`) : '',
    stages ? p.hidden ? h('div', { class: 'stages' }, stages) : h('button', { class: 'stages', onclick: () => show({ open: null, view: 'board', find: p.name }), 'aria-label': `Show the jobs of ${p.name} on the board` }, stages) : '',
    crew.length ? h('div', {}, h('h3', {}, `Working for ${name} now`), h('div', { class: 'chips' }, crew.map((x) => chip(head(x.art), x.name, open(x.id))))) : '',
    tiles(can),
    line.length ? h('div', {}, h('h3', {}, me ? (job ? 'Also waiting for you' : 'Waiting for you') : `Next for ${name}`), h('div', { class: 'chips' }, jobs(line.slice(0, 6), (j) => open(j.id)), line.length > 6 ? h('span', { class: 'soft' }, `+ ${line.length - 6} more`) : '')) : '',
    gives.length ? h('div', {}, h('h3', {}, `Give ${name} a job`), h('div', { class: 'chips' }, jobs(gives, (j) => () => { shut(); act({ do: 'give', work: +j.id.slice(1), agent: a.send }); }))) : ''),
  h('div', { class: 'keys' }, p ? h('p', { class: 'soft small' }, p.hidden ? `${p.name} is hidden. Its work goes on, and its questions still reach you.` : `Hide only takes ${p.name} out of sight. Its work goes on, and its questions still reach you.`) : '',
    p ? h('button', { class: 'pill quiet', onclick: () => act({ do: 'switch', project: p.send, on: p.state !== 'on' }) }, `${p.state === 'on' ? 'Stop' : 'Start'} ${p.name}`) : '', p ? h('button', { class: 'pill quiet', onclick: () => { shut(); act({ do: 'hide', project: p.send, on: !p.hidden }); } }, p.hidden ? 'Show' : 'Hide') : '', close(!me || !pic.questions.length),
    me && pic.questions.length ? h('button', { class: 'pill yellow', onclick: ask(null) }, `Answer ${many(pic.questions.length, 'question')}`) : ''));
}

// One question at a time, by project, always with answers to pick. An answer goes to the engine; the next question comes at once.
export function inboxWindow(pic) {
  const { said, later, draft } = state, gone = new Set(said.filter((s) => !s.failed).map((s) => s.id)), left = pic.questions.filter((q) => !gone.has(q.id)), here = left.filter((q) => !later.includes(q.id)), now = here.find((q) => q.id === state.first) || here[0];
  const spots = [null, ...pic.projects.map((p) => p.id)], order = (q) => spots.indexOf(q.project);
  const after = (q) => (here.filter((x) => x !== q && x.project === q.project)[0] || here.filter((x) => x !== q).sort((x, y) => order(x) - order(y))[0] || {}).id;
  if (now) state.first = now.id;          // the question stays in place when others come
  const job = now && pic.jobs.find((j) => j.id === now.job);
  const reply = (choice, text) => async () => {
    const mine = { id: now.id, project: now.project, then: text ? `${now.from} reads your answer${job ? ` about ${job.title}` : ''} and decides what happens next` : now.options[choice].then || `You chose: ${now.options[choice].text}` };
    show({ first: after(now), said: [...said.filter((s) => s.id !== now.id), mine], draft: { ...draft, [now.id]: '' } });
    const result = await act({ do: 'answer', question: now.id, ...(text ? { text } : { choice }) });
    if (result === undefined) { mine.failed = true; show({ draft: { ...state.draft, [mine.id]: text || '' } }); } else if (result !== 'taken') { mine.then = 'One question had already been closed, so your answer changed nothing'; show({}); }
  };
  const groups = spots.map((id) => ({ id, name: id ? pic.projects.find((p) => p.id === id).name : 'Forge itself', n: left.filter((q) => q.project === id).length, any: pic.questions.some((q) => q.project === id) || said.some((s) => s.project === id) })).filter((g) => g.any);
  const text = now ? (draft[now.id] || '').trim() : '', picks = now ? now.options.map((o, k) => ({ ...o, k })).sort((a, b) => (a.k === now.advice) - (b.k === now.advice)) : [];
  return frame('Questions for you', 'inbox',
    h('div', { class: 'groups' }, groups.map((g) => h('button', { class: 'tab' + (now && now.project === g.id ? ' here' : g.n ? '' : ' soft'), onclick: () => { const q = left.find((x) => x.project === g.id); if (q) show({ first: q.id, later: later.filter((x) => x !== q.id) }); } }, g.name, ' ', h('span', {}, g.n ? String(g.n) : '\u2713')))),
    now ? h('div', { key: 'q' + now.id, class: 'inside', 'aria-live': 'polite' }, h('span', { class: 'soft' }, `${now.from} asks${job ? `, for ${job.title}` : ''}`), h('h2', {}, now.text), now.why ? h('p', {}, now.why) : '', now.quiet ? h('p', { class: 'soft' }, h('strong', {}, 'Without an answer: '), now.quiet) : '',
      state.said.some((s) => s.failed && s.id === now.id) ? h('p', { role: 'alert' }, 'Forge did not hear your answer. Please try again.') : '',
      now.own ? h('label', {}, `Or tell ${now.from} in your own words`, h('textarea', { rows: '3', maxlength: '4000', value: draft[now.id] || '', oninput: (e) => show({ draft: { ...state.draft, [now.id]: e.target.value } }), onkeydown: (e) => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && text) reply(null, text)(); } })) : '')
      : h('div', { key: 'end', class: 'inside', 'aria-live': 'polite' }, h('h2', {}, left.length ? 'The rest can wait' : 'Nothing else needs you'), left.length ? h('p', {}, `${left.length > 1 ? `${left.length} questions stay` : 'One question stays'} here until you are ready.`) : '',
        h('ul', {}, [...new Set(said.filter((s) => !s.failed).map((s) => s.then))].map((s) => h('li', {}, s)))),
    h('div', { class: 'keys' }, now ? [h('button', { key: 'later', class: 'pill none', 'data-first': '', onclick: () => show({ first: after(now), later: [...later, now.id] }) }, 'Later'),
      text ? h('button', { key: 'send', class: 'pill light', onclick: reply(null, text) }, `Send to ${now.from}`) : picks.map((o) => h('button', { key: `${now.id}-${o.k}`, class: 'pill' + (o.k === now.advice ? ' light' : ''), onclick: reply(o.k) }, o.text))] : close(true)));
}

export function sentWindow(pic, project) {
  const list = pic.shipped.filter((s) => project ? s.project === project : pic.inSight(s));
  return frame('Shipped today', '', h('div', { class: 'inside' }, h('div', {}, h('h2', {}, 'Shipped today'), h('span', { class: 'soft' }, project ? pic.projects.find((p) => p.id === project).name : 'All projects')),
    list.length ? list.map((s) => h('div', { class: 'sent' }, box(s.art), h('span', {}, h('strong', {}, s.title), h('br'), h('span', { class: 'soft small' }, project ? s.at : `${s.where}, ${s.at}`)))) : h('p', {}, 'Nothing yet.')), h('div', { class: 'keys' }, close(true)));
}

export function macWindow(pic) {
  const m = pic.mac, gb = (n) => Math.round(n / 102.4) / 10, rows = pic.agents.filter((a) => a.booked).sort((a, b) => b.memory - a.memory), most = Math.max(1, ...rows.map((a) => a.memory));
  const free = m.total - m.used, ink = (a) => a.on ? ROOMS[a.on.room][1] : '#acb7b9', what = (a) => a.on ? a.on.title : { manage: 'Plans the work', scan: 'Reads the logs', check: 'Tests the main version', ready: 'Gets packages ready' }[a.task] || 'Finishing';
  const says = !pic.running && !rows.length ? 'Everything is stopped, so all memory is free.' : [gb(m.free) + ' GB is free for agents' + (m.forXcode ? `, and ${gb(m.forXcode)} GB for Xcode` : '') + '.', m.fits.length ? `There is room for ${listed(m.fits.slice(0, 4))}.` : 'New work starts when somebody is done.'].join(' ');
  return frame(m.name, 'mac', h('div', { class: 'inside' }, h('div', {}, h('h2', {}, m.name), h('p', {}, says)),
    h('div', {}, h('div', { class: 'row' }, h('strong', {}, 'Memory'), h('span', {}, `${gb(m.used)} of ${gb(m.total)} GB`)), h('div', { class: 'parts', 'aria-hidden': 'true' }, rows.map((a) => h('span', { key: a.id, style: `flex:${gb(a.memory)} 1 0;background:${ink(a)}` })), free > 0 ? h('span', { key: 'free', style: `flex:${gb(free)} 1 0;background:#263035` }) : ''),
      h('div', { class: 'uses' }, rows.map((a) => h('button', { key: a.id, class: 'use', onclick: open(a.id) }, head(a.art), h('span', { class: 'cutoff' }, h('strong', {}, a.name), ' ', h('span', { class: 'soft' }, (a.xcode ? 'Xcode, for ' : '') + what(a))),
        h('span', { class: 'gauge', 'aria-hidden': 'true' }, h('span', { style: `width:${Math.round(a.memory / most * 100)}%;background:${ink(a)}` })), h('span', { class: 'number' }, `${gb(a.memory)} GB`)))),
      m.kept ? h('p', { class: 'soft' }, `Another ${gb(m.kept)} GB is always kept for the Mac itself and your own programs. Resting agents use nothing.`) : ''),
    h('div', { class: 'tiles' }, m.tiles.map((x) => h('div', {}, h('div', { class: 'row' }, h('strong', {}, x.name), h('span', {}, x.state)), x.full == null ? '' : h('div', { class: 'bar', 'aria-hidden': 'true' }, h('div', { style: `width:${Math.round(x.full * 100)}%` })), h('span', { class: 'soft small' }, x.note))))),
  h('div', { class: 'keys' }, close(true)));
}
