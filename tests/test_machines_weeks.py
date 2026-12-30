"""The resource engine through bad days and random weeks. The world checks its promises at every minute: see simulation/resources.py."""
import unittest

from simulation.resources import DAY, GB, KINDS, World, evening, rough, shared, stream, travel


class Days(unittest.TestCase):
    def finish(self, world, days=2):
        world.run(days * DAY, arrivals=False)
        self.assertEqual(world.jobs, [])

    def test_ten_large_builds_at_once(self):
        w = World()
        for _ in range(10):
            w.new('large')
        w.run(30, arrivals=False)
        self.assertEqual(sum(s['task'] == 'build' for s in w.live.values()), 1)          # only one agent can do them
        self.assertIn('Juno is at work', w.why.values())
        self.finish(w, 7)

    def test_a_huge_job_among_endless_small_ones_begins(self):
        for seed in range(3):
            self.assertLess(stream(seed, {'vm': 24, 'allowance': 10 ** 9}), 180 + 150)

    def test_an_agent_that_takes_more_than_it_booked_dies_alone(self):
        w = World()
        w.new('small', peak=30)
        for _ in range(3):
            w.new('medium')
        w.run(200, arrivals=False)
        self.assertGreater(w.killed, 0)
        self.assertEqual((w.disasters, len(w.shipped)), (0, 3))

    def test_xcode_is_there_although_linux_is_full(self):
        w = World()
        for _ in range(12):
            w.new('medium')
        w.new('iphone')
        w.step()
        self.assertIn('Ember', [s['agent'] for s in w.live.values()])

    def test_a_model_limit_halfway_costs_no_work(self):
        w = World(allowance=60)
        for _ in range(6):
            w.new('medium')
        self.finish(w, 7)
        self.assertGreater(w.stranded, 0)

    def test_a_full_disk_stops_builds_until_there_is_room(self):
        w = World()
        w.machines['linux']['disk'] = .98
        w.new('small')
        w.run(60, arrivals=False)
        self.assertEqual((w.live, set(w.why.values())), ({}, {'the disk of linux is full'}))
        w.machines['linux']['disk'] = .5
        self.finish(w)

    def test_a_machine_disappears_and_comes_back(self):
        w = World()
        for _ in range(4):
            w.new('small')
        w.run(5, arrivals=False)
        w.machines['linux']['up'] = False
        w.run(60, arrivals=False)
        self.assertEqual((w.live, set(w.why.values())), ({}, {'linux is off'}))
        w.machines['linux']['up'] = True
        self.finish(w)

    def test_a_crash_before_the_decision_is_written_changes_nothing(self):
        w = World()
        w.crash = .7
        for kind in KINDS:
            w.new(kind)
        self.finish(w, 4)

    def test_a_busy_mac_costs_repeated_tests_but_no_repairs(self):
        busy = {'per_day': 35, 'iphone': .6, 'others': 12}
        result = World(1, again=True, **busy).run(7 * DAY).result()
        self.assertGreater(result['wrong'], 50)
        self.assertLess(result['mean'], World(1, **busy).run(7 * DAY).result()['mean'] / 2)

    def test_an_evening_on_a_weak_charger(self):
        w = evening()
        self.assertLessEqual(w.warned[0][0], 30)               # the owner is told in the first half hour
        r, without = w.result(), evening(guard=False).result()
        self.assertEqual((r['lost'], r['blamed'], r['went out']), (0, 0, 0))
        self.assertGreater(without['blamed'], 20)
        self.assertGreaterEqual(r['shipped'], without['shipped'] - 2)

    def test_weeks_with_a_laptop_that_is_carried_around(self):
        for seed in range(2):
            r = travel(seed, {'per_day': 35, 'iphone': .6}).result()
            self.assertGreater(r['shipped'], 180)
            self.assertEqual((r['blamed'], r['killed']), (0, 0))
            self.assertLess(r['unfinished'], 20)

    def test_random_weeks(self):
        for seed in range(4):
            for w in (World(seed, per_day=50).run(7 * DAY), rough(World(seed, per_day=40))):
                self.assertGreater(len(w.shipped), 200)
                self.assertEqual(w.killed, 0)

    def test_somebody_else_who_builds_apps_is_hardly_waited_for(self):
        for seed in range(2):
            before, now = shared(seed, {'says_memory': False}).result(), shared(seed, {}).result()
            self.assertGreater(before['behind others'], 1000)
            self.assertLess(now['behind others'], 100)
            self.assertLess(now['iphone'], before['iphone'])
            self.assertEqual((now['wrong app'], now['machine full'], now['shipped']), (0, 0, before['shipped']))
        self.assertGreater(shared(0, {}, theirs=26).result()['behind others'], 100)       # no room for two: it still waits


if __name__ == '__main__':
    unittest.main()
