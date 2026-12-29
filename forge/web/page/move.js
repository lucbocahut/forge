// Movement follows what happened: remember where everything stood, let the page change, and carry it from the old place to the new one.
const MANY = 14;       // when more than this changes at once, everything is simply in its new place

export function mover(root, air) {
  const flights = new Map(), calm = matchMedia('(prefers-reduced-motion: reduce)');
  const rect = (el, o = root.getBoundingClientRect()) => { const r = el.getBoundingClientRect(); return { left: r.left - o.left, top: r.top - o.top, width: r.width, height: r.height }; };

  function look() {
    const seen = new Map(), o = root.getBoundingClientRect();
    root.querySelectorAll('main [data-move]').forEach((el) => {
      const zone = el.closest('[data-zone]'), land = el.closest('[data-land]'), pic = el.querySelector('svg') || el, at = rect(pic, o), home = zone && rect(zone, o), ground = land && rect(land, o);
      seen.set(el.dataset.move, { el, pic, whole: 'whole' in el.dataset, walks: 'walks' in el.dataset, zone: zone && zone.dataset.zone, land: land && land.dataset.land, at, box: rect(el, o),
        x: at.left - (home ? home.left : 0), y: at.top - (home ? home.top : 0), level: ground ? at.top - ground.top : 0 });
    });
    return seen;
  }
  const hide = (el, on) => el.toggleAttribute('data-away', on);
  function land(id) {
    const f = flights.get(id);
    if (!f) return;
    flights.delete(id); f.stop(); hide(f.el, false);
  }
  function put(at, pic, inside = air, cls = 'flying') {
    const d = document.createElement('div');
    d.className = cls; d.setAttribute('aria-hidden', 'true');
    d.style.left = at.left + 'px'; d.style.top = at.top + 'px'; d.style.width = at.width + 'px';
    pic.removeAttribute('data-away'); pic.removeAttribute('data-move'); pic.removeAttribute('id');
    d.append(pic); inside.append(d);
    return d;
  }

  // A box is lifted a little on its way; an agent walks straight.
  function fly(id, copy, a, b, el, walks, far, rate) {
    const dx = b.left - a.left, dy = b.top - a.top, size = b.width / (a.width || 1), way = Math.hypot(dx, dy), lift = walks || !far ? 0 : Math.min(46, way * .12), d = put(a, copy);
    if (walks) copy.setAttribute('class', 'busy');
    if (copy.tagName === 'BUTTON') { d.style.height = a.height + 'px'; copy.tabIndex = -1; }
    const trip = d.animate([{ transform: 'translate(0,0) scale(1)' }, { transform: `translate(${dx / 2}px,${dy / 2 - lift}px) scale(${(1 + size) / 2})` }, { transform: `translate(${dx}px,${dy}px) scale(${size})` }],
      { duration: (far ? Math.max(700, Math.min(1500, 500 + way * 1.2)) : 550) / rate, easing: walks ? 'linear' : 'ease-in-out', fill: 'forwards' });
    hide(el, true);
    const f = { el, where: () => rect(d), stop: () => { trip.cancel(); d.remove(); } };
    flights.set(id, f);
    trip.onfinish = () => {
      if (flights.get(id) !== f) return;
      land(id);
      if (far && !walks) (f.el.querySelector('svg') || f.el).animate([{ transform: 'scale(1.14)' }, { transform: 'scale(1)' }], { duration: 220, easing: 'ease-out' });
    };
  }

  // Agents never fly: they turn around and walk into the background, behind the others, and come forward again where they are needed.
  function walk(id, a, b, rate) {
    const room = (o) => root.querySelector(`main [data-zone="${o.zone}"] > .stage`) || air;
    const inside = (o, pic) => { const to = room(o), g = rect(to); pic.setAttribute('class', 'busy'); return put({ left: o.at.left - g.left, top: o.at.top - g.top, width: o.at.width }, pic, to, 'walking'); };
    const out = inside(a, a.pic.cloneNode(true)), into = inside(b, b.pic.cloneNode(true)), t1 = 1300 / rate, t2 = 900 / rate;
    // Seen from behind there is no face, and nothing in the hands.
    out.querySelectorAll('path').forEach((p, k) => { if (k > 4) p.animate([{ opacity: 1 }, { opacity: 1, offset: .14 }, { opacity: 0, offset: .14 }, { opacity: 0 }], { duration: t1, fill: 'forwards' }); });
    out.animate([{ transform: 'scale(1, 1)', opacity: 1 }, { transform: 'scale(.06, 1)', opacity: 1, offset: .14 }, { transform: 'scale(1, 1)', opacity: 1, offset: .28 }, { transform: 'scale(.62, .62)', opacity: .9, offset: .68 }, { transform: 'scale(.3, .3)', opacity: 0 }], { duration: t1, fill: 'forwards' });
    const last = into.animate([{ transform: 'scale(.3, .3)', opacity: 0 }, { transform: 'scale(.62, .62)', opacity: .9, offset: .4 }, { transform: 'scale(1, 1)', opacity: 1 }], { delay: t1 * .75, duration: t2, fill: 'both' });
    hide(b.el, true);
    const f = { el: b.el, stop: () => { out.remove(); into.remove(); } };
    flights.set(id, f);
    last.onfinish = () => { if (flights.get(id) === f) land(id); };
  }

  // Shipped work goes into its truck, and the truck drives off and comes back empty.
  function ship(a, project, rate) {
    const truck = root.querySelector(`main [data-truck="${project}3"], main [data-truck="board"]`);
    if (!truck) return;
    const g = rect(truck), dx = g.left - a.at.left + 8, dy = g.top - a.at.top + 4, d = put(a.at, a.pic.cloneNode(true));
    d.animate([{ transform: 'none' }, { transform: `translate(${dx * .7}px,${dy - 14}px)`, offset: .6 }, { transform: `translate(${dx}px,${dy}px) scale(.7)` }], { duration: 800 / rate, easing: 'ease-in-out', fill: 'forwards' }).onfinish = () => d.remove();
    if (truck.dataset.truck !== 'board' && !truck.getAnimations().length) truck.animate([{ transform: 'none' }, { transform: 'translateX(110px)', offset: .5, easing: 'step-end' }, { transform: 'translateX(110px)', offset: .6, easing: 'ease-out' }, { transform: 'none' }], { delay: 850 / rate, duration: 1900 / rate, easing: 'ease-in' });
  }
  function drop(a, rate) {
    const d = put(a.at, a.pic.cloneNode(true));
    d.animate([{ transform: 'scale(1)', opacity: 1 }, { transform: 'scale(0)', opacity: 0 }], { duration: 500 / rate, easing: 'ease-in', fill: 'forwards' }).onfinish = () => d.remove();
  }

  // `change` draws the page. With a rate, what differs moves. Without one, what is on its way goes on, unless everything is `fresh`.
  return function carry(change, { picture, rate, fresh }) {
    if (fresh || calm.matches || document.hidden) {
      [...flights.keys()].forEach(land);
      air.replaceChildren();
      return change();
    }
    if (!rate) {
      change();
      flights.forEach((f, id) => { const el = root.querySelector(`main [data-move="${id}"]`); if (el) { f.el = el; hide(el, true); } else land(id); });
      return;
    }
    const was = look();
    flights.forEach((f, id) => { const a = was.get(id); if (a && f.where) a.now = f.where(); });
    change();
    const now = look(), jobs = new Map(picture.jobs.map((j) => [j.id, j])), sent = new Map(picture.shipped.map((s) => [s.id, s])), from = new Set();
    const before = (id) => { const j = jobs.get(id), old = j && !was.has(id) && j.was; if (old && was.has(old) && !from.has(old)) { from.add(old); return was.get(old); } return was.get(id); };
    const pairs = [...now].map(([id, b]) => [id, before(id), b]), far = (a, b) => a.zone !== b.zone, moved = (a, b) => far(a, b) || Math.abs(a.x - b.x) + Math.abs(a.y - b.y) >= 3;
    if (pairs.filter(([, a, b]) => !a || far(a, b)).length > MANY) { [...flights.keys()].forEach(land); return; }
    for (const id of [...flights.keys()]) if (!now.has(id)) land(id);
    for (const [id, a, b] of pairs) {
      const f = flights.get(id);
      if (!a) { b.pic.animate([{ transform: 'scale(0)' }, { transform: 'scale(1.12)' }, { transform: 'scale(1)' }], { duration: 450 / rate, easing: 'ease-out' }); continue; }
      if (!moved(a, b)) { if (f) { f.el = b.el; hide(b.el, true); } continue; }
      if (f) land(id);
      if (b.walks && far(a, b) && a.land && b.land && !(a.land === b.land && Math.abs(a.level - b.level) < 4)) { walk(id, a, b, rate); continue; }
      const whole = a.whole && b.whole;
      fly(id, (whole ? a.el : a.pic).cloneNode(true), a.now || (whole ? a.box : a.at), whole ? b.box : b.at, b.el, b.walks, far(a, b), rate);
    }
    for (const [id, a] of was) {
      if (now.has(id) || a.walks || from.has(id) || jobs.has(id)) continue;
      if (sent.has(id)) ship(a, sent.get(id).project, rate); else drop(a, rate);
    }
  };
}
