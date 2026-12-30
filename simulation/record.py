"""Records what the real engine did in one scenario, one change at a time, so that a screen can play it back.

    python3 -m simulation.record --scenario NAME --seed N --out FILE

The recorder only looks at the engine's store after each of its transactions. It changes nothing and slows nothing down in
the engine itself. `events` applied to `start` with `apply` give exactly what the store holds at that moment.
"""
import argparse
import json

from forge.engine import Engine

from .scenarios import ALL, play

# What is written down, in the order of writing. These triggers live beside the store, not in it.
WATCH = '''
CREATE TEMP TABLE seen (n INTEGER PRIMARY KEY, kind TEXT, id INTEGER);
CREATE TEMP TRIGGER t1 AFTER INSERT ON main.work BEGIN INSERT INTO seen (kind, id) VALUES ('work_added', NEW.id); END;
CREATE TEMP TRIGGER t2 AFTER UPDATE OF head ON main.work BEGIN INSERT INTO seen (kind, id) VALUES ('commit', NEW.id); END;
CREATE TEMP TRIGGER t3 AFTER UPDATE OF merged ON main.work BEGIN INSERT INTO seen (kind, id) VALUES ('merged', NEW.id); END;
CREATE TEMP TRIGGER t4 AFTER UPDATE OF dropped ON main.work BEGIN INSERT INTO seen (kind, id) VALUES ('work_dropped', NEW.id); END;
CREATE TEMP TRIGGER t5 AFTER INSERT ON main.session BEGIN INSERT INTO seen (kind, id) VALUES ('session_started', NEW.id); END;
CREATE TEMP TRIGGER t6 AFTER UPDATE OF ended_at ON main.session BEGIN INSERT INTO seen (kind, id) VALUES ('session_ended', NEW.id); END;
CREATE TEMP TRIGGER t7 AFTER INSERT ON main.verdict WHEN NEW.name <> 'test' BEGIN INSERT INTO seen (kind, id) VALUES ('check', NEW.session); END;
CREATE TEMP TRIGGER tf AFTER DELETE ON main.verdict BEGIN INSERT INTO seen (kind, id) VALUES ('check_overruled', OLD.session); END;
CREATE TEMP TRIGGER t8 AFTER INSERT ON main.trial BEGIN INSERT INTO seen (kind, id) VALUES ('check', NEW.session); END;
CREATE TEMP TRIGGER t9 AFTER INSERT ON main.release BEGIN INSERT INTO seen (kind, id) VALUES ('release_started', NEW.id); END;
CREATE TEMP TRIGGER ta AFTER UPDATE OF state ON main.release BEGIN INSERT INTO seen (kind, id)
  VALUES (CASE WHEN NEW.state = 'failed' THEN 'release_failed' WHEN NEW.kind = 'back' THEN 'release_restored' ELSE 'release_succeeded' END, NEW.id); END;
CREATE TEMP TRIGGER tb AFTER INSERT ON main.question BEGIN INSERT INTO seen (kind, id) VALUES ('question_asked', NEW.id); END;
CREATE TEMP TRIGGER tc AFTER UPDATE OF how ON main.question BEGIN INSERT INTO seen (kind, id) VALUES ('question_answered', NEW.id); END;
CREATE TEMP TRIGGER td AFTER UPDATE OF state ON main.model BEGIN INSERT INTO seen (kind) VALUES ('agents'); END;
CREATE TEMP TRIGGER te AFTER UPDATE OF up ON main.machine WHEN NEW.up <> OLD.up BEGIN INSERT INTO seen (kind) VALUES ('agents'); END;
'''


def queued(task, what, about):
    return f'{task}:{what}:{about}'


def picture(db, minute):
    """Everything a screen needs, as the store has it now."""
    at = lambda t: None if t is None else minute(t)
    turns = {}
    if db.setting('mode') == 'running':
        engine = Engine(db)
        engine.look()
        for order, task, p, w, about, _, agents, _ in engine.turns():
            turns[queued(task, w['id'] if w else p['name'], about)] = {'task': task, 'project': p['name'], 'work': w['id'] if w else None, 'about': about,
                                                                       'agent': agents[0]['id'] if agents else None, 'order': list(order[:3]) if w is None else list(order[:3]) + [minute(order[3]), w['id']]}
    return {
        'work': {w['id']: {**dict(w), 'checks': json.loads(w['checks'])} for w in db.all('''SELECT w.id, p.name AS project, w.title, w.urgent, w.repairs, w.checks, w.after, w.head, g.stage
            FROM work w JOIN project p ON p.id = w.project JOIN stage g ON g.work = w.id''')},
        'sessions': {s['id']: {**dict(s), 'started': at(s['started']), 'ended': at(s['ended'])} for s in db.all('''SELECT s.id, s.agent, p.name AS project, s.work, s.task, s.about, s.head,
            s.started_at AS started, s.ended_at AS ended, s.ending AS outcome FROM session s JOIN project p ON p.id = s.project''')},
        'checks': {r['session']: dict(r) for r in db.all('''SELECT v.session, v.work, v.head, v.name, v.passed FROM verdict v WHERE v.name <> 'test'
            UNION ALL SELECT t.session, s.work, t.head, 'test', t.result = 'passed' FROM trial t JOIN session s ON s.id = t.session''')},
        'releases': {r['id']: {**dict(r), 'started': at(r['started']), 'ended': at(r['ended'])} for r in db.all('''SELECT r.id, p.name AS project, r.kind, r.target, r.state, r.started_at AS started,
            r.ended_at AS ended FROM release r JOIN project p ON p.id = r.project''')},
        'questions': {q['id']: {**dict(q), 'options': json.loads(q['options'])} for q in db.all('''SELECT q.id, p.name AS project, q.kind, q.text, q.why, q.options, q.advice, q.quiet, q.rings
            FROM question q LEFT JOIN project p ON p.id = q.project WHERE q.ended_at IS NULL''')},
        'queue': turns,
        'away': sorted(a[0] for a in db.all('''SELECT a.id FROM agent a LEFT JOIN machine m ON m.id = a.machine LEFT JOIN model o ON o.name = a.model
            WHERE m.up = 0 OR (o.name IS NOT NULL AND o.state <> 'ok' AND (o.state <> 'limit' OR o.until > ?))''', db.setting('time', 0))),
    }


def apply(state, event):
    """Changes the picture by one event. A screen does the same."""
    e = {k: v for k, v in event.items() if k not in ('n', 'at', 'kind')}
    kind, work = event['kind'], state['work'].get(event.get('work'))
    if kind == 'work_added':
        state['work'][e['work']] = {'id': e['work'], **{k: e[k] for k in ('project', 'title', 'urgent', 'repairs', 'checks', 'after')}, 'head': None, 'stage': 'waiting'}
    elif kind == 'work_dropped':
        work['stage'] = 'dropped'
        for w in state['work'].values():
            if w['after'] == work['id']:
                w['after'] = None if w['stage'] not in ('dropped', 'shipped') else w['after']
    elif kind == 'commit':
        work.update(head=e['head'], checks=e['checks'])
    elif kind == 'stage':
        work['stage'] = e['stage']
    elif kind == 'session_queued':
        state['queue'][queued(e['task'], e['work'] or e['project'], e['about'])] = {k: e[k] for k in ('task', 'project', 'work', 'about', 'agent', 'order')}
    elif kind == 'session_unqueued':
        state['queue'].pop(queued(e['task'], e['work'] or e['project'], e['about']))
    elif kind == 'session_started':
        state['queue'].pop(queued(e['task'], e['work'] or e['project'], e['about']), None)
        state['sessions'][e['session']] = {'id': e['session'], **{k: e[k] for k in ('agent', 'project', 'work', 'task', 'about', 'head')}, 'started': event['at'], 'ended': None, 'outcome': None}
    elif kind == 'session_ended':
        state['sessions'][e['session']].update(ended=event['at'], outcome=e['outcome'])
    elif kind == 'check':
        state['checks'][e['session']] = {k: e[k] for k in ('session', 'work', 'head', 'name', 'passed')}
    elif kind == 'check_overruled':
        state['checks'].pop(e['session'])
    elif kind == 'release_started':
        state['releases'][e['release']] = {'id': e['release'], 'project': e['project'], 'kind': e['release_kind'], 'target': e['target'], 'state': 'running', 'started': event['at'], 'ended': None}
    elif kind in ('release_succeeded', 'release_restored', 'release_failed'):
        state['releases'][e['release']].update(state='failed' if kind == 'release_failed' else 'succeeded', ended=event['at'])
    elif kind == 'question_asked':
        state['questions'][e['question']] = {'id': e['question'], 'kind': e['question_kind'], **{k: e[k] for k in ('project', 'text', 'why', 'options', 'advice', 'quiet', 'rings')}}
    elif kind == 'question_answered':
        state['questions'].pop(e['question'])
    elif kind == 'agent_away':
        state['away'] = sorted(state['away'] + [e['agent']])
    elif kind == 'agent_back':
        state['away'].remove(e['agent'])


class Recorder:
    """Called by the world after each call to the engine."""

    def __init__(self, start=0, until=None, keep=()):
        self.start_at, self.until, self.keep = start, until, set(keep)
        self.start, self.now, self.events, self.kept, self.calls = None, None, [], [], 0

    def __call__(self, w):
        db = w.db
        minute = lambda t: round((t - w.start_at) / 60, 2)
        at = minute(db.setting('time', w.start_at))
        if at < self.start_at or (self.until is not None and at > self.until):
            return
        if self.start is None:
            db.db.executescript(WATCH)
            self.now = picture(db, minute)
            self.start = json.loads(json.dumps({'at': at, 'projects': [dict(p) for p in db.all('SELECT id, name, rank, ship FROM project ORDER BY rank')],
                                                'agents': [dict(a) for a in db.all('SELECT a.id, a.name, a.role, a.model, m.name AS machine, a.memory_mb AS memory FROM agent a LEFT JOIN machine m ON m.id = a.machine ORDER BY a.id')],
                                                'machines': [{**dict(m), 'offers': json.loads(m['offers'])} for m in db.all('SELECT m.id, m.name, r.size_mb AS memory, m.processors, m.offers FROM machine m JOIN room r ON r.machine = m.id')], **self.now}))
            return
        seen = db.all('SELECT kind, id FROM temp.seen ORDER BY n')
        self.calls += 1
        new = picture(db, minute)
        if not seen and new == self.now:
            return
        db.db.execute('DELETE FROM temp.seen')
        state, before = self.now, len(self.events)

        def add(kind, **about):
            event = {'n': len(self.events) + 1, 'at': at, 'kind': kind, **about}
            self.events.append(event)
            apply(state, event)

        def agents():
            for a in new['away']:
                if a not in state['away']:
                    add('agent_away', agent=a)
            for a in list(state['away']):
                if a not in new['away']:
                    add('agent_back', agent=a)
        for kind, i in seen:
            if kind == 'agents':
                agents()
            elif kind == 'work_added':
                add(kind, work=i, **{k: new['work'][i][k] for k in ('project', 'title', 'urgent', 'repairs', 'checks', 'after')})
            elif kind == 'commit':
                add(kind, work=i, head=new['work'][i]['head'], checks=new['work'][i]['checks'])
            elif kind in ('merged', 'work_dropped'):
                add(kind, work=i, **({'why': db.value('SELECT dropped FROM work WHERE id = ?', i)} if kind == 'work_dropped' else {}))
            elif kind == 'session_started':
                add(kind, session=i, **{k: new['sessions'][i][k] for k in ('agent', 'project', 'work', 'task', 'about', 'head')})
            elif kind == 'session_ended':
                add(kind, session=i, agent=new['sessions'][i]['agent'], work=new['sessions'][i]['work'], outcome=new['sessions'][i]['outcome'])
            elif kind == 'check':
                add(kind, **new['checks'][i])
            elif kind == 'check_overruled':
                add(kind, session=i, work=new['sessions'][i]['work'])
            elif kind == 'release_started':
                r = new['releases'][i]
                add(kind, release=i, project=r['project'], release_kind=r['kind'], target=r['target'], works=[x[0] for x in db.all('SELECT work FROM shipped_in WHERE release = ? ORDER BY work', i)])
            elif kind.startswith('release_'):
                add(kind, release=i, project=new['releases'][i]['project'])
            elif kind == 'question_asked':
                q = db.row('SELECT q.*, p.name AS name FROM question q LEFT JOIN project p ON p.id = q.project WHERE q.id = ?', i)
                add(kind, question=i, project=q['name'], question_kind=q['kind'], text=q['text'], why=q['why'], options=json.loads(q['options']), advice=q['advice'], quiet=q['quiet'], rings=q['rings'])
            elif kind == 'question_answered':
                q = db.row('SELECT how, choice, said FROM question WHERE id = ?', i)
                add(kind, question=i, by='person' if q['how'] in ('answered', 'text') else q['how'], choice=q['choice'], text=q['said'])
        agents()
        for i, w_ in new['work'].items():
            if state['work'][i]['stage'] != w_['stage']:
                add('stage', work=i, stage=w_['stage'])
        for key, turn in list(state['queue'].items()):
            if key not in new['queue']:
                add('session_unqueued', task=turn['task'], project=turn['project'], work=turn['work'], about=turn['about'])
        for key, turn in new['queue'].items():
            if state['queue'].get(key) != turn:
                add('session_queued', **turn)
        if any(before < n <= len(self.events) for n in self.keep) or not self.keep:
            self.kept.append((len(self.events), json.loads(json.dumps(new))))
            del self.kept[:-1 if not self.keep else -400]

    def file(self):
        return {'start': self.start, 'events': self.events}


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--scenario', required=True, help='the whole name, or the beginning of it')
    parser.add_argument('--seed', type=int, default=0)
    parser.add_argument('--out', required=True)
    parser.add_argument('--start', type=float, default=0, help='begin at this minute')
    parser.add_argument('--until', type=float, help='end at this minute')
    args = parser.parse_args()
    found = [i for i, s in enumerate(ALL) if s[0].startswith(args.scenario)]
    if not found:
        parser.error('no such scenario; there are: ' + '; '.join(s[0] for s in ALL))
    recorder = Recorder(args.start, args.until)
    _, bad = play(found[0], args.seed, recorder=recorder)
    with open(args.out, 'w') as out:
        json.dump({'scenario': ALL[found[0]][0], 'seed': args.seed, **recorder.file()}, out, indent=1)
    print(f'{len(recorder.events)} events in {args.out}' + (f'; complaints: {bad}' if bad else ''))
    return bool(bad)


if __name__ == '__main__':
    raise SystemExit(main())
