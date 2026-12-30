"""What the world tells the engine. Each report may come late, twice or in the wrong order.

`report` answers 'taken', 'known' (nothing new) or 'gone' (too late to matter); the sender may forget it after any of these.
"""
from fnmatch import fnmatch
import json
import re
import sqlite3

from forge.machines import power
from .findings import changed, judge, keep, looked_again

BAD = (KeyError, TypeError, ValueError, IndexError, AttributeError, sqlite3.IntegrityError)
FLOOD = 5
TRIES = 4            # failures of the same kind in a row before something else is done
MOST = 8             # failures of one job before the person is asked, and jobs added to one issue; the manager hears of each
EXTRA = ('tryout', 'privacy', 'security', 'simulator')      # the checks that a manager may add
NO_APP = re.compile(r'(\.github|docs|scripts)/.*|.*\.sh|[^/]*\.md|\.gitignore|LICENSE|Makefile')      # files that no screen can show
UNKNOWN = 900        # nobody said when a model can be used again: try after so long
FAILED = ('It failed: ', 'An answer could not be used: ', 'It could not go on: ')      # how a line about a failed session begins
STOP = {'text': 'Stop this project', 'then': 'Nothing starts there until you switch it on.', 'do': 'stop'}
BY = {'page': 'on the page', 'command': 'with the command'}
TRY = {'text': 'Try again', 'then': 'It starts once more.', 'do': 'try'}
DROP = {'text': 'Drop it', 'then': 'The work stops. The issue stays open.', 'do': 'drop'}


def need(true, why='not a usable answer'):
    if not true:
        raise ValueError(why)


def words(value, limit=4000):
    need(isinstance(value, str) and value.strip() and len(value) <= limit)
    return value


def reasons(db, work):
    """Why each session of this work failed: {session: words}. Each that ended so left one line in the history, in the same order."""
    failed = [r[0] for r in db.all("SELECT id FROM session WHERE work = ? AND ending = 'failed' ORDER BY id DESC", work)]
    lines = [r[0] for r in db.all('SELECT did FROM history WHERE work = ? AND (did LIKE ? OR did LIKE ? OR did LIKE ?) ORDER BY id DESC', work, *(x + '%' for x in FAILED))]
    return {s: next(x[len(f):] if f == FAILED[0] else x for f in FAILED if x.startswith(f)) for s, x in zip(failed, lines)}


def mac_said(db, work, head):
    """'passed' or 'failed', or None while the Mac has not answered about this commit."""
    got = db.value("SELECT passed FROM verdict WHERE work = ? AND head = ? AND name = 'mac'", work, head)
    return ('failed', 'passed')[got] if got is not None else db.value("SELECT state FROM public WHERE work = ? AND head = ? AND json_type(failed) = 'object'", work, head)


def awaits_simulator(db, project, head):
    """Whether an inspector will still come for the simulator with exactly this commit. When the main branch has moved past it nobody does, unless one has begun already: it is brought up to date first, and that is another commit."""
    return bool(db.value('''SELECT 1 FROM work w JOIN project p ON p.id = w.project WHERE p.name = ? AND p.state = 'on' AND w.head = ? AND w.merged IS NULL AND w.dropped IS NULL
        AND EXISTS (SELECT 1 FROM json_each(w.checks) WHERE value = 'simulator') AND NOT EXISTS (SELECT 1 FROM verdict v WHERE v.work = w.id AND v.head = w.head AND (v.name = 'simulator' OR NOT v.passed))
        AND (w.built_on = p.tip OR NOT EXISTS (SELECT 1 FROM json_each(w.checks) WHERE value = 'mac')
            OR EXISTS (SELECT 1 FROM session s WHERE s.work = w.id AND s.head = w.head AND s.about = 'simulator' AND s.ended_at IS NULL))''', project, head))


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
        here = db.all('SELECT * FROM session WHERE machine = ? AND released_at IS NULL AND NOT on_mac', m['id'])
        if not up:
            return 'taken'                 # the next step ends what ran there
        running, moved = set(f['running']), set(f['moved'])
        for s in here:
            if s['fence'] in running:
                db.write('UPDATE session SET seen = max(coalesce(seen, 0), ?), progress_at = ? WHERE id = ?', f['version'], self.t if s['fence'] in moved else s['progress_at'], s['id'])
            elif s['seen'] is not None and s['seen'] < f['version']:
                self.gone(s, 'away' if f.get('boot', m['boot']) != m['boot'] else 'lost')
        return 'taken'

    def on_power(self, f):
        """What the computer said about its power. `machines`: the one that has the battery, and those that run on it."""
        first, *others = f['machines']
        m = self.db.row('SELECT * FROM machine WHERE name = ?', first)
        state = json.loads(m['power'] or 'null')
        new = power.follow(None if state and 'on' in state else state, {'at': self.t, **{k: f[k] for k in ('battery', 'charger_w', 'used_w', 'speed', 'theirs')}, 'free_gb': f.get('free_gb')})
        self.db.write('UPDATE machine SET power = ? WHERE id = ?', json.dumps(new), m['id'])
        if new['level'] != (state or {}).get('level', 'enough'):
            self.note(f'The power of {first} is {new["level"]} now.', code=f'power {new["level"]}')
        for name in others:
            self.db.write('UPDATE machine SET power = ? WHERE name = ?', json.dumps({'on': first}), name)
        return 'taken'

    def on_seen(self, f):
        """One container began, at this version of its machine's reports."""
        n = self.db.write('UPDATE session SET seen = ?, progress_at = ? WHERE fence = ? AND ended_at IS NULL AND seen IS NULL', f['version'], self.t, f['fence']).rowcount
        return 'taken' if n else 'known'

    def on_waits(self, f):
        """Forge itself still gets something ready for this session. That is not its time: it begins later, and ends as much later."""
        s = self.db.row('SELECT * FROM session WHERE fence = ? AND ended_at IS NULL AND seen IS NULL', f['fence'])
        if s and not self.db.write("UPDATE waited SET until = ? WHERE turn = ? AND code = 'made ready'", self.t, f'ready:{s["id"]}').rowcount:
            self.db.add('waited', turn=f'ready:{s["id"]}', project=s['project'], work=s['work'], code='made ready', since=s['started_at'], until=self.t)
        n = self.db.write('UPDATE session SET deadline = deadline + ? - progress_at, started_at = started_at + ? - progress_at, progress_at = ? WHERE fence = ? AND ended_at IS NULL AND seen IS NULL',
                          self.t, self.t, self.t, f['fence']).rowcount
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
        told = f.get('seconds') is not None
        self.db.write('UPDATE model SET version = ?, state = ?, until = ?, sure = ?, used = ?, since = CASE WHEN state = ? THEN since ELSE ? END WHERE name = ?', f['version'], f['state'],
                      self.t + max(60, f['seconds'] if told else UNKNOWN) if f['state'] == 'limit' else None, int(told and f['state'] == 'limit'),
                      f.get('used'), f['state'], self.t, f['name'])
        if m['state'] != f['state']:
            self.model_is(f['name'], f['state'])
        return 'taken'

    # ---- results

    def on_done(self, f):
        """The result of one session. Only the session that still has the job can hand one in."""
        s = self.db.row('SELECT * FROM session WHERE fence = ?', f['fence'])
        used = f.get('used')
        if s and used and s['tokens_out'] is None:         # spent is spent, also when the result comes too late
            self.db.write('UPDATE session SET model = ?, tokens_in = ?, tokens_cached = ?, tokens_out = ? WHERE id = ?', used.get('model', s['model']), used['in'], used.get('cached', 0), used['out'], s['id'])
        if not s and f['fence'].startswith('mac:'):
            return self.mac_beside(f['result'])
        if not s or s['ended_at'] is not None:
            return 'known' if s and s['ending'] == 'done' else 'gone'
        if f.get('away'):                  # the model refused: nobody's failure
            self.end(s, 'away')
            return 'taken'
        if isinstance(f['result'], dict) and f['result'].get('waits') == 'mac' and s['task'] == 'build' and self.db.value("SELECT 1 FROM agent a, json_each(a.needs) n WHERE a.id = ? AND n.value = 'workshop'", s['agent']):
            self.end(s, 'away')            # nobody's failure: its files are kept, and the same agent goes on
            self.db.add('event', project=s['project'], kind='waits', key=f'waits:{s["id"]}', work=s['work'], at=self.t, handled_at=self.t)
            self.note('It waits for the Mac. Its files are kept.', s['project'], s['work'])
            return 'taken'
        if isinstance(f['result'], dict) and f['result'].get('failed'):
            why = str(f['result']['failed'])[:600]
            if f['result'].get('cannot') is True and s['task'] == 'check' and self.left_out_before(s):
                return 'taken'
            self.end(s, 'failed')
            missing = f['result'].get('missing') if s['task'] == 'build' else None
            names = '; '.join(m['name'] for m in missing or ())
            self.note(FAILED[0 if missing is None else 2] + why + (f' Missing: {names}' if names else ''), s['project'], s['work'])
            if s['work'] and s['task'] in ('build', 'check') and (missing is not None or f['result'].get('machine') is True) and self.rule('each'):
                w = self.db.row('SELECT * FROM work WHERE id = ?', s['work'])
                one = next(x for x in self.failures(w) if x['id'] == f's{s["id"]}')
                self.tell(w, {**one, 'cause': 'machine' if missing is None else 'lacks something'}, **({} if missing is None else {'missing': missing}))
            return 'taken'
        try:
            with self.db.attempt():
                getattr(self, 'done_' + s['task'])(s, f['result'])
                self.end(s, 'done')
        except BAD as error:
            self.end(s, 'failed')
            self.note(FAILED[1] + str(error)[:200], s['project'], s['work'])
        return 'taken'

    def done_build(self, s, result):
        """The commits wait on their machine. The work has them only once GitHub does, under the number GitHub gives."""
        w = self.db.row('SELECT * FROM work WHERE id = ?', s['work'])
        self.db.add('effect', key=f'publish:{s["id"]}', project=s['project'], work=s['work'], kind='publish', made_at=self.t, data={
            'title': w['title'], 'text': '\n'.join([f'- {words(x, 4000)}' for x in result['changes']] + ['', 'Tested: ' + words(result['how_tested'], 4000)])[:20000], 'issues': self.numbers(w), 'session': s['fence'],
            'machine': self.db.value('SELECT name FROM machine WHERE id = ?', s['machine']),
            'head': words(result['head'], 100), 'base': s['head'] or s['tip'], 'with': [s['tip']] if s['head'] else []})

    def done_ready(self, s, result):
        need(result['result'] == 'passed', 'the packages could not be installed')

    def done_check(self, s, result):
        if s['about'] == 'mac':
            self.done_mac(s, result)
        elif s['about'] == 'test':
            if result['result'] == 'failed' and self.held(s['started_at']):
                return self.end(s, 'away')     # too slow to say anything: again, when the processors are free
            self.db.add('trial', session=s['id'], project=s['project'], head=s['head'], tip=s['tip'], result=result['result'])
        else:
            found = [f'{words(x["where"], 1000)}: {words(x["problem"], 4000)} Happens when: {words(x["happens_when"], 4000)}' + (f' Breaks: {x["breaks"]}.' if x.get('breaks') else '') for x in result['findings']]
            need(result['passed'] is (not found), 'passed is true exactly when there are no findings')
            self.db.add('verdict', work=s['work'], head=s['head'], name=s['about'], passed=int(result['passed']), session=s['id'], finding='\n'.join(found)[:12000])
            wrong = looked_again(self.db, s['id'], result.get('earlier', []), result['passed'])
            need(not wrong, wrong)
            keep(self.db, s, [(x['where'], text) for x, text in zip(result['findings'], found)], self.t)
            if result.get('seen'):         # what the phone counted, apart from what the inspector says
                self.db.add('event', project=s['project'], kind='seen', key=f'seen:{s["id"]}', work=s['work'], at=self.t, handled_at=self.t, data={'commit': s['head'], 'builds': result['seen'], 'says': [str(x)[:1000] for x in result['looked_at'][:30]]})
            if advice := [f'{words(x["where"], 1000)}: {words(x["text"], 4000)}' for x in result.get('advice', [])]:      # for the person only: it is no failure, and nobody is woken
                self.db.add('event', project=s['project'], kind='advice', key=f'advice:{s["id"]}', work=s['work'], at=self.t, handled_at=self.t, data={'text': '\n'.join(advice)[:12000]})

    def done_mac(self, s, result):
        """What `forge/mac` says about one commit. The machine's fault is never the builder's."""
        state = result['state']
        need(state in ('passed', 'failed', 'machine') and result['head'] == s['head'], 'no clear answer about this commit')
        if state == 'machine' and result['again'] is True or state == 'failed' and self.slow_build(s['work'], s['head']):
            self.db.add('effect', key=f'again:{s["id"]}', project=s['project'], work=s['work'], kind='again', data={'head': s['head']}, made_at=self.t)
        elif state == 'machine':
            self.mac_trouble(s, words(result['why']))
        else:
            self.db.add('verdict', work=s['work'], head=s['head'], name='mac', passed=int(state == 'passed'), session=s['id'], finding=words(result['finding'], 12000) if state == 'failed' else '')

    def slow_build(self, work, head):
        """This build may have failed because the Mac was held back. Three times it is built again, then the answer counts."""
        since = self.db.value("SELECT max(ended_at) FROM effect WHERE work = ? AND kind IN ('publish', 'update', 'again')", work)
        before = self.db.value("SELECT count(*) FROM effect WHERE work = ? AND kind = 'again' AND json_extract(data, '$.head') = ?", work, head)
        return since is not None and before < 3 and self.held(since)

    def mac_beside(self, result):
        """The answer came while other checks run on that commit. Only a failure counts now; the rest is asked again when it is the Mac's turn.
        It has no session, because a job has one at a time, so it stands with the other checks that GitHub runs."""
        db = self.db
        w = db.row("SELECT w.*, g.stage FROM work w JOIN stage g ON g.work = w.id WHERE w.head = ? AND g.stage IN ('inspection', 'workshop')", result['head'])
        back = w and db.value('SELECT max(session) FROM verdict WHERE work = ? AND head = ? AND NOT passed', w['id'], w['head'])
        if w and w['stage'] == 'workshop' and not (back and self.rests(w)):
            return 'known'                 # somebody repairs it already
        if w and w['stage'] == 'inspection':       # the Mac is done with this commit, so it is free for others
            since = db.value("SELECT max(ended_at) FROM effect WHERE work = ? AND kind IN ('publish', 'update', 'again')", w['id'])
            db.write("INSERT INTO event (project, kind, key, work, data, at, handled_at) VALUES (?, 'mac said', ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING", w['project'], f'mac said:{w["head"]}:{since}', w['id'], json.dumps({'head': w['head'], 'state': result['state'], 'since': since}), self.t, self.t)
            db.write('UPDATE event SET handled_at = ? WHERE project = ? AND key = ? AND session IS NULL AND handled_at IS NULL', self.t, w['project'], f'machine:silent:{w["id"]}:{since}')      # nobody read yet that it was silent
        if back and w['stage'] == 'workshop' and result['state'] == 'passed':
            self.db.write('''INSERT INTO public VALUES (?, ?, 'passed', '{"mac": ""}', ?) ON CONFLICT DO UPDATE SET state = 'passed', failed = excluded.failed''', w['id'], w['head'], back)
            return 'taken'                 # it is only said to the manager: this commit was sent back for something else
        if not w or result['state'] != 'failed' or 'mac' not in json.loads(w['checks']) or self.slow_build(w['id'], w['head']):
            return 'known'
        db.write('''INSERT INTO public VALUES (?, ?, 'failed', ?, coalesce(?, (SELECT max(id) FROM session), 0)) ON CONFLICT DO UPDATE SET state = 'failed', failed = excluded.failed, after = excluded.after''',
                 w['id'], w['head'], json.dumps({'mac': words(result['finding'], 12000)}), back)          # sent back already: the same failed try, one more reason
        if back:
            return 'taken'
        s = self.open_session(w['id'])
        if s:
            self.end(s, 'dropped')         # whatever it would say, there will be another commit
        self.note('The Mac build failed, so it goes back at once.', w['project'], w['id'])
        return 'taken'

    def left_out_before(self, s):
        """This check cannot be done, and the manager left it out for an earlier commit of this work: that still holds."""
        w = self.db.row('SELECT * FROM work WHERE id = ?', s['work'])
        if not w or w['head'] != s['head'] or not self.may_go(w, s['about']) or not self.db.value('SELECT 1 FROM verdict WHERE work = ? AND name = ? AND passed AND NOT counts', w['id'], s['about']):
            return False
        self.end(s, 'done')
        self.leave_out(w, s['about'], 'as decided before')
        return True

    def may_go(self, w, name):
        """Only what a manager added. What the project always wants, or wants for such files, stays."""
        p = self.db.row('SELECT checks, checks_when FROM project WHERE id = ?', w['project'])
        return name in EXTRA and name in json.loads(w['checks']) and name not in json.loads(p['checks']) and name not in json.loads(p['checks_when'])

    def leave_out(self, w, name, why):
        """Written down as decided, not as checked: `passed` and not `counts`."""
        s = self.db.value("SELECT max(id) FROM session WHERE work = ? AND head = ? AND task = 'check' AND about = ?", w['id'], w['head'], name)
        if s and not self.db.value('SELECT 1 FROM verdict WHERE work = ? AND head = ? AND name = ?', w['id'], w['head'], name):
            self.db.add('verdict', work=w['id'], head=w['head'], name=name, passed=1, counts=0, session=s, finding=f'Left out by the manager: {why}'[:4000])
            self.note(f'The check {name} is left out: {why}', w['project'], w['id'])

    def mac_trouble(self, s, why):
        """Twice the manager may say what to do. After that somebody has to look at the Mac."""
        db, p, cause = self.db, s['project'], f'mac:{s["project"]}'
        n = db.value('''SELECT count(*) FROM event WHERE work = ?1 AND kind = 'machine' AND json_extract(data, '$.head') = ?2
            AND at > coalesce((SELECT max(ended_at) FROM question WHERE cause = ?3), -1)''', s['work'], s['head'], cause)
        if n < 2 or not self.rule('mac'):
            return self.wake(p, 'machine', f'machine:{s["id"]}', work=s['work'], data={'head': s['head'], 'why': why, 'otherwise': 'The same commit is built once more, unless you drop this work.'})
        self.ask(cause, 'mac', p, 'The Mac cannot finish a build.', why, [{**TRY, 'then': 'The same commit is built once more.'}, DROP], 0, 'After a day it is built once more.', works=[s['work']])

    def build_again(self, w, key):
        self.db.write("INSERT OR IGNORE INTO effect (key, project, work, kind, data, made_at) VALUES (?, ?, ?, 'again', ?, ?)", key, w['project'], w['id'], json.dumps({'head': w['head']}), self.t)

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
        gone, decided = set(), {x['work'] for x in result.get('leave_out', [])}
        again = {n for x in result.get('works', []) for n in x['issues']}
        for number in result.get('drop', []):
            w = db.row('SELECT * FROM work WHERE id = ? AND project = ?', number, p['id'])
            need(w and not w['repairs'], 'that is not its work')
            if again & set(self.numbers(w)) and self.too_often(w) and db.value("SELECT 1 FROM event WHERE session = ? AND work = ? AND kind = 'failed'", s['id'], w['id']):
                decided.add(w['id'])       # planned anew too often already: it stays, and the person is asked
                self.note('It was planned anew too often, so the owner decides.', p['id'], w['id'])
                continue
            if self.drop(w, 'the manager planned it differently'):
                gone |= set(self.numbers(w))
        decided |= {x['work'] for x in result.get('overrule', []) if self.overrule(s, x)}
        self.go_on(s, result.get('go_on', []), decided)
        left = judge(db, s['id'], result.get('judged', []))
        need(not left, f'it has no word for the findings {left}')
        for x in result.get('because', []):
            cause = db.value("SELECT coalesce(json_extract(data, '$.cause'), kind) FROM event WHERE session = ? AND work = ?", s['id'], x['work'])
            if cause:                      # kept, so that causes can be counted
                self.note(f'Why it failed ({cause}): {words(x["text"], 1000)}', p['id'], x['work'])
                db.write("UPDATE event SET data = json_set(data, '$.because', ?) WHERE session = ? AND work = ?", x['text'], s['id'], x['work'])
        for x in result.get('leave_out', []):
            w = db.row('SELECT * FROM work WHERE id = ? AND project = ? AND merged IS NULL AND dropped IS NULL', x['work'], p['id'])
            if w and self.may_go(w, x['check']):
                self.leave_out(w, x['check'], words(x['why'], 1000))
            else:
                self.note(f'The check {str(x["check"])[:40]} cannot be left out.', p['id'], w and w['id'])
        busy = {r[0] for r in db.all('''SELECT x.number FROM work_issue x JOIN work w ON w.id = x.work WHERE x.project = ? AND w.merged IS NULL AND w.dropped IS NULL''', p['id'])}
        whole = {r[0] for r in db.all("SELECT number FROM event WHERE session = ? AND kind IN ('split', 'again')", s['id'])} | gone      # this replaces a part that was dropped; other parts may go on
        more = {r[0] for r in db.all('''SELECT number FROM event WHERE session = ?1 AND kind IN ('refused', 'merged', 'missing')
            UNION SELECT x.number FROM event e JOIN work_issue x ON x.work = e.work WHERE e.session = ?1 AND e.kind = 'failed' ''', s['id'])} - whole      # a part that nobody planned, beside what goes on
        heard = {r[0] for r in db.all("SELECT number FROM event WHERE session = ? AND kind = 'refused'", s['id'])}
        open_ = db.all('SELECT w.*, x.number FROM work w JOIN work_issue x ON x.work = w.id WHERE w.project = ? AND w.merged IS NULL AND w.dropped IS NULL', p['id'])
        same = lambda a, b: bool(a.strip()) and ' '.join(a.casefold().split()) == ' '.join(b.casefold().split())
        for k, x in enumerate(result.get('works', [])):
            numbers = x['issues']
            need(isinstance(numbers, list) and numbers, 'work without an issue')
            wanted = [n for n in numbers if db.value('SELECT 1 FROM issue WHERE project = ? AND number = ? AND open AND trusted', p['id'], n)]
            twin = next((w for w in open_ if w['number'] in numbers and w['number'] not in whole and (same(w['title'], str(x['title'])) or same(w['why'], str(x.get('why', ''))))), None)
            full = next((n for n in numbers if n in more and self.pieces(p, n) <= 0), None)
            if len(wanted) < len(numbers):
                why = f'Issue {next(n for n in numbers if n not in wanted)} is closed or its author may not ask for work.'
            elif twin:
                why = f'Work {twin["id"]} is the same and still open.'
            elif taken := set(numbers) & busy - whole - more:
                why = f'Issue {min(taken)} already has open work. If this is another part of it, plan it again.'
            elif full is not None:
                why = f'Issue {full} was given too many further jobs, so the owner decides.'
                self.ask(f'missing:{p["id"]}:{full}', 'missing', p['id'], f'Something is still missing in issue {full}: {words(x["title"], 300)}. Build that too?', f'{MOST} jobs or more were added to it already.',
                         [{'text': 'Build it', 'then': 'The manager plans it.', 'do': 'more'}, {'text': 'It is enough', 'then': 'The issue is closed once its other jobs are done.'}], 0, 'The issue stays open.', waits=True, data={'number': full, 'missing': str(x['title'])[:300]})
            else:
                why = None
            if why:
                made.append(None)
                self.note(f'Not planned: "{str(x["title"])[:200]}". {why}', p['id'])
                for n in wanted if full is None else ():       # once: who hears it again has decided
                    if n not in heard:
                        self.wake(p['id'], 'refused', f'refused:{s["id"]}:{k}:{n}', number=n, data={'title': str(x['title'])[:300], 'wanted': str(x.get('why', ''))[:4000], 'refused': why})
                continue
            checks = json.loads(p['checks'])
            asked = [words(c, 40) for c in x.get('checks', []) if c not in checks]
            checks += [c for c in asked if c in EXTRA and c != 'simulator']
            if odd := [c for c in asked if c not in EXTRA]:          # nobody could ever do it, and the work would wait for ever
                self.note(f'There is no such check: {", ".join(odd)[:200]}. The work goes on without it.', p['id'])
            wish = db.value("SELECT a.id FROM agent a JOIN allowed l ON l.agent = a.id WHERE a.name = ? AND l.project = ? AND a.role = 'builder'", x.get('wish'), p['id'])
            made.append(db.add('work', project=p['id'], title=words(x['title'], 300), why=str(x.get('why', '')), urgent=int(x.get('urgent') is True), rank=int(x.get('rank', 0)),
                               checks=checks, needs=[words(n, 40) for n in x.get('needs', [])], wish=wish, wish_by=wish and 'manager', final=int(x.get('final') is True), permit=x.get('permit') if x.get('final') is True else None,
                               minutes_limit=min(240, float(x.get('minutes', 240))), made_at=self.t))
            if 'simulator' in asked:
                db.add('event', project=p['id'], kind='look', key=f'look:{made[-1]}', work=made[-1], at=self.t, handled_at=self.t)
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
        for e in db.all("SELECT e.id AS event, e.key, w.* FROM event e JOIN work w ON w.id = e.work WHERE e.session = ? AND e.kind = 'machine' AND w.head = json_extract(e.data, '$.head') AND w.merged IS NULL AND w.dropped IS NULL", s['id']):
            if not e['key'].startswith('machine:silent:') or not db.value('SELECT 1 FROM event WHERE project = ? AND key = ?', e['project'], f'mac said:{e["head"]}:{e["key"].split(":")[3]}'):
                self.build_again(e, f'again:event:{e["event"]}')       # it did not drop the work, so the same commit is built once more
        db.write('UPDATE event SET handled_at = ? WHERE session = ? AND handled_at IS NULL', self.t, s['id'])

    def pieces(self, p, number):
        """How many more jobs the manager may add to an issue after its first plan. The owner allows four more with each answer, and changing the issue begins anew."""
        db = self.db
        since = db.value("SELECT coalesce(max(at), -1) FROM event WHERE project = ? AND number = ? AND kind = 'issue'", p['id'], number)
        made = [r[0] for r in db.all('SELECT w.made_at FROM work w JOIN work_issue x ON x.work = w.id WHERE x.project = ? AND x.number = ? AND w.made_at >= ? ORDER BY w.made_at', p['id'], number, since)]
        said = db.value("SELECT count(*) FROM question WHERE cause = ? AND how = 'answered' AND choice = 0 AND ended_at >= ?", f'missing:{p["id"]}:{number}', since)
        return MOST + TRIES * said - sum(t > made[0] for t in made)

    def overrule(self, s, x):
        """The manager says that a finding does not count. The verdict goes, so the same commit is inspected again, by an inspector that is told why. What passed on it stays.
        A finding that may not be overruled stands, and the work goes on as if nothing had been said about it."""
        db = self.db
        w = db.row('SELECT * FROM work WHERE id = ? AND merged IS NULL AND dropped IS NULL AND stop IS NULL AND id IN (SELECT work FROM event WHERE session = ? AND kind = ?)', x['work'], s['id'], 'failed')
        if not w:
            return False
        name, why = words(x['check'], 100), words(x['why'], 4000)
        v = db.row('SELECT * FROM verdict WHERE work = ? AND head = ? AND name = ? AND session < ?', w['id'], w['head'], name, s['id'])
        if not v or name not in self.may_be_overruled(w):
            self.note(f'The finding of the check {name} cannot be overruled, so it stands.', w['project'], w['id'])
            return True
        db.add('event', project=w['project'], kind='overruled', key=f'overruled:{w["id"]}:{w["head"]}:{name}:{v["session"]}', work=w['id'], at=self.t, handled_at=self.t,
               data={'check': name, 'head': w['head'], 'finding': v['finding'], 'why': why})
        db.write('DELETE FROM verdict WHERE work = ? AND head = ? AND name = ?', w['id'], w['head'], name)
        self.note(f'The manager overruled the check {name}: {why}', w['project'], w['id'])
        return True

    def go_on(self, s, decisions, decided):
        """Work that failed: who goes on, and with what words. An empty `why` keeps the old one. The next builder begins at its last commit."""
        db = self.db
        open_ = {w['id']: w for w in db.all('''SELECT w.* FROM work w WHERE id IN (SELECT work FROM event WHERE session = ? AND kind IN ('failed', 'blocked', 'tries'))
            AND merged IS NULL AND dropped IS NULL AND stop IS NULL AND strange IS NULL''', s['id'])}
        for x in decisions:
            w = open_.pop(x['work'], None)
            if not w:
                self.note(f'Nobody asked how work {int(x["work"])} goes on, so it stays as it is.', s['project'])
                continue
            wish = db.value("SELECT a.id FROM agent a JOIN allowed l ON l.agent = a.id WHERE a.name = ? AND l.project = ? AND a.role = 'builder'", x.get('wish'), s['project'])
            why, needs, lacks = str(x['why']), [words(n, 100) for n in x.get('needs', [])], x.get('lacks')
            if why.strip():
                words(why, 20000)
            else:
                why, needs = w['why'], needs or json.loads(w['needs'])
            if lacks:                      # no agent here is right for it, so it rests; `nobody` asks the person
                needs = needs + [n for n in [words(lacks, 100)] if n not in needs]
                db.write("UPDATE event SET data = json_set(data, '$.lacks', ?) WHERE session = ? AND work = ? AND kind = 'failed'", lacks, s['id'], w['id'])
            db.write('UPDATE work SET why = ?, needs = ? WHERE id = ?', why, json.dumps(needs), w['id'])
            if w['wish_by'] != 'person':
                db.write('UPDATE work SET wish = ?, wish_by = ? WHERE id = ?', wish, wish and 'manager', w['id'])
            self.note(f'The manager says that no agent here can do it: {lacks}.' if lacks else 'The manager said how it goes on.', s['project'], w['id'])
        need(not set(open_) - decided, f'it does not say how work {", ".join(map(str, open_))} goes on: `go_on` or `drop`')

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
        e = n and self.db.row("SELECT e.id, e.project FROM effect e JOIN project p ON p.id = e.project WHERE p.name = ? AND e.kind = 'merge' AND e.state = 'open'", f['project'])
        if e and json.loads(self.db.setting(f'moved:{e["project"]}', '[0]'))[0] != e['id']:
            self.db.set(f'moved:{e["project"]}', json.dumps([e['id'], self.t]))      # only the first time, so that nobody waits longer when it moves again
        return 'taken' if n else 'known'

    def on_lock(self, f):
        """What the installed packages of the main version depend on; empty when there are none."""
        return 'taken' if self.db.write('UPDATE project SET lock = ?1, lock_tip = ?2, lock_version = ?3 WHERE name = ?4 AND lock_version <= ?3 AND (lock_tip IS NOT ?2 OR lock IS NOT ?1)',
                                        f['lock'], f['tip'], f['version'], f['project']).rowcount else 'known'

    def on_published(self, f):
        db, e = self.db, self.db.row('SELECT * FROM effect WHERE key = ?', f['key'])
        if not e or e['state'] != 'open':
            return 'known'
        db.write('UPDATE effect SET state = ?, ended_at = ? WHERE id = ?', 'done' if f['ok'] else 'refused', self.t, e['id'])
        w = db.row('SELECT * FROM work WHERE id = ?', e['work'])
        if not f['ok']:
            self.note(f'GitHub did not take a result: {str(f.get("why", ""))[:300]}', e['project'], e['work'])
        elif w['merged'] is None and w['dropped'] is None:
            checks, rules = json.loads(w['checks']), json.loads(db.value('SELECT checks_when FROM project WHERE id = ?', e['project']))
            more = [name for name, files in rules.items() if name not in checks and any(fnmatch('/' + x, files_) or fnmatch(x, files_) for x in f['files'] for files_ in files)]
            more += self.look_wanted(w, checks + more, f['files'])
            data = json.loads(e['data'])
            on = data['tip'] if e['kind'] == 'update' else next(iter(f.get('with', ())), w['built_on']) if data['with'] else data['base']
            db.write('UPDATE work SET head = ?, pull = ?, checks = ?, built_on = ? WHERE id = ?', f['head'], f['pull'], json.dumps(checks + more), on, w['id'])
            if e['kind'] == 'publish':
                db.write('UPDATE session SET made = ? WHERE fence = ?', f['head'], data['session'])
                if on == w['built_on']:    # with a newer main version in it, some of these files may be that one's
                    changed(db, w['id'], data['base'], f['files'])
        return 'taken'

    def look_wanted(self, w, checks, files):
        """The manager wished for the simulator. That becomes a check with the first commit that changes a file of the app: the files say so, not the plan."""
        if 'simulator' in checks or not self.db.value('SELECT 1 FROM event WHERE project = ? AND key = ?', w['project'], f'look:{w["id"]}'):
            return []
        if files and all(map(NO_APP.fullmatch, files)):
            if w['head'] is None:
                self.note('Nobody looks at it in the simulator, because it changes no file of the app.', w['project'], w['id'])
            return []
        return ['simulator']

    def on_commented(self, f):
        return self.on_effect(f)

    def on_comment(self, f):
        """Only words that count wake a manager. The text itself is read by the manager, not kept here."""
        p = self.project(f['project'])
        if not f['trusted'] or not self.db.value('SELECT 1 FROM issue WHERE project = ? AND number = ? AND open AND trusted', p['id'], f['number']):
            return 'gone'
        before = self.db.row("SELECT count(*) AS n, count(*) - count(handled_at) AS open FROM event WHERE project = ? AND kind = 'comment' AND number = ? AND json_extract(data, '$.comment') = ?", p['id'], f['number'], f['comment'])
        if before['open']:
            return 'known'                 # it will read the newest words anyway
        self.wake(p['id'], 'comment', f'comment:{f["comment"]}:{before["n"]}', number=f['number'], data={'comment': f['comment'], 'author': f['author']})
        return 'taken'

    def unfinished(self, f):
        """The work a fact is about, if it is this project's and not over."""
        return self.db.row('SELECT w.* FROM work w JOIN project p ON p.id = w.project WHERE w.id = ? AND p.name = ? AND w.merged IS NULL AND w.dropped IS NULL', f['work'], f['project'])

    def on_checks(self, f):
        w = self.unfinished(f)
        if not w or w['head'] != f['head']:
            return 'gone'
        mac = self.db.value("SELECT state FROM public WHERE work = ? AND head = ? AND json_type(failed) = 'object'", w['id'], f['head'])
        failed, state = [n for n in f['failed'] if n != 'mac' or 'mac' not in json.loads(w['checks'])], f['state']
        if state == 'failed' and f['failed'] and not failed:
            state = 'running'              # only the Mac: its own check says whose fault that is
        if mac == 'failed' or mac and state != 'failed':
            return 'known'                 # what the Mac said stays
        self.db.write('''INSERT INTO public VALUES (?, ?, ?, ?, (SELECT coalesce(max(id), 0) FROM session)) ON CONFLICT DO UPDATE SET state = excluded.state, failed = excluded.failed''',
                      w['id'], f['head'], state, json.dumps(failed))
        return 'taken'

    def on_pull(self, f):
        """A person merged or closed the pull request. That is their decision: it is done, or it stops."""
        w = self.unfinished(f)
        if not w:
            old = self.db.row('SELECT w.* FROM work w JOIN project p ON p.id = w.project WHERE w.id = ? AND p.name = ? AND w.dropped IS NOT NULL', f['work'], f['project'])
            if old and f['state'] == 'merged':     # work that was given up is in the main version after all: its manager looks again at what replaced it
                for n in self.numbers(old):
                    self.wake(old['project'], 'merged by hand', f'by hand:{old["id"]}:{n}', number=n, data={'was': old['title']})
                self.note(f'A person merged "{old["title"]}", which was dropped.', old['project'], old['id'])
            return 'known'
        s = self.open_session(w['id'])
        if s:
            self.end(s, 'dropped')
        if f['state'] == 'merged':
            self.db.write("UPDATE work SET merged = ?, merged_by = 'person' WHERE id = ?", f['commit'], w['id'])
            self.note('A person merged it on GitHub.', w['project'], w['id'])
        else:
            self.db.write('UPDATE work SET stop = ? WHERE id = ?', 'its pull request was closed on GitHub', w['id'])
        return 'taken'

    def on_stop(self, f):
        """The person stops one job. Its issue stays open and nobody plans it again by itself. A repair is Forge's own: only its project can be stopped."""
        w = self.db.row('SELECT * FROM work WHERE id = ? AND merged IS NULL AND dropped IS NULL', f['work'])
        if not w or w['repairs'] or w['stop']:
            return 'known' if w and w['stop'] else 'gone'
        s = self.open_session(w['id'])
        if s:
            self.end(s, 'dropped')
        self.db.write('UPDATE work SET stop = ? WHERE id = ?', 'you stopped it', w['id'])
        return 'taken'

    def on_strange(self, f):
        """Somebody else changed or deleted Forge's branch. Nothing of it may ever be merged by Forge."""
        w = self.unfinished(f)
        if not w or w['strange'] or w['head'] != f['head']:
            return 'known'
        s = self.open_session(w['id'])
        if s:
            self.end(s, 'dropped')
        self.db.write('UPDATE work SET strange = ? WHERE id = ?', f['found'] or 'deleted', w['id'])
        again = {'text': 'Start it again', 'then': 'The manager plans it again, on a new branch. The changed branch stays as it is.', 'do': 'again'}
        self.ask(f'strange:{w["id"]}', 'strange', w['project'], f'Somebody else changed the branch of "{w["title"]}".', words(f['why'], 1000) + ' Forge stopped this job and will not merge it.',
                 [again, STOP if w['repairs'] else DROP], 0, 'After a day it is started again on a new branch.', works=[w['id']])
        return 'taken'

    def on_trouble(self, f):
        """Something at GitHub that only a person can repair."""
        cause = f'github:{f["why"]}'
        if self.asked_lately(cause):
            return 'known'
        self.ask(cause, 'github', None, 'GitHub does not let Forge work.', words(f['why'], 1000), [{'text': 'I repaired it', 'then': 'Forge tries again by itself.'}, {'text': 'Not now', 'then': 'Forge asks again in a day.'}],
                 0, 'Nothing is merged or read there. Agents finish what they have.', waits=True, data={'project': self.project(f['project'])['id']})
        return 'taken'

    def on_effect(self, f):
        """What became of something the engine wanted."""
        db, e = self.db, self.db.row('SELECT * FROM effect WHERE key = ?', f['key'])
        if not e or e['state'] != 'open':
            return 'known'
        db.write('UPDATE effect SET state = ?, ended_at = ? WHERE id = ?', 'done' if f['ok'] else 'refused', self.t, e['id'])
        if e['kind'] == 'merge':
            if f['ok']:
                db.write("UPDATE work SET merged = ?, merged_on = ?, merged_by = 'forge' WHERE id = ? AND merged IS NULL", f['tip'], f['on'], e['work'])
                self.note('Merged.', e['project'], e['work'])
            db.write('UPDATE project SET tip = ?, tip_version = ? WHERE id = ? AND tip_version < ?', f['tip'], f['version'], e['project'], f['version'])
        if e['kind'] == 'sync' and f['ok']:
            db.write('UPDATE project SET synced_at = ? WHERE id = ?', self.t, e['project'])
            for x in f['issues']:
                self.on_issue(x)
            self.on_tip({'project': f['project'], **f['tip']})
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
            self.turned(False, 'because of signs of a break-in', p['id'])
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
            if q['how'] == 'default' and q['kind'] in ('stuck', 'nobody', 'mac') and f.get('choice') in range(len(json.loads(q['options']))) and self.rule('back'):
                if json.loads(q['data']).keys() & {'later', 'fine'}:
                    return 'known'
                if f['choice'] != q['choice']:
                    self.take_back(q, f['choice'])
                else:                      # the person saw it and leaves it so
                    self.db.write('UPDATE question SET data = json_set(data, ?, 1) WHERE id = ?', '$.fine', q['id'])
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
            p = self.project(f['project'])
            self.db.write('UPDATE project SET state = ? WHERE id = ?', f['state'], p['id'])
            if p['state'] != f['state']:
                self.turned(f['state'] == 'on', BY.get(f.get('by'), 'by hand'), p['id'])
            if f['state'] == 'on':
                last = self.db.row("SELECT kind, id FROM effect WHERE project = ? AND kind IN ('lock', 'unlock') ORDER BY id DESC LIMIT 1", p['id'])
                if last and last['kind'] == 'lock':
                    self.db.add('effect', key=f'unlock:switch:{last["id"]}', project=p['id'], kind='unlock', data={}, made_at=self.t)
        else:
            before = self.db.setting('mode', 'stopped')
            self.db.set('mode', f['state'])
            if before != f['state']:
                self.turned(f['state'] == 'running', BY.get(f.get('by'), 'by hand'))
        return 'taken'

    def on_began(self, f):
        """The program started, with this version of Forge."""
        self.note(f'Forge started with version {f["version"]}.', code='version')
        return 'taken'

    def model_is(self, name, state):
        self.note(f'{name.capitalize()} ' + {'ok': 'can work again', 'limit': 'reached its limit', 'signed out': 'is signed out'}[state] + '.', code=f'model {state}')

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
