"""Power as a resource: levels that do not flicker, and what may start at each."""
import random
import unittest

from forge.machines import power
from forge.machines.allocate import decide, to_pause
from tests.test_machines import GB, booking, machine, option, request

HOUR = 3600


def sample(at, battery=1.0, charger=60, used=30, speed=1.0, theirs=0, **more):
    return {'at': at, 'battery': battery, 'charger_w': charger, 'used_w': used, 'speed': speed, 'theirs': theirs, **more}


def follow(line, state=None, every=120, **more):
    """(minute, battery, charger) with a straight line between them, in whole percents as a computer says it. Every (time, state)."""
    out = []
    for (a, x, w), (b, y, _) in zip(line, line[1:]):
        for t in range(int(a * 60), int(b * 60), every):
            state = power.follow(state, sample(t, round(x + (y - x) * (t - a * 60) / ((b - a) * 60), 2), w, **more))
            out.append((t, state))
    return out


EVENING = [(0, .98, 15), (42, .71, 15), (77, .52, 15), (176, .27, 15), (195, .20, 15), (241, .07, 15), (360, .07, 0), (361, .07, 30), (480, .30, 30), (600, .60, 30)]


class Levels(unittest.TestCase):
    def test_a_real_evening_on_a_weak_charger(self):
        seen = follow(EVENING)
        first = {}
        for t, s in seen:
            first.setdefault(s['level'], t / 60)
        self.assertLess(first['little'], 176)
        self.assertLess(first['very little'], 200)
        self.assertLess(first['empty'], 241)
        t, s = next((t, s) for t, s in seen if power.warning(s))
        self.assertLess(t, 30 * 60)                            # in the first half hour, with the truth about the battery
        told = power.warning(s)
        self.assertEqual((told['charger_w'], told['used_w']), (15, 30))
        self.assertTrue(2 * HOUR < told['empty_at'] < 5 * HOUR)
        changes = [s['level'] for _, s in seen]
        changes = [a for a, b in zip(changes, [None, *changes]) if a != b]
        self.assertEqual(changes, ['enough', 'little', 'very little', 'empty', 'very little', 'little', 'enough'])

    def test_the_level_does_not_flicker(self):
        rnd = random.Random(1)
        for edge in (.10, .15, .20, .30, .50):
            state, levels = None, []
            for i in range(400):
                state = power.follow(state, sample(i * 120, round(edge + rnd.choice((-.01, 0, .01)), 2), 30))
                levels.append(state['level'])
            self.assertLessEqual(sum(a != b for a, b in zip(levels, levels[1:])), 3)

    def test_a_computer_without_a_battery_is_never_short(self):
        state = None
        for t in range(0, HOUR, 120):
            state = power.follow(state, sample(t, None, 0, None, None))
        for now in (HOUR, 99 * HOUR):
            self.assertEqual(power.view(state, now), {'level': 'enough', 'held': False, 'theirs_until': None})
        self.assertIsNone(power.view(None, 0))

    def test_old_facts_are_never_good_news(self):
        full = power.follow(None, sample(0))
        self.assertEqual([power.view(full, t)['level'] for t in (600, 601)], ['enough', 'little'])
        low = power.follow(None, sample(0, .05))
        self.assertEqual([power.view(low, t)['level'] for t in (0, HOUR, 3 * HOUR)], ['empty', 'empty', 'little'])
        self.assertIs(power.follow(full, sample(0, .1)), full)

    def test_why_it_waits_and_until_when(self):
        def words(battery, now=0, **more):
            return power.waits(power.follow(None, sample(0, battery, **more)), now)
        self.assertEqual([words(b) for b in (.9, .28, .2, .08)], [None, 'one heavy job at a time: battery 28%, until 50%', 'waits: battery 20%, goes on at 30%', 'waits: battery 8%, goes on at 30%'])
        self.assertEqual(words(.9, speed=.1), 'one heavy job at a time: the processors are held back')
        self.assertEqual(words(None, speed=.1), 'one heavy job at a time: the processors are held back')
        self.assertEqual(words(.9, 3 * HOUR), 'one heavy job at a time: nothing was heard about the battery lately')
        self.assertIsNone(power.waits(None, 0))

    def test_held_back_is_seen_and_left_clearly(self):
        state, held = None, []
        for t, speed in enumerate((1, .3, .01, .3, .5, None, .7, .5)):
            state = power.follow(state, sample(t * 120, speed=speed))
            held.append(state['held'])
        self.assertEqual(held, [False, False, True, True, True, True, False, False])


class Rules(unittest.TestCase):
    def ask(self, view, *requests, bookings=(), now=0):
        view = {'level': 'enough', 'held': False, 'theirs_until': None} | view
        machines = [machine('mac', 64, 12, offers={'xcode': 1}, power=view), machine('linux', 32, inside='mac')]
        self.machines = machines
        return [a.get('code', a['answer']) for a in decide(now, machines, list(bookings), [], list(requests))]

    big = request(1, option('Bolt', 6)), request(2, option('Dash', 4)), request(3, option('Iris', 2)), request(4, option('Pixel', 14, 'mac', ['xcode']))

    def test_a_check_on_the_mac_does_not_wait_for_the_builder_that_waits_for_it(self):
        check = request(1, option('Mac builds', 10, 'mac', ['xcode']))
        self.assertEqual([self.ask({'level': 'little'}, check, bookings=[booking('s1', 'Ember', 8, 'linux', needs)]) for needs in (['workshop'], [])], [['grant'], ['little power']])

    def test_what_may_start_at_each_level(self):
        self.assertEqual(self.ask({}, *self.big), ['grant'] * 4)
        self.assertEqual(self.ask({'level': 'little'}, *self.big), ['grant', 'little power', 'grant', 'little power'])      # Linux and the Mac share the power
        for level in ('very little', 'empty'):
            self.assertEqual(self.ask({'level': level}, *self.big), ['very little power'] * 4)

    def test_only_an_empty_battery_stops_what_runs(self):
        live = [booking('s1', 'Bolt', 6), booking('s2', 'Pixel', 14, 'mac', ['xcode'])]
        for level, stopped in (('little', []), ('very little', []), ('empty', ['s1', 's2'])):
            self.ask({'level': level}, bookings=live)
            self.assertEqual(to_pause(self.machines, live), stopped)
        self.assertEqual(to_pause([machine()], [booking('s1', 'Bolt', 6)]), [])

    def test_beside_the_app_build_of_somebody_else_only_with_enough_of_everything(self):
        for name, code, more in (('enough of everything', 'grant', {}), ('just enough memory', 'grant', {'free_gb': power.ROOM}), ('little memory', 'their build', {'free_gb': power.ROOM - .1}),
                                 ('low battery', 'their build', {'battery': .3}), ('held back', 'their build', {'speed': .1}), ('an old reader', 'their build', {'free_gb': None}), ('no battery at all', 'grant', {'battery': None})):
            with self.subTest(name):
                state = power.follow(None, sample(0, **{'free_gb': 32, 'theirs': 1, **more}))
                self.assertEqual(self.ask(power.view(state, 0), self.big[3], self.big[0])[0], code)
                self.assertIsNone(power.view(power.follow(None, sample(0, **{'free_gb': 32, **more})), 0)['theirs_until'])       # nobody else: nothing to wait for
        old = power.follow(None, sample(0, theirs=1))                          # not even the name of the number
        self.assertEqual(self.ask(power.view(old, 0), self.big[3]), ['their build'])
        del old['free_gb']                                                      # as the version before kept it
        self.assertEqual(self.ask(power.view(old, 0), self.big[3]), ['their build'])

    def test_with_little_memory_somebody_else_goes_first_for_an_hour(self):
        state = None
        for t in range(0, 2 * HOUR, 120):
            state = power.follow(state, sample(t, theirs=1 if t % 480 else 0))           # short breaks do not begin it anew
            wants = 'their build' if 120 <= t < 120 + HOUR else 'grant'
            self.assertEqual(self.ask(power.view(state, t), self.big[3], self.big[0], now=t), [wants, 'grant'])
        for t in range(2 * HOUR, 2 * HOUR + 900, 120):
            state = power.follow(state, sample(t))
        self.assertIsNone(state['theirs_since'])


if __name__ == '__main__':
    unittest.main()
