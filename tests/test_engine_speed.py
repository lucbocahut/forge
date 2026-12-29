"""The engine must stay quick however much it has done. Counted in steps of the database program, so a slow computer changes nothing."""
import unittest

from simulation.record import Recorder
from simulation.scenarios import ALL, day, play
from simulation.timing import summary, timing
from simulation.world import H, World

EVERY = 10                                     # counted in tens, or counting takes longer than the work


class Effort:
    """Database steps since the last question."""
    def __init__(self, world):
        self.n = 0
        world.db.db.set_progress_handler(self.count, EVERY)

    def count(self):
        self.n += EVERY
        return 0

    def since(self):
        n, self.n = self.n, 0
        return n


def after(jobs):
    """One quiet step, with three new issues, after so many finished jobs -> (effort, sessions so far)"""
    w = World(1)
    day(w, jobs, gap=9)
    w.run(8 * H + 9 * jobs + 60)
    assert not w.settle(6)
    for _ in range(3):
        w.issue('atlas', 20)
    w.run(w.now + 4)
    effort = Effort(w)
    for i in range(20):
        w.engine.step(w.clock() + i)
    return effort.since() / 20, w.db.value('SELECT count(*) FROM session')


class Speed(unittest.TestCase):
    def test_history_costs_next_to_nothing(self):
        (little, few), (much, many) = after(10), after(80)
        self.assertGreater(many, 5 * few)
        self.assertLess((much - little) / (many - few), 14, 'database steps for each finished session, in every step of the engine')

    def test_a_busy_day(self):
        w = World(1)
        day(w, 40, gap=9)
        effort = Effort(w)
        w.run(8 * H + 6 * H)
        each = effort.since() / w.calls
        self.assertGreater(w.calls, 300)
        self.assertLess(each, 4500, 'database steps for each call of the engine on a busy day')


class Timing(unittest.TestCase):
    def test_every_minute_is_counted_once(self):
        for name in ('A normal day', 'A bad day'):
            recorder = Recorder()
            world, bad = play(next(i for i, s in enumerate(ALL) if s[0].startswith(name)), 1, recorder=recorder)
            self.assertEqual(bad, [])
            planned = {e['work']: e['at'] for e in recorder.events if e['kind'] == 'work_added'}
            shipped = {e['work']: e['at'] for e in recorder.events if e['kind'] == 'stage' and e['stage'] == 'shipped'}
            jobs = timing(recorder.file())
            self.assertEqual({i for i, j in jobs.items() if j['shipped']}, set(shipped))
            self.assertGreater(len(shipped), 9)
            for i, at in shipped.items():
                self.assertAlmostEqual(sum(jobs[i]['minutes'].values()), at - planned[i], 1)
            built = {r['work']: r['m'] for r in world.db.all("SELECT work, sum(ended_at - started_at) / 60 AS m FROM session WHERE task = 'build' GROUP BY work")}
            for i in shipped:
                self.assertAlmostEqual(jobs[i]['minutes']['building'] + jobs[i]['minutes']['repairing'], built[i], 0)
            self.assertEqual(summary(jobs)['jobs'], len(shipped))

    def test_nothing_shipped(self):
        self.assertEqual(summary({}), {'jobs': 0})


if __name__ == '__main__':
    unittest.main()
