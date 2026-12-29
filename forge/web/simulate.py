"""An invented shop for the screens: the real engine and its rules, with simulated agents, projects and GitHub.

The person is real: whoever sits at the page answers the questions.
"""
import json
import time

from simulation.world import DAY, H, World

from .picture import take
from .server import Host

NAMES = {'Manager of atlas': 'Maud', 'Manager of pocket': 'Otis', 'Manager of letters': 'Pip', 'Tests 1': 'Tick', 'Tests 2': 'Tock'}
MEMORY = {'Ember': 14, 'Pixel': 14, 'Bolt': 6, 'Juno': 12, 'Cleo': 4, 'Dash': 3, 'Iris': 2, 'Rune': 2, 'Kit': 3, 'Moss': 2, 'Flint': 2, 'Hoot': 2, 'Tests 1': 3, 'Tests 2': 3}      # GB
SPEEDS = (1, 4, 20)              # minutes in the shop for each second here
OPENS = 13 * H
AWAY = 60                        # seconds without a page before the shop waits

FINDINGS = {'code': ['a test is missing', 'an old link stops working', 'an empty list gives an error'], 'privacy': ['an address shows up in the logs'],
            'security': ['a search could show another team\u2019s reports'], 'tryout': ['the button is off the screen on a phone'], 'simulator': ['the text is cut off on a small iPhone']}

# minute, project, title, why, size in minutes, and what is special
MORNING = [
    (0, 'atlas', 'Undo delete', 'Someone lost a report last week.', 35, {}),
    (4, 'pocket', 'Quiet hours', 'Notifications wake people at night.', 50, {'needs': ['ios'], 'checks': ['simulator']}),
    (9, 'atlas', 'Clear dates', 'Some dates were in American order.', 25, {}),
    (40, 'letters', 'Shorter emails', 'Few people read to the end.', 20, {}),
    (55, 'pocket', 'Dark icon', 'It matches the rest of the phone.', 30, {'needs': ['ios'], 'checks': ['simulator']}),
    (70, 'atlas', 'Team colors', 'Teams look alike in the list.', 45, {'checks': ['tryout']}),
    (120, 'atlas', 'New footer', 'Three links in the old one were dead.', 25, {}),
    (170, 'pocket', 'Photo sizes', 'Large photos make the app slow.', 55, {'needs': ['ios'], 'checks': ['simulator']}),
    (195, 'atlas', 'Email digest', 'People open the site only to see what changed.', 60, {'checks': ['privacy']}),
    (222, 'atlas', 'Clearer errors', 'Most questions from people start with an error that says nothing.', 70, {'twice': True}),
    (225, 'atlas', 'Faster search', 'Searches were slow four nights in a row.', 75, {'checks': ['privacy', 'security']}),
    (231, 'atlas', 'Remember filters', 'People set the same filters every morning.', 55, {'after_title': 'Saved views'}),
    (236, 'pocket', 'Bigger text', 'Two people could not read the lock screen.', 45, {'needs': ['ios'], 'checks': ['simulator'], 'after_title': 'iPad layout'}),
    (240, 'atlas', 'Sort columns', 'Long tables are hard to read.', 50, {}),
    (243, 'letters', 'Broken link', 'The link in the welcome mail goes nowhere.', 15, {}),
    (246, 'atlas', 'New menu', 'Nobody found the settings.', 60, {'checks': ['tryout']}),
    (249, 'atlas', 'Export to CSV', 'Four people copy tables by hand every week.', 65, {}),
    (252, 'pocket', 'Share button', 'People send screenshots instead.', 40, {'needs': ['ios'], 'checks': ['simulator']}),
    (255, 'atlas', 'Bigger buttons', 'They are hard to hit on a phone.', 30, {'checks': ['tryout']}),
    (258, 'atlas', 'Short links', 'Long links break in chat.', 40, {}),
    (261, 'atlas', 'Copy a report', 'People rebuild the same report every month.', 45, {}),
    (264, 'pocket', 'Find friends', 'It reads the address book, so privacy is looked at too.', 50, {'needs': ['ios'], 'checks': ['privacy']}),
    (267, 'atlas', 'Print layout', 'The last column is cut off on paper.', 35, {}),
    (270, 'atlas', 'Login timeout', 'People lose their text when they are signed out.', 40, {'ask': {'text': 'How long may people stay signed in?', 'why': 'Shorter is safer, longer is easier. Most sites like this one use a day.',
        'options': [{'text': 'One day', 'then': 'People sign in once a day.'}, {'text': '30 days', 'then': 'People sign in once a month.'}]}}),
    (285, 'atlas', 'Smaller images', 'The home page loads 4 MB of pictures.', 30, {'ask': {'final': True, 'text': 'Throw away the large original pictures?', 'why': 'It saves 40 GB, but it cannot be undone.',
        'options': [{'text': 'Throw them away', 'then': 'The originals are removed when this job is done.'}, {'text': 'Keep them', 'then': 'The job is not done.'}]}}),
    (330, 'atlas', 'Faster charts', 'Charts froze on large reports.', 30, {'breaks': True}),
    (350, 'pocket', 'Swipe to delete', 'People expect it.', 35, {'needs': ['ios'], 'checks': ['simulator']}),
    (365, 'letters', 'Unsubscribe page', 'It asks for a password, and nobody has one.', 20, {'checks': ['privacy']}),
    (390, 'atlas', 'Orders are refused', 'Nobody can pay since a few minutes.', 15, {'urgent': True}),
    (420, 'atlas', 'Drag to reorder', 'Asked for by four people.', 50, {'checks': ['tryout']}),
    (450, 'pocket', 'Widget', 'Asked for by five people.', 60, {'needs': ['ios'], 'checks': ['simulator']}),
    (470, 'atlas', 'Empty pages', 'A new team sees a blank page.', 30, {'checks': ['tryout']}),
]
LATER = ['Search by date', 'Export to a table', 'Fewer notices', 'Shared folders', 'Better pictures', 'Weekly summary', 'Keyboard keys', 'Shorter sign-up', 'Larger margins', 'Faster start', 'Clear history', 'Team names',
         'Softer sounds', 'Invite by link', 'Two languages', 'Safer passwords', 'Month view', 'Pin a note', 'Round prices', 'Copy a table']


class Shop(World):
    """The simulated world, with names a person would use and a real person at the inbox."""

    def __init__(self, seed=7, **more):
        self.named, self.said = {}, {}
        super().__init__(seed, **more)
        self.person = False
        now = time.localtime()
        self.start_at = time.mktime((now.tm_year, now.tm_mon, now.tm_mday, 0, 0, 0, 0, 0, -1))
        with self.db.together():
            for name, new in NAMES.items():
                self.db.write('UPDATE agent SET name = ? WHERE name = ?', new, name)
            for name, size in MEMORY.items():
                self.db.write('UPDATE agent SET memory_mb = ? WHERE name = ?', size * 1024, NAMES.get(name, name))
            self.db.write("UPDATE agent SET memory_mb = 2048 WHERE role = 'manager'")
        self.memory = {NAMES.get(n, n): MEMORY.get(n, 2) for n in self.memory}
        for m, p, title, why, size, more in MORNING:
            self.at(8 * H + m, self.wish, p, title, why, size, more)
        self.at(8 * H + 410, self.model_away, 'codex', 40)
        self.at(8 * H + 480, self.model_away, 'claude')
        self.at(8 * H + 380, self.close, 'Print layout')
        for day in range(1, 60):
            self.at(day * DAY + 6 * H, self.fill, day)
            self.at(day * DAY - 23 * H, self.found.append, {'key': f'slow-{day}', 'title': f'Slow page, night {day}'})

    def wish(self, p, title, why, size, more):
        more = dict(more)
        ask, second = more.pop('ask', None), more.pop('after_title', None)
        first = {'size': size, 'title': title, 'why': why, 'fail': .25, **more}
        parts = [first, {**first, 'title': second, 'why': f'It builds on {title}.', 'after': 0, 'size': size * .6}] if second else [first]
        self.named[(p, len(self.issues[p]) + 1)] = title
        self.issue(p, size, ask=ask, parts=parts)

    def fill(self, day):
        """Every later day brings a dozen wishes."""
        for i in range(12):
            title = LATER[(day * 7 + i * 3) % len(LATER)] + (f' {day}' if day > 1 else '')
            p = ('atlas', 'pocket', 'letters', 'atlas')[i % 4]
            more = {'needs': ['ios'], 'checks': ['simulator']} if p == 'pocket' else {'checks': ['tryout']} if i % 3 == 0 else {}
            if i == 5:
                more['breaks'] = True
            self.at(self.now + 60 + i * 45 + 30 * self.rnd.random(), self.wish, p, title, 'People asked for it.', 25 + 45 * self.rnd.random(), more)

    def close(self, title):
        for (p, n), name in self.named.items():
            if name == title and self.issues[p][n]['open']:
                self.change(p, n, open=False)

    def hook(self, p, n):
        self.issues[p][n]['title'] = self.named.get((p, n), self.issues[p][n]['title'])
        super().hook(p, n)

    def do_issue(self, c):
        self.named[(c['project'], len(self.issues[c['project']]) + 1)] = c['title']
        return super().do_issue(c)

    def do_manage(self, c):
        out = super().do_manage(c)
        if not isinstance(out.get('ask'), list):
            return out
        for x in out['works']:
            spec, number = self.specs.pop(x['title']), x['issues'][0]
            wanted = title = spec.get('title') or self.named.get((c['project'], number)) or x['title']
            n = 1
            while title in self.specs or title in ('Repair the main version', 'Repair the failed release'):
                n += 1
                title = f'{wanted}, part {n}'
            self.specs[title] = spec
            x.update(title=title, why=spec.get('why', 'Found by the nightly look at the logs.'))
        for x in out['ask']:
            ask = self.issues[c['project']][x['number']]['ask']
            for option, better in zip(x['options'], ask['options']):
                option.update(better)
            x['why'] = ask['why']
            x['advice'] = 1 if x['final'] else 0
        return out

    def do_check(self, c):
        out = super().do_check(c)
        if out.get('passed') is False:
            out['findings'][0]['problem'] = self.rnd.choice(FINDINGS.get(c['about'], ['something is missing'])).capitalize() + '.'
        return out

    # ---- the real person

    def tell_now(self, fact):
        """What the person did reaches the engine at once, also while the clock stands still. What they do outside happens too."""
        q = self.db.row('SELECT * FROM question WHERE id = ?', fact['question']) if fact['kind'] == 'answer' else None
        out = self.call('report', fact)
        if q is not None and out == 'taken' and fact.get('choice') is not None:
            option = json.loads(q['options'])[fact['choice']]
            if option.get('do') == 'signed in':
                self.model_back(json.loads(q['data'])['model'])
            elif q['kind'] == 'machine' and fact['choice'] == 0:
                for m in self.machines.values():
                    m.update(up=True, disk=min(m['disk'], .4))
        self.at(self.now, lambda: None)
        self.run(self.now)
        return out


def essence(picture):
    """What happened, without the clock and the minutes that only count on."""
    return ([(j['id'], j['room'], j['on'], j['ask'], j['going'], j['broke']) for j in picture['jobs']], [(a['id'], a['project'], a['job'], a['busy'], a['away']) for a in picture['agents']],
            [q['id'] for q in picture['questions']], [s['id'] for s in picture['shipped']], [(p['id'], p['state']) for p in picture['projects']], picture['running'])


class Simulation(Host):
    PAUSE = .1

    def __init__(self, seed=7, opens=OPENS, playing=True):
        super().__init__()
        self.seed, self.opens, self.playing, self.speed, self.mark, self.seen = seed, opens, playing, SPEEDS[0], None, 0

    def open(self):
        self.world = Shop(self.seed)
        self.db = self.world.db
        self.world.run(self.opens)

    def extra(self):
        return {'sim': {'playing': self.playing, 'speed': self.speed}, 'ready': None}

    def tick(self):
        now, self.mark, before = time.monotonic(), time.monotonic(), self.mark
        if self.watching:
            self.seen = now
        if before is None or not self.playing or now - self.seen > AWAY:
            return
        self.world.run(self.world.now + min(1, now - before) * self.speed)
        self.publish()

    def do(self, ask):
        if ask['do'] == 'play':
            self.playing, self.mark = ask['on'] is True, None
        elif ask['do'] == 'speed':
            self.speed = SPEEDS[(SPEEDS.index(self.speed) + 1) % len(SPEEDS)]
        elif ask['do'] == 'step':
            self.playing = False
            self.step()
        else:
            return super().do(ask)
        return 'taken'

    def step(self, most=3000):
        """On to the next thing that happens."""
        before = essence(take(self.db))
        for _ in range(most):
            self.world.run(self.world.queue[0][0])
            if essence(take(self.db)) != before:
                return

    def tell(self, fact):
        return self.world.tell_now(fact)
