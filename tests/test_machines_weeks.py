"""The resource engine through bad days and random weeks. The world checks its promises at every minute: see simulation/resources.py."""
import unittest

from simulation.resources import DAY, GB, KINDS, World, rough, stream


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

    def test_random_weeks(self):
        for seed in range(4):
            for w in (World(seed, per_day=50).run(7 * DAY), rough(World(seed, per_day=40))):
                self.assertGreater(len(w.shipped), 200)
                self.assertEqual(w.killed, 0)


if __name__ == '__main__':
    unittest.main()
