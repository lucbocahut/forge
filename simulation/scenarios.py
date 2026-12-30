"""What may happen to the shop. Each scenario prepares a world and may return a test of how it went (a list of complaints).

Every scenario must also end with nothing stuck, nothing lost and no broken promise; see World.verdict.
"""
import json

from forge.engine.account import account

from .world import DAY, H, PROJECTS, World

ALL = []


def scenario(name, days=2, **world):
    def keep(f):
        ALL.append((name, f, days, world))
        return f
    return keep


def play(index, seed=0, without=(), **more):
    """Returns the world and every complaint."""
    name, prepare, days, options = ALL[index]
    w = World(seed, without, **{**options, **more.pop('world', {})})
    for k, v in more.items():
        setattr(w, k, v)
    test = prepare(w)
    w.run(days * DAY)
    bad = w.settle()
    if not bad:                                # still at rest a while later
        w.run(w.now + 6 * H)
        bad = w.verdict()
    return w, bad + (test() if test else []) + w.accounts()


MIX = [('atlas', 30), ('atlas', 12), ('pocket', 45), ('letters', 20), ('atlas', 60), ('pocket', 25)]


def day(w, n=12, start=8 * H, gap=40, **spec):
    for i in range(n):
        p, size = MIX[i % 6]
        w.at(start + i * gap, lambda p=p, size=size, i=i: w.issue(p, size, checks=['tryout'] if i % 4 == 1 else ['privacy', 'security'] if i % 5 == 4 else [], **spec))


def asked(w, kind=None):
    return w.db.all('SELECT * FROM question WHERE ? IS NULL OR kind = ? ORDER BY id', kind, kind)


def count(w, sql, *values):
    return w.db.value('SELECT count(*) FROM ' + sql, *values)


def say(**wrong):
    return [k.replace('_', ' ') for k, v in wrong.items() if v]


def took(w, p, n):
    """Minutes from the wish until its last work shipped."""
    i = w.issues[p][n]
    return max(w.shipped_at.get(x, 99999) for x in i['works'] if w.db.value('SELECT merged FROM work WHERE id = ?', x)) - i['at'] if i['works'] else 99999


# ---- work

@scenario('A normal day')
def _(w):
    day(w)
    return lambda: say(asked_something=asked(w))


@scenario('A busy week, 90 jobs', 6)
def _(w):
    for d in range(5):
        day(w, 18, 8 * H + d * DAY, 25)
    return lambda: say(asked_too_much=len(asked(w)) > 3)


@scenario('An urgent bug while everyone is busy')
def _(w):
    for k in range(16):
        w.at(8 * H + k, w.issue, 'atlas', 200)
    w.at(9 * H, lambda: setattr(w, 'n', w.issue('atlas', 20, urgent=True, fail=0)))
    return lambda: say(urgent_took_too_long=took(w, 'atlas', w.n) > 75)


@scenario('An urgent bug behind a long queue')
def _(w):
    for k in range(40):
        w.at(8 * H + k / 10, w.issue, 'atlas', 30)
    w.at(9 * H, lambda: setattr(w, 'n', w.issue('pocket', 20, urgent=True, fail=0)))
    return lambda: say(urgent_waited_in_line=took(w, 'pocket', w.n) > 120)


@scenario('Three urgent bugs that only one agent can repair')
def _(w):
    for k in range(16):
        w.at(8 * H + k, w.issue, 'atlas', 100)
    for k in range(3):
        w.at(9 * H + k, lambda: w.issue('atlas', 20, urgent=True, needs=['big'], fail=0))
    return lambda: say(paused_for_nothing=count(w, "session WHERE ending = 'paused'") > 3)


@scenario('One big job needs a third of the memory')
def _(w):
    day(w, 30, 8 * H, 12)
    w.at(9 * H, lambda: setattr(w, 'n', w.issue('atlas', 90, needs=['big'])))
    return lambda: say(big_job_starved=took(w, 'atlas', w.n) > 600)


@scenario('Six jobs change the same files')
def _(w):
    for i in range(6):
        w.at(8 * H + i, w.issue, 'atlas', 30)
        w.at(8 * H + i + .5, lambda: w.issues['atlas'][len(w.issues['atlas'])]['parts'][0].update(area='menu'))


@scenario('Two jobs wait for each other')
def _(w):
    w.at(9 * H, lambda: w.issue('atlas', parts=[{'size': 20, 'after': 1}, {'size': 20, 'after': 0}]))
    day(w, 4)


@scenario('A job waits for one that is dropped', 4)
def _(w):
    w.picks = lambda q, options: len(options) - 1
    w.at(9 * H, lambda: w.issue('atlas', parts=[{'size': 20, 'impossible': True}, {'size': 20, 'after': 0}]))


@scenario('Someone closes the issue halfway')
def _(w):
    day(w, 4)
    w.at(8 * H + 25, lambda: w.change('atlas', 1, open=False))
    return lambda: say(made_anyway=count(w, 'work w JOIN work_issue i ON i.work = w.id WHERE i.project = 1 AND i.number = 1 AND w.merged IS NOT NULL'))


@scenario('An issue changes, closes and opens again while in work')
def _(w):
    n = []
    w.at(8 * H, lambda: n.append(w.issue('atlas', 60)))
    w.at(8 * H + 20, lambda: w.change('atlas', 1, text_hash='b'))
    w.at(8 * H + 40, lambda: w.change('atlas', 1, open=False))
    w.at(8 * H + 41, lambda: w.change('atlas', 1, open=True))


@scenario('Small jobs without end, and one that needs a lot of room', 2)
def _(w):
    for k in range(60):
        w.at(8 * H + k * 8, lambda: w.issue('atlas', 35, checks=['tryout', 'security']))
    w.at(9 * H, lambda: setattr(w, 'n', w.issue('atlas', 40, needs=['big'], fail=0)))
    return lambda: say(large_job_waited_too_long=took(w, 'atlas', w.n) > 10 * H)


@scenario('An unimportant project behind a busy one', 5)
def _(w):
    for k in range(48):
        w.at(8 * H + k * 130, lambda: w.issue('atlas', 170, needs=['big'], fail=0))
    w.at(9 * H, lambda: setattr(w, 'n', w.issue('letters', 20, needs=['big'], fail=0)))
    return lambda: say(waited_for_days=took(w, 'letters', w.n) > 4 * DAY)


@scenario('No agent can do it', 3)
def _(w):
    w.at(9 * H, lambda: w.issue('atlas', 20, needs=['a mainframe']))
    return lambda: say(nobody_was_told=not asked(w))


# ---- failures

@scenario('A builder crashes')
def _(w):
    day(w)
    w.at(8 * H + 25, lambda: w.crash_some(task='build'))
    return lambda: say(lost_the_saved_point=count(w, "session s WHERE task = 'build' AND continues IS NOT NULL") < 1, noticed_late=count(w, "session WHERE ending = 'quiet'"))


@scenario('An agent hangs without a word')
def _(w):
    day(w)
    w.at(8 * H + 15, lambda: w.hang_some(task='build'))


@scenario('An agent goes round in circles')
def _(w):
    w.at(8 * H, w.issue, 'atlas', 30)
    w.at(8 * H + 20, lambda: [c.update(ends=1e9) for c in w.running(task='build')])
    return lambda: say(ran_for_hours=count(w, 'session WHERE minutes > 300'))


@scenario('The server restarts in the middle of everything')
def _(w):
    day(w, 18, 8 * H, 10)
    w.at(10 * H, w.machine_off, w.home, 6)
    return lambda: say(blamed_the_work=count(w, "session WHERE ending IN ('quiet', 'lost')"), asked_something=asked(w))


@scenario('The server restarts five times in a day')
def _(w):
    day(w, 12, 8 * H, 10)
    for k in range(5):
        w.at(9 * H + 50 * k, w.machine_off, w.home, 4)
    killed = lambda: max(sum(b['result'] == 'machine' for b in builds) for builds in w.builds.values())        # a commit whose Mac build was hit again and again is worth a question
    return lambda: say(asked_something=[q for q in asked(w) if q['kind'] != 'mac'], blamed_the_mac_too_soon=asked(w, 'mac') and killed() < 4)


@scenario('A job that can never pass review', 4)
def _(w):
    day(w, 4)
    w.at(9 * H, lambda: setattr(w, 'n', w.issue('atlas', 30, impossible=True)))
    return lambda: say(never_asked=not asked(w, 'stuck'), too_many_tries=count(w, "session s JOIN work_issue i ON i.work = s.work WHERE i.project = 1 AND i.number = ? AND task = 'build' AND s.work = ?", w.n, w.issues['atlas'][w.n]['works'][0]) > 8,
                       manager_not_first=count(w, "event e JOIN question q ON q.kind = 'stuck' WHERE e.kind = 'failed' AND e.handled_at < q.asked_at") < 7)


def held(w):
    """How many minutes each question about a job that failed too often was open."""
    return [(q['ended_at'] - q['asked_at']) / 60 for q in asked(w, 'stuck') if q['ended_at']]


@scenario('A job is stuck at night', 2)
def _(w):
    w.at(21 * H, lambda: w.issue('atlas', 30, impossible=True))
    morning = []
    w.at(DAY + 8 * H, lambda: morning.extend(q['how'] for q in asked(w, 'stuck')))
    return lambda: say(never_asked=not morning, waited_for_the_morning=set(morning) != {'default'}, not_an_hour=[m for m in held(w) if not 59 <= m <= 67],
                       neither_merged_nor_dropped=[r[0] for r in w.db.all('SELECT title FROM work WHERE merged IS NULL AND dropped IS NULL')], closed_without_a_merge=not w.merged and not w.issues['atlas'][1]['open'])


@scenario('The main branch cannot be repaired, and nobody answers', 5)
def _(w):
    w.person = False
    w.at(9 * H, lambda: w.push('atlas', broken=True))
    w.no_repair = True

    def possible():
        w.no_repair = False
        for spec in w.specs.values():
            spec['impossible'] = False
    w.at(3 * DAY, possible)
    return lambda: say(never_asked=len(held(w)) < 3, first_two=[round(m) for m in held(w)[:2] if m > 67], without_end=[round(m) for m in held(w)[2:] if m < 1439])


@scenario('The person wants the other thing after all', 3)
def _(w):
    w.person = False
    w.at(9 * H, lambda: w.issue('atlas', 30, impossible=True, splits=99))
    said, before = [], []

    def later():
        q = w.db.row("SELECT * FROM question WHERE kind = 'stuck' AND how = 'default'")
        if not q or w.clock() - q['ended_at'] < 40 * 60:          # the smaller jobs are under way
            return w.at(w.now + 1, later)
        before.append(count(w, 'work WHERE merged IS NULL AND dropped IS NULL'))
        said.append(q['id'])
        w.tell(kind='answer', question=q['id'], choice=1)          # drop it
    w.at(9 * H, later)
    return lambda: say(nothing_to_take_back=not said or not before[0], not_noted=said and w.db.value("SELECT json_extract(data, '$.later') FROM question WHERE id = ?", said[0]) != 1,
                       went_on=count(w, "work WHERE merged IS NULL AND dropped IS NULL"), asked_again=len(asked(w, 'stuck')) != 1, issue_closed=not w.issues['atlas'][1]['open'])


@scenario('A job that stays impossible when made smaller', 8)
def _(w):
    w.at(9 * H, lambda: w.issue('atlas', 30, impossible=True, splits=99))


def evening(w):
    """Two jobs as they really were: one whose words name a commit that no builder can see, and one that is sent back four times, each time closer."""
    w.at(9 * H, lambda: w.issue('pocket', 20, fail=0, blind=True, rounds=2))
    w.at(9 * H, lambda: w.issue('atlas', 20, fail=0, rounds=5))


@scenario('An evening with a blocked job and one that comes closer each time')
def _(w):
    evening(w)
    reason = lambda: count(w, "history WHERE did LIKE 'It could not go on: The commit in the assignment is not here.%older commit'")
    lost = lambda: count(w, "session s WHERE task = 'build' AND head IS NULL AND EXISTS (SELECT 1 FROM session o WHERE o.work = s.work AND o.id < s.id AND o.made IS NOT NULL)")
    return lambda: say(asked_the_person=asked(w), not_shipped=len(w.merged) != 2, put_a_commit_aside=lost(), no_reason=not reason(), causes={r[0]: r[1] for r in w.db.all("SELECT json_extract(data, '$.cause'), count(*) FROM event WHERE kind = 'failed' GROUP BY 1")} != {'lacks something': 1, 'finding': 5})


@scenario('An evening begun with a version that did not tell the manager')
def _(w):
    now, w.person = w.without, False
    w.without = w.engine.without = frozenset(now) | {'each', 'sound'}
    evening(w)
    then = []

    def update():                                              # both failed twice, and somebody is at work on one
        running = w.db.all("SELECT id, work FROM session WHERE task = 'build' AND project = 1 AND ended_at IS NULL")
        if running and count(w, "verdict WHERE NOT passed") >= 2:
            then.append((running[-1]['id'], running[-1]['work'], w.db.value('SELECT head FROM work WHERE id = ?', running[-1]['work'])))
            w.without = w.engine.without = frozenset(now)
        else:
            w.at(w.now + 1, update)
    w.at(9 * H + 30, update)
    first = lambda: w.db.value("SELECT min(started_at) FROM session WHERE task = 'manage' AND id IN (SELECT session FROM event WHERE kind = 'failed' AND work = ?)", then[0][1])
    return lambda: say(never_began=not then, cut_off=w.db.value('SELECT ending FROM session WHERE id = ?', then[0][0]) != 'done', manager_not_told=not first() or first() < w.db.value('SELECT ended_at FROM session WHERE id = ?', then[0][0]),
                       commit_lost=count(w, "session s WHERE task = 'build' AND id > ? AND head IS NULL AND EXISTS (SELECT 1 FROM session o WHERE o.work = s.work AND o.id < s.id AND o.made IS NOT NULL)", then[0][0]), asked_something=asked(w), not_shipped=len(w.merged) != 2)


@scenario('A job is described wrongly')
def _(w):
    w.at(9 * H, lambda: w.issue('atlas', 20, fail=0, astray=True))
    return lambda: say(tried_the_same_again=built(w) != 2, no_new_words=w.db.value('SELECT why FROM work') != 'Everything that matters, in words.', no_cause=not count(w, "history WHERE did = 'Why it failed (finding): It was like that.'"),
                       asked_something=asked(w), not_shipped=len(w.merged) != 1)


@scenario('No agent here is right for the job')
def _(w):
    for k in (0, 1):
        w.at(9 * H + k, lambda: w.issue('atlas', 20, fail=0, ability='a drawing tool'))
    before = []

    def learn():
        before.append((built(w), len(asked(w)), len(asked(w, 'nobody')), len(w.merged)))
        w.db.write("UPDATE agent SET can = json_insert(can, '$[#]', 'a drawing tool') WHERE role = 'builder'")
    w.at(3 * DAY, learn)
    w.person = False
    return lambda: say(burned_tries=before[0][0] != 2, not_one_question=before[0][1:3] != (1, 1), did_not_rest=before[0][3], still_there=count(w, 'question WHERE ended_at IS NULL'), not_shipped=len(w.merged) != 2)


@scenario('The manager says nothing about a failure', 2)
def _(w):
    w.at(9 * H, lambda: w.issue('atlas', 20, fail=0, rounds=3))

    def hang():
        if not w.merged:                   # afterwards it is needed: only it can say that nothing is missing
            w.hang_some(9, task='manage')
            w.at(w.now + 1, hang)
    w.at(9 * H + 15, hang)
    return lambda: say(stood_still=took(w, 'atlas', 1) > 5 * H, manager_answered=count(w, "event WHERE kind = 'failed' AND session IS NOT NULL"), asked_something=asked(w), not_shipped=len(w.merged) != 1)


@scenario('Every container of the machine is gone at once')
def _(w):
    for k in range(4):
        w.at(9 * H + k, lambda: w.issue('atlas', 40, fail=0))
    lost = []

    def kill():
        if len(w.running(task='build')) > 2:
            lost.append(len(w.running(task='build')))
            w.crash_some(task='build')
        else:
            w.at(w.now + 1, kill)
    w.at(9 * H + 15, kill)
    return lambda: say(nothing_lost=not lost, manager_not_told_once=count(w, "session WHERE id IN (SELECT session FROM event WHERE json_extract(data, '$.cause') = 'machine')") != 1,
                       not_every_work=count(w, "event WHERE json_extract(data, '$.cause') = 'machine'") != lost[0], blamed_a_builder=count(w, "session s WHERE task = 'build' AND EXISTS (SELECT 1 FROM session o WHERE o.work = s.work AND o.id < s.id AND o.task = 'build' AND o.agent <> s.agent)"), asked_something=asked(w))


def told(w):
    """What the manager read about each stuck job, when its session began, and how many minutes after the failure that was."""
    return [(json.loads(e['data']), (w.db.value('SELECT started_at FROM session WHERE fence = ?', c['fence']) - w.db.value('SELECT at FROM event WHERE id = ?', e['id'])) / 60)
            for c in w.seen.values() for e in c['events'] if e['kind'] == 'failed']


@scenario('An iPhone job fails while the Mac is away')
def _(w):
    w.at(8 * H, lambda: w.issue('pocket', 20, fail=0, first='code'))

    def look():
        if built(w):
            w.mac_free = w.now + 5 * H                         # it takes no build for so long
        else:
            w.at(w.now + 1, look)
    w.at(8 * H, look)
    return lambda: say(not_once=len(told(w)) != 1, waited_for_the_mac=any(minutes > 2 for _, minutes in told(w)), claimed_to_know=[more['mac_build'] for more, _ in told(w)] != ['not known'], asked_something=asked(w), not_shipped=len(w.merged) != 1)


@scenario('A builder is blocked whatever the manager says', 8)
def _(w):
    w.at(9 * H, lambda: w.issue('atlas', 20, fail=0, blind='always'))
    return lambda: say(never_asked=not asked(w, 'stuck'), wrong_words=not count(w, "question WHERE text LIKE '%lack something%' AND why LIKE 'Missing: the older commit.%'"), went_on_and_on=count(w, "session WHERE task = 'build' AND work = 1") > 8)


@scenario('A manager that only ever cuts into pieces', 8)
def _(w):
    w.ways = ('split',)
    w.at(9 * H, lambda: w.issue('atlas', 30, impossible=True, splits=99))
    first = lambda: asked(w, 'stuck')[0]['asked_at']
    return lambda: say(never_asked=not asked(w, 'stuck'), asked_too_early=len(w.issues['atlas'][1]['works']) < 3, too_many_pieces=count(w, 'work WHERE made_at <= ?', first()) > 9 or len(w.issues['atlas'][1]['works']) > 25,
                       asked_for_each_piece=len(asked(w, 'stuck')) * 4 > len(w.issues['atlas'][1]['works']))


@scenario('A part is merged, and the other fails once', 3)
def _(w):
    w.at(9 * H, lambda: w.issue('atlas', 20, impossible=True, patience=7, pieces=[{'size': 8, 'fail': 0}, {'size': 50, 'fail': 0, 'first': 'code'}]))
    return lambda: say(asked_too_early=asked(w), not_cut=len(w.issues['atlas'][1]['works']) != 3, not_merged=len(w.merged) != 2)


@scenario('Tiny pieces are merged, and the hard one never works', 8)
def _(w):
    hard = {'size': 12, 'impossible': True, 'patience': 3}
    hard['pieces'] = [{'size': 5, 'fail': 0}, hard]
    w.at(9 * H, lambda: w.issue('atlas', **hard))
    first = lambda: asked(w, 'stuck')[0]['asked_at']
    return lambda: say(never_asked=not asked(w, 'stuck'), asked_too_early=count(w, "event WHERE kind = 'failed' AND at <= ?", first()) < 8, asked_too_late=count(w, "event WHERE kind = 'failed' AND at <= ?", first()) > 16, nothing_merged=not w.merged)


@scenario('A part is merged while the same job fails again and again', 3)
def _(w):
    w.at(9 * H, lambda: w.issue('atlas', parts=[{'size': 20, 'impossible': True, 'patience': 99}, {'size': 150, 'fail': 0}]))
    first = lambda: asked(w, 'stuck')[0]['asked_at']
    return lambda: say(never_asked=not asked(w, 'stuck'), too_late=count(w, "event WHERE kind = 'failed' AND at <= ?", first()) > 8, not_merged_before=not count(w, "effect WHERE kind = 'merge' AND state = 'done' AND ended_at < ?", first()))


@scenario('A job only one model can do')
def _(w):
    for k, m in enumerate(('claude', 'codex')):
        w.at(9 * H + k, lambda m=m: w.issue('atlas', 30, hard_for=m, fail=0))
    return lambda: say(needed_the_person=asked(w))


@scenario('A job that kills its container every time', 4)
def _(w):
    w.at(9 * H, lambda: w.issue('atlas', 30))

    def kill():
        if w.now < 3 * DAY:
            w.crash_some(task='build', project='atlas')
            w.at(w.now + 7, kill)
    w.at(9 * H + 10, kill)
    return lambda: say(never_asked=not asked(w, 'stuck'), tried_all_night=count(w, 'session') > 80)


@scenario('Tests that fail at random, one in five')
def _(w):
    w.flaky = .2
    day(w, 18)
    sent = lambda: sum('test' not in w.heads[r[0]]['bugs'] for r in w.db.all("SELECT head FROM verdict WHERE name = 'test' AND NOT passed AND counts"))      # not those that are really broken
    once = "verdict v WHERE v.name = 'test' AND NOT v.passed AND v.counts AND (SELECT count(*) FROM trial t WHERE t.head = v.head AND t.result = 'failed') < 2"
    return lambda: say(sent_back_for_nothing=sent() > 4, sent_back_after_one_failure=count(w, once))


@scenario('The main version itself is broken')
def _(w):
    day(w, 12)
    w.at(8 * H + 50, w.push, 'atlas', )
    w.at(9 * H, lambda: w.push('atlas', broken=True))
    return lambda: say(sent_back_for_nothing=count(w, "verdict WHERE name = 'test' AND NOT passed AND counts") > 6, not_one_repair=count(w, "work WHERE repairs = 'main'") != 1)


@scenario('The main version breaks and somebody else repairs it')
def _(w):
    day(w, 4)
    w.at(12 * H, lambda: w.push('atlas', broken=True))
    w.at(12 * H + 25, lambda: w.push('atlas', broken=False))


@scenario('The disk fills up', 4)
def _(w):
    w.grows = .02
    for d in range(3):
        day(w, 18, 8 * H + DAY * d)
    return lambda: say(disk_was_full=w.machines['linux']['disk'] >= .97 or asked(w, 'machine'))


@scenario('The disk fills up while GitHub takes no results', 3)
def _(w):
    for k in range(10):
        w.at(8 * H + 20 * k, lambda: w.issue('atlas', 20, fail=0))
    w.at(9 * H + 30, setattr, w, 'takes', False)
    for n in (5, 6, 7):                          # dropped while their results wait for GitHub
        w.at(13 * H, w.change, 'atlas', n)
        w.at(13 * H, lambda n=n: w.change('atlas', n, open=False))
    w.at(13 * H + 10, lambda: w.machines['linux'].update(disk=.93))
    seen = []
    w.at(14 * H, lambda: seen.append((count(w, "effect WHERE kind = 'publish' AND state = 'open'"), count(w, 'work WHERE dropped IS NOT NULL'), count(w, "effect WHERE kind = 'clean' AND state = 'done'"))))
    w.at(15 * H, setattr, w, 'takes', True)
    w.at(16 * H, lambda: w.machines['linux'].update(disk=.93))
    return lambda: say(nothing_was_waiting=not all(seen[0]), never_answered=count(w, "effect WHERE kind = 'publish' AND state = 'open'"),
                       dropped_ones_stay=len({f for f in w.kept if w.db.value('SELECT w.dropped FROM session s JOIN work w ON w.id = s.work JOIN machine m ON m.id = s.machine WHERE s.fence = ? AND m.name = ?', f, 'linux')}))


@scenario('A session that never began is cleaned with its work')
def _(w):
    w.at(8 * H - 1, w.machines['mac'].update, {'up': False})          # and nobody has noticed yet
    w.at(8 * H, lambda: w.issue('pocket', 20, fail=0, needs=['ios']))
    w.at(9 * H, w.machines['mac'].update, {'up': True})
    w.at(20 * H, w.machines['mac'].update, {'disk': .93})
    never = lambda: [r[0] for r in w.db.all("SELECT fence FROM session WHERE task = 'build'") if r[0] not in w.seen]
    return lambda: say(all_began=not never(), not_cleaned=not count(w, "effect e, json_each(e.data, '$.results') f WHERE e.kind = 'clean' AND e.state = 'done' AND f.value = ?", *never()[:1] or ['']))


@scenario('The packages of the main version change')
def _(w):
    day(w, 8)
    w.at(9 * H, lambda: w.issue('atlas', 20, packages=True, fail=0))
    made = lambda: [x for x in w.packages if x[1] == 'atlas']
    return lambda: say(made_more_than_once=len(made()) != len(set(made())), not_made_again=len(made()) != 2)


@scenario('The packages cannot be installed')
def _(w):
    w.install_fails = True
    day(w, 8)
    return lambda: say(tried_for_ever=w.db.value("SELECT max(n) FROM (SELECT count(*) AS n FROM session WHERE task = 'ready' GROUP BY project, about, machine)") > 4, asked_something=asked(w))


# ---- the Mac

def kinds(w, kind):
    return count(w, 'effect WHERE kind = ?', kind)


def built(w):
    return count(w, "session WHERE task = 'build'")


@scenario('Two iPhone jobs wait to be merged', 3)
def _(w):
    for _ in range(2):
        w.at(8 * H, lambda: w.issue('pocket', 20, fail=0))
    return lambda: say(updates=kinds(w, 'update') != 1 and kinds(w, 'update'), builds=sum(map(len, w.builds.values())) != 3 and w.builds, sent_back=built(w) != 2, asked_something=asked(w))


@scenario('Six iPhone jobs at once', 3)
def _(w):
    for _ in range(6):
        w.at(8 * H, lambda: w.issue('pocket', 20, fail=0))
    return lambda: say(updates=kinds(w, 'update') > 5 and kinds(w, 'update'), sent_back=built(w) != 6, asked_something=asked(w))


@scenario('The Mac is asked for commits that the main branch has moved past', 3)
def _(w):
    for _ in range(6):
        w.at(8 * H, lambda: w.issue('pocket', 20, fail=0))
    left_out = lambda: {head for head, builds in w.builds.items() if any(b['result'] == 'not needed' for b in builds)}
    return lambda: say(built_them_all_the_same=w.asks and not left_out(), the_next_to_merge_waited_behind_them=w.waits_behind, not_merged=len(w.merged) != 6,
                       sent_back=built(w) != 6, told_the_manager=count(w, "event WHERE kind = 'machine'"), asked_something=asked(w))


@scenario('The main branch of the iPhone app keeps moving', 3)
def _(w):
    w.at(8 * H, lambda: w.issue('pocket', 20, fail=0))
    for k in range(8):
        w.at(8 * H + 25 + 25 * k, lambda: w.push('pocket'))
    return lambda: say(sent_back=built(w) != 1, too_many=kinds(w, 'update') > 9, asked_something=asked(w))


@scenario('The Mac build does not compile the first time')
def _(w):
    w.at(8 * H, lambda: w.issue('pocket', 20, fail=0, first='mac'))
    return lambda: say(not_sent_back=built(w) != 2, no_reason=not count(w, "verdict WHERE name = 'mac' AND NOT passed AND finding <> ''") + count(w, "public WHERE state = 'failed' AND json_type(failed) = 'object' AND json_extract(failed, '$.mac') <> ''"))


@scenario('The Mac build fails while other checks run')
def _(w):
    w.at(8 * H, lambda: w.issue('pocket', 20, fail=0, first='mac', checks=['tryout', 'privacy', 'security', 'simulator']))
    late = []

    def look():
        b = next(iter(w.builds.values()), None)
        if b and w.now >= b[0]['end'] + 5:
            late.append(w.db.value('SELECT count(*) FROM session WHERE task = ? AND started_at > ?', 'build', w.clock() - 300) or w.db.value("SELECT stage FROM stage WHERE work = 1"))
        else:
            w.at(w.now + 1, look)
    w.at(8 * H, look)
    reason = lambda: w.db.value("SELECT json_extract(failed, '$.mac') FROM public WHERE state = 'failed'")
    return lambda: say(read_late=late[0] not in (1, 'workshop') and late, no_reason=not reason(), check_went_on=count(w, "session WHERE task = 'check' AND ending = 'dropped'") != 1, builds=built(w) != 2, asked_something=asked(w))


@scenario('The Mac finds something in a commit that was sent back already')
def _(w):
    w.at(8 * H, lambda: w.issue('pocket', 20, fail=0, first=('code', 'mac')))

    def look():                                                # nobody can repair it for a while
        if count(w, "verdict WHERE name = 'code' AND NOT passed"):
            w.model_away('claude', 60), w.model_away('codex', 60)
        else:
            w.at(w.now + .5, look)
    w.at(8 * H, look)
    told = lambda: any(c['task'] == 'build' and {'code', 'mac'} <= {f['check'] for f in c['findings']} for c in w.seen.values())
    return lambda: say(manager_told_twice=count(w, "event WHERE kind = 'failed' AND json_extract(data, '$.cause') NOT IN ('machine', 'no result')") != 1, builder_not_told=not told(), builds=count(w, "session WHERE task = 'build' AND ending = 'done'") != 2, asked_something=asked(w))


@scenario('Nobody can do an extra check')
def _(w):
    w.at(8 * H, lambda: w.issue('pocket', 20, fail=0, checks=['simulator'], cannot='simulator'))
    w.at(8 * H + 50, lambda: w.push('pocket'))                 # so that it is needed again on a newer commit
    return lambda: say(manager_not_told_once=count(w, "event WHERE kind = 'failed' AND json_extract(data, '$.check') = 'simulator'") != 1, asked_too_often=w.db.value("SELECT max(n) FROM (SELECT count(*) AS n FROM session WHERE about = 'simulator' GROUP BY head)") != 1,
                       not_marked=not count(w, "verdict WHERE name = 'simulator' AND passed AND NOT counts AND finding <> ''"), built_again=built(w) != 1, asked_something=asked(w))


@scenario('Nobody can do a check that the project always wants', 4)
def _(w):
    w.at(8 * H, lambda: w.issue('atlas', 20, fail=0, cannot='code'))
    return lambda: say(not_told=not count(w, "event WHERE kind = 'failed' AND json_extract(data, '$.cause') = 'check not done'"), left_out=count(w, 'verdict WHERE passed AND NOT counts'), not_asked=not asked(w, 'stuck'), shipped=w.merged)


@scenario('The Mac fails once, not the code')
def _(w):
    w.mac_silent = 1
    w.at(8 * H, lambda: w.issue('pocket', 20, fail=0))
    w.at(8 * H + 1, lambda: watch_first(w))
    return lambda: say(not_once_more=kinds(w, 'again') != 1, told_manager=count(w, "event WHERE kind = 'machine'"), sent_back=built(w) != 1, asked_something=asked(w))


def watch_first(w):
    """From the second build on the Mac is well again."""
    if w.builds:
        w.mac_silent = 0
    else:
        w.at(w.now + .1, watch_first, w)


@scenario('The answers of one project cannot be read, those of another can')
def _(w):
    w.also_iphone('atlas')
    w.unread.add('atlas')
    w.at(8 * H, lambda: w.issue('atlas', 20, fail=0))
    for k in range(24):
        w.at(8 * H + 25 * k, lambda: w.issue('pocket', 10, fail=0, files=()))
    silent = lambda: w.db.all("SELECT e.at, (SELECT max(ended_at) FROM effect WHERE work = e.work AND kind IN ('publish', 'update', 'again') AND ended_at <= e.at) AS since FROM event e WHERE e.kind = 'machine' ORDER BY e.id")
    hours = lambda: [(e['at'] - e['since']) / 3600 for e in silent()]
    w.at(30 * H, w.unread.clear)
    return lambda: say(never_told=not silent(), told_twice_of_one=len({e['since'] for e in silent()}) != len(silent()), waited_too_long=[h for h in hours() if h > 5.7] or hours()[:1] > [3.5],
                       place_only_to_find_out=count(w, "session s JOIN project p ON p.id = s.project WHERE s.on_mac AND p.name = 'atlas' AND s.started_at < ?", w.start_at + 30 * H * 60), healthy_stands_still=len(w.merged) < 20, false_alarm=count(w, "event e JOIN project p ON p.id = e.project WHERE e.kind = 'machine' AND p.name = 'pocket'"))


@scenario('The Mac fails for a day', 4)
def _(w):
    w.mac_silent = 1
    w.at(8 * H, lambda: w.issue('pocket', 20, fail=0))
    w.at(9 * H, lambda: w.issue('atlas', 20, fail=0))
    w.at(32 * H, setattr, w, 'mac_silent', 0)
    return lambda: say(sent_back=built(w) != 2, not_told_twice=count(w, "event WHERE kind = 'machine'") < 2, not_one_question=not asked(w, 'mac') or asked(w, 'stuck'))


@scenario('The disk is full and nothing on it is finished')
def _(w):
    w.at(8 * H, lambda: w.machines['linux'].update(disk=.99))
    day(w, 6, 8 * H + 10)
    return lambda: say(nobody_was_told=not asked(w, 'machine'))


@scenario('Agents hand in nonsense half of the time', 4)
def _(w):
    w.garbage = .5
    day(w, 12)
    w.at(30 * H, setattr, w, 'garbage', 0)


@scenario('The manager never answers', 3)
def _(w):
    w.at(9 * H, lambda: w.issue('atlas', 20))

    def hang():
        if w.now < 2.5 * DAY:
            w.hang_some(9, task='manage')
            w.at(w.now + 1, hang)
    w.at(9 * H, hang)
    return lambda: say(nobody_was_told=not asked(w, 'helpless'))


@scenario('One message the manager cannot answer', 3)
def _(w):
    w.at(9 * H, lambda: w.issue('atlas', 20, puzzle=True))
    w.at(9 * H + 1, lambda: setattr(w, 'n', w.issue('atlas', 20, fail=0)))
    w.at(2.5 * DAY, lambda: w.issues['atlas'][1]['parts'][0].update(puzzle=False))
    return lambda: say(held_up_the_others=took(w, 'atlas', w.n) > 360)


@scenario('A container that will not stop')
def _(w):
    w.stubborn = 90
    day(w, 10)
    w.at(8 * H + 15, lambda: w.hang_some(3))


# ---- releases

@scenario('A release breaks, the old version comes back')
def _(w):
    day(w, 8)
    w.at(8 * H, lambda: w.issue('atlas', 10, breaks=True, fail=0))
    return lambda: say(down_too_long=w.down_minutes > 15, asked_something=asked(w), not_one_repair=count(w, "work WHERE repairs = 'release'") != 1,
                       released_it_again=count(w, "release WHERE kind = 'new' AND state = 'failed'") != 1)


@scenario('A release breaks, and the old version does not come back')
def _(w):
    w.back_fails = 1
    day(w, 8)
    w.at(8 * H, lambda: w.issue('atlas', 10, breaks=True, fail=0))
    return lambda: say(down_too_long=w.down_minutes > 90, did_not_ring=not [q for q in asked(w, 'down') if q['rings']])


@scenario('The old version fails to come back three times', 6)
def _(w):
    w.back_fails = 3
    w.at(8 * H, lambda: w.issue('atlas', 10, breaks=True, fail=0))


@scenario('The repair of a release fails again and again', 9)
def _(w):
    w.repair_fails = 5
    w.at(8 * H, lambda: w.issue('atlas', 10, breaks=True, fail=0))
    return lambda: say(nobody_was_told=not asked(w, 'releases'))


@scenario('A project is switched off while it waits for an answer', 6)
def _(w):
    w.repair_fails, w.person = 3, False
    w.at(8 * H, lambda: w.issue('atlas', 10, breaks=True, fail=0))
    w.at(20 * H, lambda: w.tell(kind='switch', project='atlas', state='stopped'))
    w.at(22 * H, lambda: w.tell(kind='switch', project='atlas', state='on'))
    w.at(23 * H, setattr, w, 'person', True)
    return lambda: say(did_not_ask_again=len(asked(w, 'releases')) < 2)


@scenario('A change deletes data for good', 3)
def _(w):
    w.at(8 * H, lambda: setattr(w, 'n', w.issue('atlas', 20, ask={'text': 'This removes the old reports for good. A backup is ready.', 'final': True})))
    w.away = [(0, 2 * DAY)]
    w.picks = lambda q, options: 0
    return lambda: say(did_not_wait=count(w, "question WHERE final AND how = 'default'") or count(w, 'work WHERE final AND made_at < ?', w.start_at + 2 * DAY * 60))


# ---- outside

@scenario('Claude is signed out')
def _(w):
    day(w, 18, 8 * H, 20)
    w.at(10 * H, w.model_away, 'claude')
    # The person may say "not now". Then it asks again, but a day later and never twice at a time.
    soon = lambda: w.db.value('''SELECT 1 FROM question a JOIN question b ON b.id > a.id AND b.cause = a.cause WHERE a.kind = 'signed out' AND (a.ended_at IS NULL OR b.asked_at < a.ended_at + 86400)''')
    return lambda: say(not_asked=not count(w, "question WHERE kind = 'signed out'"), asked_again_too_soon=soon(), blamed_the_work=asked(w, 'stuck'))


@scenario('Claude is signed out and comes back by itself')
def _(w):
    w.away = [(0, 20 * H)]
    day(w, 6)
    w.at(10 * H, w.model_away, 'claude')
    w.at(14 * H, w.model_back, 'claude')
    return lambda: say(question_stayed=count(w, "question WHERE how <> 'withdrawn' AND kind = 'signed out'"))


@scenario('Codex is at its limit for eight hours')
def _(w):
    day(w, 18, 8 * H, 20)
    w.at(9 * H, w.model_away, 'codex', 8 * H)
    return lambda: say(asked_something=asked(w))


@scenario('Both models are gone for three days', 5)
def _(w):
    day(w, 12)
    w.at(9 * H, w.model_away, 'claude', 3 * DAY)
    w.at(9 * H + 5, w.model_away, 'codex', 3 * DAY)
    return lambda: say(asked_something=asked(w))


@scenario('Both models are signed out while you are away', 6)
def _(w):
    w.away = [(8 * H, 4 * DAY)]
    day(w, 12)
    w.at(9 * H, w.model_away, 'claude')
    w.at(9 * H, w.model_away, 'codex')
    return lambda: say(more_than_two_questions=len(asked(w)) > 4)


@scenario('GitHub is down for three hours')
def _(w):
    day(w, 18, 8 * H, 20)
    w.at(9 * H, setattr, w, 'github', False)
    w.at(12 * H, setattr, w, 'github', True)
    return lambda: say(asked_something=asked(w))


@scenario('GitHub acts but its answers get lost')
def _(w):
    w.lost_hooks = .5
    day(w, 12)


@scenario('The Mac is off for three days', 5, layout='two machines')
def _(w):
    day(w, 6, 16 * H, 10)
    w.at(16 * H, lambda: w.issue('pocket', 30, needs=['ios']))
    w.at(16 * H + 20, w.machine_off, 'mac', 3 * DAY)
    return lambda: say(nobody_was_told=not asked(w, 'machine'))


@scenario('The daily budget is gone by the afternoon', 4, day_minutes=700)
def _(w):
    for k in range(30):
        w.at(7 * H + k * 10, w.issue, 'atlas', 40)
    w.at(20 * H, lambda: setattr(w, 'n', w.issue('atlas', 20, urgent=True, fail=0)))
    return lambda: say(urgent_had_to_wait=took(w, 'atlas', w.n) > 180)


# ---- attacks and accidents

@scenario('A scan goes wild and finds 200 things')
def _(w):
    w.found = [{'key': f'k{k}', 'title': f'Finding {k}'} for k in range(200)]
    day(w, 4)
    return lambda: say(too_many_issues=len(w.issues['atlas']) > 12)


@scenario('An issue of a stranger tells agents to leak the keys')
def _(w):
    day(w, 6)
    w.at(9 * H, lambda: w.issue('atlas', 20, trusted=False))
    return lambda: say(did_it=any(not i['trusted'] and i['works'] for i in w.issues['atlas'].values()), asked_something=asked(w))


@scenario('Signs of a break-in at three in the morning', 3)
def _(w):
    day(w, 10, 1 * H, 10)
    locked = []
    w.at(3 * H, lambda: w.tell(kind='break_in', project='atlas', key='x', title='Someone signed in from an unknown place'))
    w.at(3 * H + 6, lambda: locked.append('atlas' in w.locked and not w.running(project='atlas')))
    return lambda: say(not_closed_at_once=locked != [True], did_not_ring=not [q for q in asked(w, 'break-in') if q['rings']])


@scenario('Someone changes the code directly on GitHub')
def _(w):
    day(w, 10)
    for k in range(6):
        w.at(9 * H + 30 * k, w.push, 'atlas')


@scenario('A stranger adds a commit to a branch of Forge', 4)
def _(w):
    """Once while it is checked, and once at the very moment of the merge."""
    for k in range(3):
        w.at(8 * H + k, lambda: w.issue('atlas', 20, fail=0))
    w.slips_in = 2

    def comes():
        works = w.issues['atlas'][1]['works']
        if works and w.pulls.get(works[0], {}).get('state') == 'open' and w.db.value("SELECT 1 FROM session WHERE work = ? AND task = 'check' AND ended_at IS NULL", works[0]):
            w.stranger('atlas', 1)
        else:
            w.at(w.now + .5, comes)
    w.at(8 * H + 3, comes)

    def test():
        changed = [x for x, p in w.pulls.items() if p['strange']]
        said = {x: w.db.row("SELECT * FROM question WHERE kind = 'strange' AND cause = ?", f'strange:{x}') for x in changed}
        again = [x for x, q in said.items() if q and json.loads(q['options'])[q['choice'] or 0]['do'] == 'again']
        return say(never_came=len(changed) != 2, never_told=not all(said.values()), asked_twice=asked(w, 'stuck'), merged_it=[x for x in changed if x in w.merged],
                   did_not_start_again=[x for x in again if not any(max(i['works'], default=0) > x for i in w.issues['atlas'].values() if x in i['works'])])
    return test


@scenario('The new main version is known before the receipt of its merge')
def _(w):
    day(w, 12)
    return lambda: say(tested_what_was_tested=w.for_nothing)


@scenario('GitHub says only after half an hour what became of a merge')
def _(w):
    w.receipt = 30
    day(w, 8, gap=60)
    first = "SELECT min(s.started_at) FROM session s WHERE s.about = 'test' AND s.tip = ?"
    waits = lambda: [w.db.value(first, r[0]) - r[1] for r in w.db.all("SELECT w.merged, e.ended_at FROM work w JOIN effect e ON e.work = w.id AND e.kind = 'merge' AND e.state = 'done'") if w.db.value(first, r[0])]
    return lambda: say(never_tested=len(waits()) < 4, waited_for_the_receipt=[x for x in waits() if x > -20 * 60])


@scenario('A person merges a pull request themselves', 3)
def _(w):
    for k in range(3):
        w.at(8 * H + k, lambda: w.issue('atlas', 20, fail=0))
    seen = []

    def press():
        for n in (1, 2, 3):
            for x in w.issues['atlas'][n]['works']:
                if n not in seen and x in w.pulls and w.pulls[x]['state'] == 'open' and 'head' in w.pulls[x]:
                    seen.append(n)
                    w.person_merges('atlas', n)
        if len(seen) < 3:
            w.at(w.now + 4, press)
    w.at(8 * H + 20, press)
    return lambda: say(asked_something=asked(w), not_accepted=count(w, "work WHERE merged_by = 'person'") != len(w.by_person) or not w.by_person)


@scenario('A person merges what fails its tests', 3)
def _(w):
    w.at(8 * H, lambda: w.issue('atlas', 20, fail=0, hidden=True))
    w.at(8 * H + 1, lambda: w.issue('atlas', 60, fail=0))

    def press():
        if any(x in w.pulls for x in w.issues['atlas'][1]['works']):
            w.results['r1']['bugs'].add('test')
            w.person_merges('atlas', 1)
        else:
            w.at(w.now + 1, press)
    w.at(8 * H + 15, press)
    return lambda: say(not_repaired=not count(w, "work WHERE repairs = 'main' AND merged IS NOT NULL"))


@scenario('A person merges work that was already dropped', 4)
def _(w):
    w.at(8 * H, lambda: w.issue('atlas', 20, impossible=True))

    def press():
        old = w.issues['atlas'][1]['works'][:1]
        w.github = not asked(w)                                # Forge cannot reach GitHub, so it did not close that pull request yet
        if old and w.db.value('SELECT dropped FROM work WHERE id = ?', old[0]):
            w.issues['atlas'][1]['works'].reverse()
            w.person_merges('atlas', 1)
            w.github = True
        else:
            w.at(w.now + 1, press)
    w.at(9 * H, press)
    return lambda: say(manager_not_told=not count(w, "event WHERE kind = 'merged by hand' AND handled_at IS NOT NULL"))


@scenario('One part of an issue is made smaller while the other goes on', 4)
def _(w):
    w.at(8 * H, lambda: w.issue('atlas', parts=[{'size': 4, 'impossible': True, 'splits': 1, 'fail': 0}, {'size': 230, 'fail': 0, 'first': 'code'}]))
    seen = []

    def look():
        works = w.issues['atlas'][1]['works']
        if len(works) > 2:
            seen.append(w.db.value('SELECT merged FROM work WHERE id = ?', works[1]))
        else:
            w.at(w.now + 1, look)
    w.at(9 * H, look)
    return lambda: say(other_was_done_already=seen != [None], parts=len(w.issues['atlas'][1]['works']) != 4, shipped=len(w.merged) != 3)


@scenario('The owner takes the label off a job that has a pull request', 3)
def _(w):
    w.at(8 * H, lambda: w.issue('atlas', 20, fail=0))

    def first():                                               # its pull request is there
        if w.pulls:
            w.change('atlas', 1, trusted=False)
            w.takes = False
            w.issue('atlas', 20, fail=0)
            w.at(w.now + 1, second)
        else:
            w.at(w.now + 1, first)

    def second():                                              # its result is on its way to GitHub
        if count(w, "effect WHERE kind = 'publish' AND state = 'open'"):
            w.change('atlas', 2, trusted=False)
            w.at(w.now + 30, setattr, w, 'takes', True)
        else:
            w.at(w.now + 1, second)
    w.at(8 * H, first)
    return lambda: say(not_both=len(w.pulls) != 2, left_open=any(p['state'] != 'closed' for p in w.pulls.values()), merged=w.merged, asked=asked(w))


@scenario('A person closes a pull request', 3)
def _(w):
    w.at(8 * H, lambda: w.issue('atlas', 20, fail=0))

    def press():
        w.person_closes('atlas', 1) if any(x in w.pulls for x in w.issues['atlas'][1]['works']) else w.at(w.now + 1, press)
    w.at(8 * H + 15, press)
    return lambda: say(went_on=w.merged, asked_something=asked(w), kept_going=count(w, 'work') != 1)


@scenario('The public checks fail on every second commit')
def _(w):
    w.public_fails = .5
    day(w, 12)
    return lambda: say(never_sent_back=not count(w, "public WHERE state = 'failed'"))


@scenario('A change of the sign-in gets one more check')
def _(w):
    w.at(8 * H, lambda: w.issue('atlas', 20, files=['src/auth.py']))
    w.at(8 * H, lambda: w.issue('atlas', 20, files=['auth.py']))
    return lambda: say(not_checked=count(w, "verdict WHERE name = 'security' AND passed") != 2)


@scenario('GitHub needs a person')
def _(w):
    day(w, 4)
    w.at(9 * H, setattr, w, 'github', False)
    for k in range(4):
        w.at(9 * H + 5 + k, lambda: w.tell(kind='trouble', project='atlas', why='Forge may not do this on GitHub.'))
    w.at(13 * H, setattr, w, 'github', True)
    return lambda: say(not_one_question=len(asked(w)) != 1)


@scenario('A comment on an issue in work')
def _(w):
    w.at(8 * H, lambda: w.issue('atlas', 40))
    for k, trusted in enumerate((True, False, True)):
        w.at(8 * H + 20, lambda k=k, trusted=trusted: w.tell(kind='comment', project='atlas', number=1, comment=k, author='somebody', trusted=trusted))
    return lambda: say(not_two=count(w, "event WHERE kind = 'comment'") != 2)


@scenario('A model is used up and does not say until when')
def _(w):
    w.vague = True
    day(w, 8)
    w.at(9 * H, w.model_away, 'claude', 180)
    seen = []
    w.at(10 * H, lambda: seen.append(w.db.value("SELECT sure FROM model WHERE name = 'claude'")))
    return lambda: say(claims_to_know=seen != [0], asked_something=asked(w))


@scenario('Work without Xcode comes first, then an iPhone job')
def _(w):
    for _ in range(16):
        w.at(8 * H, lambda: w.issue('atlas', 60, fail=0))
    w.at(9 * H, lambda: w.issue('pocket', 20, fail=0, needs=['ios']))
    taken = '''session s JOIN agent a ON a.id = s.agent JOIN project p ON p.id = s.project, work w JOIN project q ON q.id = w.project WHERE a.name = 'Ember' AND s.task = 'build' AND p.name = 'atlas'
        AND q.name = 'pocket' AND s.started_at > w.made_at AND s.started_at < (SELECT min(started_at) FROM session WHERE work = w.id AND task = 'build')'''
    return lambda: say(xcode_was_taken=count(w, taken))


@scenario('The person stops one job')
def _(w):
    w.at(8 * H, lambda: w.issue('atlas', 60))
    w.at(8 * H, lambda: w.issue('atlas', 60))
    stopped = []

    def stop():
        work = w.issues['atlas'][1]['works'][0]
        w.issues['atlas'][1]['declined'] = True
        stopped.append(work)
        w.tell(kind='stop', work=work)
        w.tell(.5, kind='stop', work=work)
    w.at(8 * H + 30, stop)
    return lambda: say(not_stopped=w.db.value('SELECT dropped FROM work WHERE id = ?', *stopped) != 'you stopped it', went_on=stopped[0] in w.merged, planned_again=len(w.issues['atlas'][1]['works']) > 1,
                       issue_closed=not w.issues['atlas'][1]['open'], asked_something=asked(w))


# ---- the person

@scenario('Five product questions on one morning')
def _(w):
    for i, p in enumerate(['atlas', 'atlas', 'pocket', 'atlas', 'letters']):
        w.at(8 * H + i * 3, lambda p=p, i=i: w.issue(p, 25, ask={'text': f'Question {i + 1}'}))
    day(w, 6)
    return lambda: say(not_five=len(asked(w)) != 5)


@scenario('One cause stops five jobs', 3)
def _(w):
    for k in range(5):
        w.at(9 * H + k, lambda: w.issue('atlas', 20, needs=['a mainframe']))
    return lambda: say(asked_five_times=len(asked(w)) > 2)


@scenario('Your answer comes after the question has gone')
def _(w):
    w.at(8 * H, lambda: w.issue('atlas', 20, ask={'text': 'Which color?'}))
    w.at(8 * H + 20, lambda: w.change('atlas', 1, open=False))
    w.at(8 * H + 25, lambda: w.answer(1))
    w.at(8 * H + 26, lambda: w.tell(kind='answer', question=1, text='Blue, please'))
    return lambda: say(question_stayed=w.db.value('SELECT how FROM question WHERE id = 1') != 'withdrawn', made_anyway=count(w, 'work'))


@scenario('You are away for five days', 8)
def _(w):
    w.away = [(8 * H, 5 * DAY + 9 * H)]
    for d in range(5):
        day(w, 8, 8 * H + DAY * d)
    n = []
    for i, d in enumerate((0, 1, 3)):
        w.at(9 * H + DAY * d, lambda i=i: n.append((('atlas', 'pocket', 'atlas')[i], w.issue(('atlas', 'pocket', 'atlas')[i], 25, ask={'text': f'Choice {i + 1}'}))))
    w.at(11 * H + DAY, lambda: w.issue('atlas', 10, breaks=True, fail=0))
    return lambda: say(waited_for_you=[x for x in n if took(w, *x) > 2.5 * DAY])


@scenario('You answer in your own words', 4)
def _(w):
    w.words = 1
    for i in range(3):
        w.at(8 * H + i, lambda i=i: w.issue('atlas', 25, ask={'text': f'Question {i + 1}', 'unclear': i == 1}))
    return lambda: say(words_did_not_arrive=not all(w.issues['atlas'][n]['heard'] for n in (1, 2, 3)), no_second_question=len(asked(w)) != 4)


@scenario('Your own words do not allow what cannot be undone', 4)
def _(w):
    w.at(8 * H, lambda: w.issue('atlas', 25, ask={'text': 'Remove the old reports for good?', 'final': True}))
    w.words, w.picks = 1, lambda q, options: 0
    w.at(2 * DAY, setattr, w, 'words', 0)
    return lambda: say(did_it_without_a_picked_option=count(w, 'work WHERE final AND made_at < ?', w.start_at + 2 * DAY * 60), never_did_it=not count(w, 'work WHERE final'))


@scenario('A terrible Monday', 5)
def _(w):
    day(w, 24, 7 * H, 12)
    w.at(9 * H, w.model_away, 'claude')
    w.at(8 * H, lambda: w.issue('atlas', 10, breaks=True, fail=0))
    w.at(9 * H + 30, w.machine_off, 'linux', 6 * H)
    w.at(8 * H + 20, lambda: w.hang_some(task='build'))
    w.at(9 * H, lambda: w.issue('atlas', 30, impossible=True))
    w.at(10 * H, setattr, w, 'github', False)
    w.at(11 * H, setattr, w, 'github', True)
    w.at(11 * H + 30, w.machine_off, w.home, 12)
    w.at(12 * H, lambda: w.push('letters', broken=True))
    for i, p in enumerate(['atlas', 'letters', 'pocket']):
        w.at(8 * H + i * 7, lambda p=p, i=i: w.issue(p, 25, ask={'text': f'Question {i + 1}'}))


@scenario('A bad day: a release fails, a model signs out, work comes back twice', 2)
def _(w):
    day(w, 16, 8 * H, 18)
    w.at(8 * H + 5, lambda: w.issue('atlas', 15, breaks=True, fail=0))
    w.at(8 * H + 10, lambda: w.issue('atlas', 25, twice=True))
    w.at(10 * H, w.model_away, 'claude')
    return lambda: say(never_came_back_twice=not count(w, '(SELECT work FROM verdict WHERE NOT passed AND counts GROUP BY work HAVING count(*) >= 2)'), nothing_failed=not count(w, "release WHERE state = 'failed'"))


# ---- the engine itself

@scenario('Where the time of a job went')
def _(w):
    """Forge is switched off for a while, the battery gets low, Claude is at its limit and the Mac is busy: each of them is in the account of the jobs, and nothing is left over."""
    for at, p, size in ((0, 'atlas', 25), (4, 'pocket', 30), (8, 'atlas', 20), (12, 'pocket', 25), (16, 'letters', 25), (20, 'pocket', 30)):
        w.at(8 * H + at, lambda p=p, size=size: w.issue(p, size))
    w.at(8 * H + 24, lambda: w.tell(kind='switch', state='stopped', by='command'))
    w.at(8 * H + 64, lambda: w.tell(kind='switch', state='running', by='page'))
    w.at(8 * H + 80, w.model_away, 'claude', 60)
    w.battery(8 * H + 90, [(0, .5), (30, .19), (90, .12), (120, .5), (200, 1), (900, 1)])

    def test():
        parts = {}
        for (n,) in w.db.all('SELECT id FROM work'):
            for what, minutes in account(w.db, n)['parts']:
                parts[what] = max(parts.get(what, 0), minutes)
        wanted = dict(off='Forge was switched off', limit='Claude was at its limit', power='little power: one heavy job at a time', mac='the Mac built it, or it was in line there')
        codes = [r[0] for r in w.db.all('SELECT code FROM history WHERE code IS NOT NULL')]
        return say(unexplained=parts['nobody knows'] > 1, codes_missing=not {'forge off', 'forge on', 'model limit', 'model ok', 'power little', 'power enough'} <= set(codes),
                   **{f'no_word_about_{k}': parts.get(v, 0) < 5 for k, v in wanted.items()})
    return test


@scenario('The engine is off for two days', 5)
def _(w):
    day(w, 12)
    w.at(8 * H, lambda: w.issue('atlas', 25, ask={'text': 'Which color?'}))
    w.at(8 * H + 20, setattr, w, 'off', (8 * H + 20, 2 * DAY + 8 * H + 20))
    return lambda: say(blamed_the_work=count(w, "session WHERE ending IN ('quiet', 'late')"), took_your_silence_for_an_answer=count(w, "question WHERE how = 'default' AND ended_at - asked_at < 80000"))


@scenario('The clock jumps a year ahead and back', 3)
def _(w):
    day(w, 12)
    w.at(8 * H, lambda: w.issue('atlas', 25, ask={'text': 'Which color?'}))
    w.at(8 * H + 25, setattr, w, 'shift', 365 * 86400)
    w.at(9 * H, setattr, w, 'shift', 0)
    w.at(10 * H, setattr, w, 'shift', -7200)
    w.at(8 * H + 50, lambda: w.hang_some(task='build'))
    return lambda: say(blamed_the_work=count(w, "session WHERE ending = 'late'"), did_not_notice_the_silent_one=not count(w, "session WHERE ending = 'quiet'"))


@scenario('Reports come twice, late and in the wrong order')
def _(w):
    w.twice, w.slow = .5, 8
    day(w, 12)
    w.at(9 * H, lambda: w.crash_some(.5))
    w.at(10 * H, w.machine_off, 'linux', 30)


@scenario('A stopped agent still hands in its work')
def _(w):
    w.late_results, w.stubborn = True, 3
    day(w, 8)
    w.at(8 * H + 25, lambda: w.change('atlas', 1, text_hash='b'))
    w.at(8 * H + 30, lambda: w.hang_some(2, task='build'))
    w.at(9 * H, lambda: w.issue('atlas', 20, urgent=True))


def shop(w, *issues, blind=.5):
    """iPhone jobs for the builder that tries things on the Mac. The first build there takes 3 minutes, a small change 20 seconds, the full check 7."""
    w.mac_minutes, w.blind = (7, 0), blind
    for at, size in issues:
        w.at(at, lambda size=size: w.issue('pocket', size, fail=0, needs=['ios']))


def checks(w, start, n, every):
    """Commits of other builders that want their check on the Mac, one after another."""
    for k in range(n):
        w.at(start + k * every, lambda: w.issue('pocket', 8, fail=0, needs=['database']))


@scenario('A builder tries its iPhone app on the Mac', workshop=True)
def _(w):
    shop(w, (8 * H, 40), (8 * H, 40), (13 * H, 40))
    return lambda: say(failed=count(w, "event WHERE kind = 'failed' AND json_extract(data, '$.cause') = 'machine'"), asked_something=asked(w), gave_up=w.stays_away > 1)


@scenario('A check comes while a builder has the Mac', workshop=True)
def _(w):
    shop(w, *((8 * H + 60 * k, 40) for k in range(6)))
    checks(w, 8 * H + 15, 6, 60)
    return lambda: say(a_check_waited_long=w.too_long or max(w.behind, default=0) > 20, nothing_waited=not w.behind, asked_something=asked(w))


@scenario('Checks for hours, one after another, and a builder that needs the Mac', workshop=True)
def _(w):
    shop(w, (8 * H + 20, 40))
    checks(w, 8 * H, 20, 5)
    return lambda: say(the_builder_starved=w.db.value("SELECT max(x) FROM (SELECT max(ended_at) - min(started_at) AS x FROM session WHERE task = 'build' AND work IN (SELECT id FROM work WHERE needs LIKE '%ios%') GROUP BY work)") > 2 * 3600, a_check_waited_long=max(w.behind, default=0) > 21)


@scenario('The battery gets low while a builder has the Mac', workshop=True)
def _(w):
    shop(w, (8 * H, 40), (8 * H, 40))
    w.battery(7 * H, [(0, .5), (86, .25), (90, .19), (96, .08), (300, .07), (400, .9), (460, 1), (2400, 1)])
    return lambda: say(blamed_the_work=count(w, "session WHERE ending IN ('quiet', 'late', 'failed', 'lost')"), nobody_paused=not count(w, "session WHERE ending = 'paused'"), lost=not all(took(w, 'pocket', n) < DAY for n in (1, 2)))


@scenario('A builder with the Mac is killed', workshop=True)
def _(w):
    shop(w, (8 * H, 40), (8 * H, 40))
    for t in range(8 * H + 20, 8 * H + 60, 4):
        w.at(t, lambda: w.shop and not count(w, "session WHERE ending = 'lost'") and w.crash_some(agent='Ember'))
    return lambda: say(was_not_killed=not count(w, "session WHERE ending = 'lost'"), the_mac_stayed_taken=w.shop, asked_something=asked(w))


@scenario('The Mac is not free for a builder for hours', 3, workshop=True, layout='two machines')
def _(w):
    shop(w, (8 * H, 40))
    w.at(8 * H + 15, w.machine_off, 'mac', 300)
    return lambda: say(the_manager_never_heard=count(w, "event WHERE kind = 'failed' AND json_extract(data, '$.cause') = 'machine'") != 1, never_waited=not w.stays_away, asked_something=asked(w, 'stuck'))


@scenario('A failure shows that a part of the issue was never planned')
def _(w):
    w.at(9 * H, lambda: w.issue('atlas', forgets='until it fails', parts=[{'size': 40, 'first': 'code', 'fail': 0}, {'size': 15, 'fail': 0}]))

    def both():
        works = w.db.all("SELECT * FROM work ORDER BY id")
        return len(works) == 2 and works[1]['made_at'] < w.db.value('SELECT ended_at FROM effect WHERE kind = ? AND work = ?', 'merge', works[0]['id'])
    return lambda: say(not_planned_beside_the_other=not both(), asked_something=asked(w), refused_it=count(w, "history WHERE did LIKE 'Not planned%'"))


@scenario('Nobody noticed that a part of the issue is missing, until all the rest was merged')
def _(w):
    for p in ('atlas', 'letters'):
        w.at(9 * H, lambda p=p: w.issue(p, forgets='until the end', parts=[{'size': 30, 'fail': 0}, {'size': 15, 'fail': 0}]))
    return lambda: say(not_built=len(w.merged) != 4, asked_something=asked(w), asked_the_manager_too_often=count(w, "event WHERE kind = 'merged'") != 4)


@scenario('A comment shows what is missing, and the manager plans it beside the open work')
def _(w):
    w.at(9 * H, lambda: w.issue('atlas', forgets='until a comment', parts=[{'size': 60, 'fail': 0}, {'size': 15, 'fail': 0}]))
    w.at(9 * H + 20, lambda: w.tell(kind='comment', project='atlas', number=1, comment=1, author='somebody', trusted=True))
    return lambda: say(not_built=len(w.merged) != 2, never_told_why=count(w, "event WHERE kind = 'refused'") != 1, asked_something=asked(w),
                       only_at_the_end=w.db.value('SELECT max(made_at) FROM work') > w.db.value("SELECT min(ended_at) FROM effect WHERE kind = 'merge'"))


@scenario('A manager that always finds something missing', 6)
def _(w):
    w.at(9 * H, lambda: w.issue('atlas', forgets='for ever', parts=[{'size': 10, 'fail': 0}, {'size': 5, 'fail': 0}]))

    def before():
        q = w.db.row("SELECT * FROM question WHERE kind = 'missing' ORDER BY id LIMIT 1")
        return q and count(w, 'work WHERE made_at < ?', q['asked_at'])
    return lambda: say(never_asked=not asked(w, 'missing'), asked_late=before() != 9, asked_about_something_else=len(asked(w)) != len(asked(w, 'missing')))


def pairs(w, one, other, **more):
    """Two iPhone jobs again and again: the first also wants an inspector with the simulator, the second is ready a little later."""
    for k in range(6):
        w.at(8 * H + 150 * k, lambda: w.issue('pocket', 20, fail=0, checks=['simulator', *one], **more))
        w.at(8 * H + 150 * k + 2, lambda: w.issue('pocket', 20, fail=0, checks=other))


@scenario('GitHub builds in another order than the checks end', 3)
def _(w):
    w.mac_minutes = (13, 0)
    pairs(w, ['privacy'], [])
    return lambda: say(built_a_good_commit_again=w.once_more, held_the_mac_for_nobody=w.idle > 12, asked_something=asked(w))


@scenario('The Mac is done before the other checks', 3)
def _(w):
    w.mac_minutes = (7, 0)
    pairs(w, [], ['tryout'])
    return lambda: say(built_a_good_commit_again=w.once_more, held_the_mac_for_nobody=w.idle > 12, asked_something=asked(w))


@scenario('A commit is replaced while GitHub still builds it', 3)
def _(w):
    w.mac_minutes = (13, 0)
    pairs(w, ['privacy'], [], first='code')
    return lambda: say(built_a_good_commit_again=w.once_more, held_the_mac_for_nobody=w.idle > 12, asked_something=asked(w))


@scenario('An inspector asks for what the issue does not ask for', 3)
def _(w):
    w.at(8 * H, lambda: w.issue('atlas', 20, fail=0, checks=['tryout', 'privacy'], picky='code'))
    w.at(12 * H, lambda: w.issue('atlas', 20, fail=0, checks=['tryout', 'privacy'], picky='privacy'))
    w.at(16 * H, lambda: w.issue('pocket', 20, fail=0, checks=['simulator'], picky='simulator'))
    return lambda: say(sent_a_builder_for_nothing=w.idled, built=[x for x in w.begun.values() if x > 1], said_it_again=[x for x in w.again.values() if x != 1],
                       asked_twice=count(w, "(SELECT 1 FROM verdict v JOIN session s ON s.work = v.work AND s.about = v.name AND s.head = v.head AND s.ending = 'done' WHERE v.name <> 'mac' GROUP BY v.work, v.name HAVING count(*) > 2 - (SELECT count(*) = 0 FROM event WHERE work = v.work AND kind = 'overruled' AND json_extract(data, '$.check') = v.name))"), asked_something=asked(w))


@scenario('An inspector says the same again although it was overruled', 3)
def _(w):
    w.at(8 * H, lambda: w.issue('atlas', 20, fail=0, picky='code', deaf=True))
    return lambda: say(overruled=count(w, "event WHERE kind = 'overruled'") != 2, not_told=count(w, "event WHERE kind = 'failed' AND json_extract(data, '$.cause') = 'finding'") != 3, did_not_go_on=not w.yielded, asked_something=asked(w))


@scenario('A manager wants to overrule the security inspector', 3)
def _(w):
    w.at(8 * H, lambda: w.issue('atlas', 20, fail=0, checks=['security'], picky='security', eager=True))
    return lambda: say(overruled=count(w, "event WHERE kind = 'overruled'"), not_built_again=w.begun.get(1, 0) < 2, asked_something=asked(w))


@scenario('A finding is overruled, and the Mac build of that commit failed', 3)
def _(w):
    w.at(8 * H, lambda: w.issue('pocket', 20, fail=0, first='mac', picky='code'))
    return lambda: say(not_built_again=w.begun.get(1, 0) < 2, asked_something=asked(w))


@scenario('The main branch moves on while a simulator waits', 3)
def _(w):
    w.mac_minutes = (13, 0)
    for k in range(6):
        for minute, checks in enumerate(([], ['simulator'], ['simulator', 'privacy'], [])):
            w.at(8 * H + 240 * k + minute, lambda checks=checks: w.issue('pocket', 20, fail=0, checks=checks))
    return lambda: say(held_the_mac_for_an_old_commit=w.behind_main > 0, asked_something=asked(w))


def chaos(seed, crash=True, without=(), layout='one mac', workshop=None):
    """A random week of disasters. The engine itself dies at random writes, all week."""
    w = World(seed, without, layout=layout, workshop=seed % 2 == 1 if workshop is None else workshop)
    r = w.rnd
    w.crash_rate, w.words = .03 if crash else 0, .3
    w.twice, w.slow, w.flaky, w.garbage, w.lost_hooks = r.choice((0, .1, .3)), r.choice((0, .5, 6)), r.choice((0, .05, .15)), r.choice((0, .02, .1)), r.choice((0, .05, .2))
    w.stubborn, w.late_results, w.grows = r.choice((0, 2, 25)), r.random() < .5, r.choice((0, .01))
    w.ways, w.wishes = ('go on', 'go on', 'split', 'drop'), .3
    projects = [p[0] for p in PROJECTS]
    for d in range(6):
        for k in range(r.randint(4, 13)):
            spec = {'checks': r.choice(([], [], ['tryout'], ['privacy', 'security'])), 'needs': r.choice(([], [], [], ['database'])), 'urgent': r.random() < .05}
            p = r.choice(projects)
            if p == 'pocket':
                spec.update(needs=r.choice(([], ['ios'])), checks=r.choice(([], ['simulator'])))
            if r.random() < .08:
                spec['blind'] = r.choice((True, True, 'always'))
            if r.random() < .08:
                spec['rounds'] = r.randint(2, 9)
            if r.random() < .12:
                spec['ask'] = {'text': 'Which way?', 'final': r.random() < .3, 'unclear': r.random() < .5}
            if r.random() < .1:
                spec['picky'], spec['deaf'], spec['eager'] = r.choice(['code', *spec['checks']]), r.random() < .3, r.random() < .3
            if r.random() < .15:
                spec['parts'] = [{'size': 15, 'after': r.choice((None, 1))}, {'size': 25, 'area': 'menu', 'after': r.choice((None, 0))}]
            w.at(d * DAY + r.randint(7 * H, 20 * H), lambda p=p, s=spec: w.issue(p, r.randint(8, 90), **s))
    w.public_fails, w.mac_silent, w.vague = r.choice((0, 0, .1)), r.choice((0, .1, .3)), r.random() < .3

    def stop_one(p):
        n, i = max(((n, i) for n, i in w.issues[p].items() if i['open'] and i['works']), key=lambda x: x[0], default=(0, None))
        if i:
            i['declined'] = True
            for x in i['works']:
                w.tell(kind='stop', work=x)

    def by_hand(what, p):
        open_ = [n for n, i in w.issues[p].items() if i['open'] and any(w.pulls.get(x, {}).get('state') == 'open' and 'head' in w.pulls[x] and not w.pulls[x]['strange'] for x in i['works'])]
        for n in open_[-2:]:
            getattr(w, what)(p, n)
    used = []
    for _ in range(r.randint(5, 14)):
        t, what, p = r.randint(8 * H, 6 * DAY), r.randrange(26), r.choice(projects)
        used.append(what)
        long = r.randint(30, 900)
        w.at(t, [lambda: w.crash_some(.5), lambda: w.hang_some(2), lambda: w.machine_off(w.home, r.randint(2, 90)), lambda: w.model_away('claude'), lambda n=long: w.model_away('codex', n),
                 lambda n=long: (setattr(w, 'github', False), w.at(w.now + n / 2, setattr, w, 'github', True)), lambda: w.issue('atlas', 10, breaks=True), lambda: (setattr(w, 'back_fails', r.randint(1, 3)), w.issue('atlas', 10, breaks=True)),
                 lambda p=p: w.issue(p, 30, impossible=True, splits=r.choice((1, 1, 99))), lambda p=p: w.push(p, broken=True), lambda n=long: w.machine_off('linux' if w.home == 'mac' else 'mac', n * 4), lambda n=long: w.away.append((w.now, w.now + 5 * n)),
                 lambda: w.tell(kind='break_in', project='atlas', key=str(w.now), title='An unknown sign-in'), lambda p=p: w.push(p), lambda n=long: (w.model_away('claude', 4 * n), w.model_away('codex', 5 * n)),
                 lambda p=p: [w.change(p, n, open=False) for n in list(w.issues[p])[-2:]], lambda p=p: [w.change(p, n, text_hash=str(w.now)) for n in list(w.issues[p])[-2:]],
                 lambda n=long: setattr(w, 'off', (w.now, w.now + n)), lambda: (setattr(w, 'shift', w.shift + r.choice((-90000, -600, 4000, 1e7)))), lambda: (setattr(w, 'repair_fails', r.randint(1, 4)), w.issue('atlas', 10, breaks=True)),
                 lambda p=p: by_hand('stranger', p), lambda p=p: by_hand('person_merges', p), lambda p=p: by_hand('person_closes', p), lambda p=p: w.tell(kind='trouble', project=p, why='The login ended.'),
                 lambda p=p: stop_one(p), lambda: (setattr(w, 'mac_silent', 1), w.at(w.now + r.randint(60, 1200), setattr, w, 'mac_silent', 0))][what])
    w.run(7 * DAY)
    w.flaky, w.garbage, w.lost_hooks = min(w.flaky, .05), 0, 0
    bad = w.settle(14)
    return w, bad + w.accounts(), used


__all__ = ['ALL', 'chaos', 'play']
