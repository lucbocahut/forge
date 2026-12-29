"""What the world tells the engine. Each report may come late, twice or in the wrong order.

`report` answers 'taken', 'known' (nothing new) or 'gone' (too late to matter); the sender may forget it after any of these.
"""
import json
import sqlite3

BAD = (KeyError, TypeError, ValueError, IndexError, AttributeError, sqlite3.IntegrityError)
FLOOD = 5


def need(true, why='not a usable answer'):
    if not true:
        raise ValueError(why)


def words(value, limit=4000):
    need(isinstance(value, str) and value.strip() and len(value) <= limit)
    return value


class Reports:
    def report(self, now, fact):
        with self.db.together():
            self.tick(now)
            return getattr(self, 'on_' + fact['kind'])(fact)

    def project(self, name):
        return self.db.row('SELECT * FROM project WHERE name = ?', name)

    # ---- machines, containers, models

    def on_machine(self, f):
        """What one machine says about itself: everything that runs there, and which of it moved since its last report."""
        db, m = self.db, self.db.row('SELECT * FROM machine WHERE name = ?', f['name'])
        if f['version'] <= m['version']:
            return 'known'
        up = int(f['up'])
        db.write('UPDATE machine SET heard_at = ?, version = ?, boot = ?, up = ?, down_at = ?, disk = ? WHERE id = ?', self.t, f['version'], f.get('boot', m['boot']), up,
                 None if up else m['down_at'] if m['down_at'] is not None else self.t, f.get('disk', m['disk']), m['id'])
        if 'offers' in f:                  # what was proven to work there now
            db.write('UPDATE machine SET offers = ? WHERE id = ?', json.dumps(f['offers']), m['id'])
        here = db.all('SELECT * FROM session WHERE machine = ? AND released_at IS NULL', m['id'])
        if not up:
            return 'taken'                 # the next step ends what ran there
        running, moved = set(f['running']), set(f['moved'])
        for s in here:
            if s['fence'] in running:
                db.write('UPDATE session SET seen = max(coalesce(seen, 0), ?), progress_at = ? WHERE id = ?', f['version'], self.t if s['fence'] in moved else s['progress_at'], s['id'])
            elif s['seen'] is not None and s['seen'] < f['version']:
                self.gone(s, 'away' if f.get('boot', m['boot']) != m['boot'] else 'lost')
        return 'taken'

    def on_seen(self, f):
        """One container began, at this version of its machine's reports."""
        n = self.db.write('UPDATE session SET seen = ?, progress_at = ? WHERE fence = ? AND ended_at IS NULL AND seen IS NULL', f['version'], self.t, f['fence']).rowcount
        return 'taken' if n else 'known'

    def on_gone(self, f):
        """One container is proven gone, or never was."""
        s = self.db.row('SELECT * FROM session WHERE fence = ?', f['fence'])
        if not s or s['released_at'] is not None:
            return 'known'
        self.gone(s, 'lost')
        return 'taken'

    def gone(self, s, ending):
        if s['ended_at'] is None:
            if not self.rule('gone'):
                return
            self.end(s, ending)
        self.db.write('UPDATE session SET released_at = ? WHERE id = ?', self.t, s['id'])

    def on_model(self, f):
        m = self.db.row('SELECT * FROM model WHERE name = ?', f['name'])
        if f['version'] <= m['version']:
            return 'known'
        self.db.write('UPDATE model SET version = ?, state = ?, until = ?, since = CASE WHEN state = ? THEN since ELSE ? END WHERE name = ?', f['version'], f['state'],
                      self.t + max(60, f['seconds']) if f['state'] == 'limit' else None, f['state'], self.t, f['name'])
        return 'taken'

    # ---- results

    def on_done(self, f):
        """The result of one session. Only the session that still has the job can hand one in."""
        s = self.db.row('SELECT * FROM session WHERE fence = ?', f['fence'])
        used = f.get('used')
        if s and used and s['tokens_out'] is None:         # spent is spent, also when the result comes too late
            self.db.write('UPDATE session SET model = ?, tokens_in = ?, tokens_cached = ?, tokens_out = ? WHERE id = ?', used.get('model', s['model']), used['in'], used.get('cached', 0), used['out'], s['id'])
        if not s or s['ended_at'] is not None:
            return 'known' if s and s['ending'] == 'done' else 'gone'
        if f.get('away'):                  # the model refused: nobody's failure
            self.end(s, 'away')
            return 'taken'
        try:
            with self.db.attempt():
                getattr(self, 'done_' + s['task'])(s, f['result'])
                self.end(s, 'done')
        except BAD as error:
            self.end(s, 'failed')
            self.note(f'An answer could not be used: {str(error)[:200]}', s['project'], s['work'])
        return 'taken'

    def done_build(self, s, result):
        head = words(result['head'], 100)
        need(not self.db.value("SELECT 1 FROM trial WHERE head = ?", head), 'this commit was handed in before')
        self.db.write('UPDATE work SET head = ? WHERE id = ?', head, s['work'])
        self.db.write('UPDATE session SET made = ? WHERE id = ?', head, s['id'])
        for name in result.get('checks', []):        # files that need one more check
            checks = json.loads(self.db.value('SELECT checks FROM work WHERE id = ?', s['work']))
            if name not in checks:
                self.db.write('UPDATE work SET checks = ? WHERE id = ?', json.dumps(checks + [words(name, 40)]), s['work'])

    def done_check(self, s, result):
        if s['about'] == 'test':
            self.db.add('trial', session=s['id'], project=s['project'], head=s['head'], tip=s['tip'], result=result['result'])
        else:
            need(result['passed'] is True or result['passed'] is False, 'no clear verdict')
            self.db.add('verdict', work=s['work'], head=s['head'], name=s['about'], passed=int(result['passed']), session=s['id'], finding=str(result.get('finding', ''))[:4000])

    def done_scan(self, s, result):
        p = self.db.row('SELECT * FROM project WHERE id = ?', s['project'])
        found = result['found']
        for x in found:
            words(x['key'], 200), words(x['title'], 300)
        if any(x.get('break_in') for x in found):
            self.break_in(p, next(x for x in found if x.get('break_in')))
        new = [x for x in found if not x.get('break_in') and not self.db.value('SELECT 1 FROM effect WHERE key = ?', f'issue:{p["id"]}:{x["key"]}')]
        keep = new[:FLOOD] if self.rule('flood') else new
        for x in keep:
            self.issue(p, x['key'], x['title'], x.get('urgent', False))
        if len(new) > len(keep):
            self.issue(p, f'rest:{s["id"]}', f'{len(new) - len(keep)} more from the {s["about"]} scan', False, [x['title'] for x in new[FLOOD:]][:200])

    def issue(self, p, key, title, urgent, rest=()):
        self.db.write('INSERT OR IGNORE INTO effect (key, project, kind, data, made_at) VALUES (?, ?, ?, ?, ?)', f'issue:{p["id"]}:{key}', p['id'], 'issue',
                      json.dumps({'title': title, 'urgent': bool(urgent), 'rest': list(rest)}), self.t)

    def done_manage(self, s, result):
        """The manager's answer to its events: work to drop, work to make, questions to ask. All of it counts, or none."""
        db, p, made = self.db, self.db.row('SELECT * FROM project WHERE id = ?', s['project']), []
        for number in result.get('drop', []):
            w = db.row('SELECT * FROM work WHERE id = ? AND project = ?', number, p['id'])
            need(w and not w['repairs'], 'that is not its work')
            self.drop(w, 'the manager planned it differently')
        before = {r[0] for r in db.all('''SELECT x.number FROM work_issue x JOIN work w ON w.id = x.work WHERE x.project = ? AND w.merged IS NULL AND w.dropped IS NULL''', p['id'])}
        for x in result.get('works', []):
            numbers = x['issues']
            need(isinstance(numbers, list) and numbers, 'work without an issue')
            wanted = [n for n in numbers if db.value('SELECT 1 FROM issue WHERE project = ? AND number = ? AND open AND trusted', p['id'], n)]
            if len(wanted) < len(numbers) or before & set(numbers):
                made.append(None)          # closed meanwhile, not allowed, or already being done
                self.note(f'Not planned: "{str(x["title"])[:200]}". Its issue is closed, not allowed or already being done.', p['id'])
                continue
            checks = json.loads(p['checks'])
            checks += [words(c, 40) for c in x.get('checks', []) if c not in checks]
            wish = db.value("SELECT a.id FROM agent a JOIN allowed l ON l.agent = a.id WHERE a.name = ? AND l.project = ? AND a.role = 'builder'", x.get('wish'), p['id'])
            made.append(db.add('work', project=p['id'], title=words(x['title'], 300), why=str(x.get('why', '')), urgent=int(x.get('urgent') is True), rank=int(x.get('rank', 0)),
                               checks=checks, needs=[words(n, 40) for n in x.get('needs', [])], wish=wish, wish_by=wish and 'manager', final=int(x.get('final') is True), permit=x.get('permit') if x.get('final') is True else None,
                               minutes_limit=min(240, float(x.get('minutes', 240))), made_at=self.t))
            for n in numbers:
                db.add('work_issue', work=made[-1], project=p['id'], number=n)
        for x, work in zip(result.get('works', []), made):
            after = x.get('after')
            if work is None or after is None:
                continue
            other = after['work'] if isinstance(after, dict) else made[after]
            target = db.row('SELECT * FROM work WHERE id = ? AND project = ? AND dropped IS NULL', other, p['id'])
            if not target:
                continue
            try:
                with db.attempt():
                    db.write('UPDATE work SET after = ? WHERE id = ?', other, work)
            except sqlite3.IntegrityError:
                self.note('Two jobs would wait for each other. The first order stays.', p['id'], work)
        for x in result.get('ask', []):
            options, number = x['options'], x['number']
            need(isinstance(options, list) and 2 <= len(options) <= 3, 'a question needs two or three answers')
            if not db.value('SELECT 1 FROM issue WHERE project = ? AND number = ? AND open AND trusted', p['id'], number):
                continue                   # its issue was closed meanwhile
            need(isinstance(x['advice'], int) and 0 <= x['advice'] < len(options), 'a question needs an advised answer')
            final = x.get('final') is True
            need(not final or any(o.get('allows') is True for o in options), 'no option allows the step')
            self.ask(f'manager:{p["id"]}:{number}', 'manager', p['id'], words(x['text'], 1000), str(x.get('why', '')),
                     [{'text': words(o['text'], 200), 'then': str(o.get('then', '')), 'allows': final and o.get('allows') is True} for o in options], x['advice'],
                     'This job waits for you. The rest goes on.' if final else 'After a day the advised answer is followed.', final=final, data={'number': number},
                     works=[r[0] for r in db.all('SELECT w.id FROM work w JOIN work_issue i ON i.work = w.id WHERE i.project = ? AND i.number = ? AND w.merged IS NULL AND w.dropped IS NULL', p['id'], number)])
        said = {n for x in result.get('works', []) for n in x['issues']} | {x['number'] for x in result.get('ask', [])} | set(result.get('nothing', []))
        for e in db.all('''SELECT e.number FROM event e JOIN issue i ON i.project = e.project AND i.number = e.number WHERE e.session = ? AND i.open AND i.trusted''', s['id']):
            need(e['number'] in said, 'it says nothing about one of the issues')
        db.write('UPDATE event SET handled_at = ? WHERE session = ? AND handled_at IS NULL', self.t, s['id'])

    # ---- GitHub

    def on_issue(self, f):
        db, p = self.db, self.project(f['project'])
        old = db.row('SELECT * FROM issue WHERE project = ? AND number = ?', p['id'], f['number'])
        if old and f['version'] <= old['version']:
            return 'known'
        db.write('''INSERT INTO issue VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO UPDATE SET version = excluded.version, open = excluded.open, trusted = excluded.trusted,
            title = excluded.title, text_hash = excluded.text_hash''', p['id'], f['number'], f['version'], int(f['open']), int(f['trusted']), f['title'], f['text_hash'])
        if f['open'] and f['trusted'] and not (old and old['open'] and old['trusted'] and old['text_hash'] == f['text_hash']):
            self.wake(p['id'], 'issue', f'issue:{f["number"]}:{f["version"]}', number=f['number'], data={'title': f['title']})
        return 'taken'

    def on_tip(self, f):
        n = self.db.write('UPDATE project SET tip = ?, tip_version = ? WHERE name = ? AND tip_version < ?', f['tip'], f['version'], f['project'], f['version']).rowcount
        return 'taken' if n else 'known'

    def on_effect(self, f):
        """What became of something the engine wanted."""
        db, e = self.db, self.db.row('SELECT * FROM effect WHERE key = ?', f['key'])
        if not e or e['state'] != 'open':
            return 'known'
        db.write('UPDATE effect SET state = ?, ended_at = ? WHERE id = ?', 'done' if f['ok'] else 'refused', self.t, e['id'])
        if e['kind'] == 'merge':
            if f['ok']:
                db.write('UPDATE work SET merged = ? WHERE id = ?', f['tip'], e['work'])
                self.note('Merged.', e['project'], e['work'])
            db.write('UPDATE project SET tip = ?, tip_version = ? WHERE id = ? AND tip_version < ?', f['tip'], f['version'], e['project'], f['version'])
        if e['kind'] == 'sync' and f['ok']:
            db.write('UPDATE project SET synced_at = ? WHERE id = ?', self.t, e['project'])
            for x in f['issues']:
                self.on_issue(x)
            self.on_tip(f['tip'])
        return 'taken'

    # ---- releases, break-ins

    def on_release(self, f):
        """Which version is live is the proof, not that a script ended."""
        n = self.db.write("UPDATE release SET state = ?, ended_at = ? WHERE id = ? AND state = 'running'", 'succeeded' if f['ok'] else 'failed', self.t, f['release']).rowcount
        if n and f['ok']:
            self.db.write('UPDATE project SET live = (SELECT target FROM release WHERE id = ?1) WHERE id = (SELECT project FROM release WHERE id = ?1)', f['release'])
        return 'taken' if n else 'known'

    def on_break_in(self, f):
        return self.break_in(self.project(f['project']), f)

    def break_in(self, p, f):
        cause = f'break-in:{p["id"]}:{f["key"]}'
        if self.db.value('SELECT 1 FROM question WHERE cause = ?', cause):
            return 'known'
        if self.rule('close'):
            self.db.write("UPDATE project SET state = 'stopped' WHERE id = ?", p['id'])
            self.db.add('effect', key=f'lock:{cause}', project=p['id'], kind='lock', data={}, made_at=self.t)
            for s in self.db.all('SELECT * FROM session WHERE project = ? AND ended_at IS NULL', p['id']):
                self.end(s, 'paused')
        self.ask(cause, 'break-in', p['id'], f'Signs of a break-in at {p["name"]}: {str(f.get("title", ""))[:300]}', 'Everything there is closed and stopped.',
                 [{'text': 'Keep it closed', 'then': 'It stays closed until you switch it on.'}, {'text': 'That was me, open it again', 'then': 'Everything goes on.', 'do': 'open'}],
                 0, 'It stays closed.', rings=True, waits=True)
        return 'taken'

    # ---- the person

    def on_answer(self, f):
        """One of the options, or the person's own words for the manager who asked. Words are passed on, never read here, and allow nothing."""
        q = self.db.row('SELECT * FROM question WHERE id = ?', f['question'])
        text = f.get('text')
        if q is None or (text is None) == (f.get('choice') is None):
            return 'gone'
        if q['ended_at'] is not None:
            if q['how'] == 'default' and q['kind'] == 'manager' and self.matters(q):     # a moment too late: the manager still hears it
                option = None if text is not None else json.loads(q['options'])[f['choice']]['text']
                self.wake(q['project'], 'late answer', f'late:{q["id"]}', number=json.loads(q['data'])['number'], data={'question': q['id'], 'said': text, 'text': option})
                return 'taken'
            return 'known' if q['how'] in ('answered', 'text') else 'gone'
        if text is None:
            if f['choice'] not in range(len(json.loads(q['options']))):
                return 'gone'
            self.settle(q, 'answered', f['choice'])
            return 'taken'
        if q['kind'] != 'manager' or not text.strip():
            return 'gone'
        self.db.write("UPDATE question SET ended_at = ?, how = 'text', said = ? WHERE id = ?", self.t, text, q['id'])
        self.wake(q['project'], 'answer', f'answer:{q["id"]}', number=json.loads(q['data'])['number'], data={'question': q['id'], 'how': 'text', 'said': text})
        return 'taken'

    def on_switch(self, f):
        """The person turns Forge or one project on or off."""
        if f.get('project'):
            self.db.write('UPDATE project SET state = ? WHERE name = ?', f['state'], f['project'])
            if f['state'] == 'on':
                p = self.project(f['project'])
                last = self.db.row("SELECT kind, id FROM effect WHERE project = ? AND kind IN ('lock', 'unlock') ORDER BY id DESC LIMIT 1", p['id'])
                if last and last['kind'] == 'lock':
                    self.db.add('effect', key=f'unlock:switch:{last["id"]}', project=p['id'], kind='unlock', data={}, made_at=self.t)
        else:
            self.db.set('mode', f['state'])
        return 'taken'

    def on_order(self, f):
        for rank, name in enumerate(f['projects'], 1):
            self.db.write('UPDATE project SET rank = ? WHERE name = ?', rank, name)
        return 'taken'

    def on_give(self, f):
        """The person gives a waiting job to a builder. It must be able to do it."""
        self.look()
        w = self.db.row('SELECT * FROM work WHERE id = ? AND merged IS NULL AND dropped IS NULL', f['work'])
        a = next((a for a in self.able(w) if a['name'] == f['agent']), None) if w else None
        if not a:
            return 'gone'
        self.db.write("UPDATE work SET wish = ?, wish_by = 'person' WHERE id = ?", a['id'], w['id'])
        return 'taken'
