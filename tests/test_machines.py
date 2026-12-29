"""The resource engine: promises that hold for any facts, and the plain cases."""
import copy
import json
import os
from pathlib import Path
import random
import tempfile
import unittest

from forge.machines import disk, inventory, models, usage
from forge.machines.allocate import CODES, capacity, decide, problems

GB = 1024


def machine(name='linux', size=44, fixed=4, **more):
    return {'name': name, 'size_mb': size * GB, 'fixed_mb': fixed * GB, 'inside': None, 'up': True, 'processors': 8, 'disk': .3, 'offers': {}} | more


def booking(id, agent, memory, machine='linux', needs=(), since=0):
    return {'id': id, 'agent': agent, 'machine': machine, 'memory_mb': memory * GB, 'needs': list(needs), 'since': since}


def option(agent, memory, machine='linux', needs=(), model=None):
    return {'agent': agent, 'memory_mb': memory * GB, 'needs': list(needs), 'model': model, 'machine': machine}


def request(id, *options, writes=False, no_room_since=None):
    return {'id': id, 'writes': writes, 'no_room_since': no_room_since, 'options': list(options)}


class Allocate(unittest.TestCase):
    def one(self, r, machines=None, bookings=(), models=()):
        return decide(100, machines or [machine()], list(bookings), list(models), [r])[0]

    def test_a_grant_gives_exactly_what_was_booked(self):
        a = self.one(request(1, option('Bolt', 8)))
        self.assertEqual((a['answer'], a['agent'], a['machine']), ('grant', 'Bolt', 'linux'))
        self.assertEqual(a['limits'], {'memory_mb': 8 * GB, 'memory_swap_mb': 8 * GB, 'processors': 7, 'processes': 2048})

    def test_ten_large_builds_at_once(self):
        answers = decide(0, [machine()], [], [], [request(i, option(f'B{i}', 12)) for i in range(10)])
        self.assertEqual([a['answer'] for a in answers], ['grant'] * 3 + ['wait'] * 7)
        self.assertEqual((answers[3]['why'], answers[3]['for']), ('B3 needs 12 GB, and 4 GB is free on linux', [0, 1, 2]))

    def test_the_machines_inside_a_mac_count_in_full(self):
        both = [machine('mac', 64, 12, offers={'xcode': 1}), machine(inside='mac')]
        self.assertEqual(capacity(both[0], both), 8 * GB)
        a = decide(0, both, [], [], [request(1, option('Ember', 8, None, ['xcode'])), request(2, option('Pixel', 4, None, ['xcode'])), request(3, option('Large', 10, 'mac'))])
        self.assertEqual((a[0]['machine'], a[1]['why'], a[2]['never']), ('mac', 'xcode on mac is in use', True))

    def test_memory_promised_twice_is_found_before_anything_starts(self):
        mac = machine('mac', 64, 12, offers={'xcode': 1})
        ember = [option('Ember', 14, None, ['xcode'])]
        self.assertEqual(problems([mac, machine('linux', 32, inside='mac')], ember), [])
        self.assertEqual(problems([mac, machine('linux', 44, inside='mac')], ember), ['Ember needs 14 GB, and at most 8 GB can be given'])
        three = [mac, machine('old', 44, inside='mac'), machine('new', 20, inside='mac'), machine('lab', 8, inside='mac')]
        self.assertEqual(problems(three, []), ['mac has 64 GB, but its system, old, new, lab may take 20 GB more than that'])
        self.assertEqual(problems([mac], [option('Kit', 1, None, ['phone'])]), ['no machine offers what Kit needs: phone'])

    def test_every_wait_says_what_it_waits_for(self):
        off, full = machine(up=False), machine(disk=.98)
        limit, out = {'name': 'm', 'state': 'limit', 'until': 160}, {'name': 'm', 'state': 'signed out', 'until': None}
        for want, r, more in (
                (('linux is off', None, False), request(1, option('A', 1)), {'machines': [off]}),
                (('the disk of linux is full', None, False), request(1, option('A', 1), writes=True), {'machines': [full]}),
                (('m is used up for now', 160, False), request(1, option('A', 1, model='m')), {'models': [limit]}),
                (('m needs a person to sign in', None, False), request(1, option('A', 1, model='m')), {'models': [out]}),
                (('m is not connected', None, True), request(1, option('A', 1, model='m')), {}),
                (('A is at work', None, False), request(1, option('A', 1)), {'bookings': [booking(9, 'A', 1)]}),
                (('no machine offers phone', None, True), request(1, option('A', 1, None, ['phone'])), {}),
                (('nobody can do this', None, True), request(1), {})):
            a = self.one(r, **more)
            self.assertEqual((a['why'], a['until'], a['never']), want)
            self.assertIn(a["code"], CODES)
            self.assertTrue(all(str(x) in a['why'] or a['code'] == 'not offered' for x in a['about'].values()), a)
        self.assertEqual(self.one(request(1, option('A', 1, model='m')), models=[limit | {'until': 100}])['answer'], 'grant')
        self.assertEqual(self.one(request(1, option('A', 1)), [full])['answer'], 'grant')       # a tester writes little

    def test_another_agent_or_machine_is_used_when_the_first_cannot(self):
        a = self.one(request(1, option('A', 1, None), option('B', 1)), [machine(up=False), machine('other')], [booking(9, 'B', 1)])
        self.assertEqual((a['agent'], a['machine']), ('A', 'other'))

    def test_a_grant_that_was_written_is_not_given_again(self):
        a = self.one(request(1, option('A', 8)))
        again = self.one(request(1, option('A', 8)), bookings=[booking('s1', a['agent'], 8, since=100)])
        self.assertEqual((again['answer'], again['for']), ('wait', ['s1']))

    def test_room_is_kept_for_who_found_none_for_three_hours(self):
        live = [booking('s1', 'A', 20), booking('s2', 'B', 10)]
        ask = lambda now, live: decide(now, [machine()], live, [], [request(1, option('Small', 4)), request(2, option('Large', 12), no_room_since=0)])
        self.assertEqual([a['answer'] for a in ask(10799, live)], ['grant', 'wait'])
        small, large = ask(10800, live)
        self.assertEqual((small['why'], small['no_room'], large['for']), ('linux keeps its free memory for a job that has waited for hours', True, ['s1', 's2']))
        self.assertEqual([a['answer'] for a in ask(10800, live[:1])], ['grant', 'grant'])       # there is room for both now

    def test_promises_hold_for_any_facts(self):
        for seed in range(3000):
            r = random.Random(seed)
            machines = [machine('mac', r.choice([16, 64]), r.choice([4, 12]), offers={'xcode': 1}, up=r.random() > .1),
                        machine('linux', r.choice([8, 24, 44]), offers={'browser': r.choice([None, 1, 2]), 'database': None}, inside=r.choice([None, 'mac']), disk=r.random())]
            agents = {f'a{i}': option(f'a{i}', r.randint(1, 14), r.choice(['mac', 'linux', None]), r.sample(['xcode', 'browser', 'database'], r.choice([0, 0, 1, 2])), r.choice([None, 'm', 'n'])) for i in range(9)}
            models = [{'name': n, 'state': r.choice(['ok', 'ok', 'limit', 'signed out']), 'until': r.randint(0, 200)} for n in 'mn']
            requests = [request(i, *r.sample(list(agents.values()), r.randint(0, 4)), writes=r.random() < .5, no_room_since=r.choice([None, -20000, -5000])) for i in range(8)]
            live = []
            for now in (0, 100, 200):                 # what is granted stays booked, some of it ends
                facts = machines, live, models, requests
                before = copy.deepcopy(facts)
                answers = decide(now, *facts)
                self.assertEqual(facts, before)
                self.assertEqual(answers, decide(now, *(r.sample(x, len(x)) for x in facts[:3]), requests))
                self.assertEqual([a['request'] for a in answers], [q['id'] for q in requests])
                for a, q in zip(answers, requests):
                    if a['answer'] == 'wait':
                        self.assertTrue(a['why'])
                    else:
                        o = agents[a['agent']]
                        self.assertIn(o, q['options'])
                        live.append(booking(f'{now}-{q["id"]}', a['agent'], 0, a['machine'], o['needs'], now) | {'memory_mb': a['limits']['memory_mb']})
                for m in machines:
                    here = [b for b in live if b['machine'] == m['name']]
                    self.assertLessEqual(sum(b['memory_mb'] for b in here), capacity(m, machines))
                    for what, at_once in m['offers'].items():
                        self.assertTrue(at_once is None or sum(what in b['needs'] for b in here) <= at_once)
                self.assertEqual(len({b['agent'] for b in live}), len(live))
                live = [b for b in live if r.random() < .5]


class Facts(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = Path(t.name)

    def test_this_machine_can_be_read(self):
        m = inventory.read('here')
        self.assertTrue(m.boot and m.processors and m.memory_mb > 500 and 0 < m.disk_used <= 1)

    def test_vms_that_run_are_counted(self):
        tool, out = self.dir / 'limactl', self.dir / 'out'
        out.write_text(''.join(json.dumps({'name': n, 'status': s, 'memory': gb * 2 ** 30}) + '\n' for n, s, gb in (('a', 'Running', 44), ('b', 'Stopped', 8), ('c', 'Broken', 20))))
        tool.write_text(f'#!/bin/sh\ncat {out}\n')
        tool.chmod(0o755)
        self.assertEqual(inventory.linux_vms(tool), {'a': 44 * GB, 'c': 20 * GB})       # a broken one may still hold its memory
        self.assertEqual(inventory.linux_vms(self.dir / 'none'), {})

    def test_only_a_passed_proof_counts(self):
        m = inventory.Machine('Mac', 'mac', 1, 1, 1, .1, 'b', (inventory.Offer('xcode', 'Xcode', 5, 'built an app', True, 1),
            inventory.Offer('phone', 'a phone', 5), inventory.Offer('database', 'Postgres')))
        self.assertEqual(m.facts(0)['offers'], {'xcode': 1})
        self.assertEqual(m.missing(['browser', 'database', 'phone', 'xcode']), ['Mac has no browser', 'database on Mac was never tested', 'the test of phone on Mac failed'])

    def test_cache_is_not_need_but_files_in_memory_are(self):
        m = usage.MB
        for name, text in {'memory.stat': f'anon {100*m}\nfile {500*m}\nshmem {200*m}\nslab_reclaimable {10*m}\n', 'memory.current': str(620 * m), 'memory.peak': str(900 * m),
                           'memory.events': 'max 3\noom_kill 1\n', 'cpu.stat': 'usage_usec 2500000\n', 'pids.current': '7'}.items():
            (self.dir / name).write_text(text)
        self.assertEqual(usage.read(self.dir), usage.Use(310, 310, 900, 1, 2.5, 7))
        self.assertIsNone(usage.read(self.dir / 'gone'))

    def test_what_an_answer_says_about_a_model(self):
        says = lambda *a, **k: tuple(models.learn(*a, **k).values())
        self.assertEqual(says(200), ('ok', 0))
        self.assertEqual([says(429, n)[1] for n in range(4)], [300, 900, 3600, 3600])
        self.assertEqual(says(429, resets_at=8000, now=1000), ('limit', 7030))
        self.assertEqual(says(429, resets_at=900, now=1000), ('limit', 300))                  # already over: a mistake
        self.assertEqual(says(429, retry_after=1), ('limit', 60))
        self.assertEqual((says(401), says(401, 1)), (('limit', 60), ('signed out', 0)))
        self.assertEqual(says(529), ('limit', 60))
        self.assertIsNone(models.learn(400))

    def test_a_failure_on_an_overloaded_machine_does_not_count(self):
        self.assertTrue(usage.starved(300, 10))
        self.assertFalse(usage.starved(20, 10))

    def test_only_named_and_unused_work_is_removed(self):
        for w in 'w1', 'w2', 'w3', 'other':
            (self.dir / w).mkdir()
            (self.dir / w / 'file').write_bytes(b'x' * 2 * disk.MB)
        os.symlink(self.dir / 'other', self.dir / 'w4')
        self.assertEqual(disk.clean(self.dir, [1, 2, 4, 9], in_use={2}), {'removed': [1], 'kept': [2, 4], 'freed_mb': 2})
        self.assertEqual(disk.clean(self.dir, [1])['removed'], [])
        with self.assertRaises(ValueError):
            disk.clean(self.dir, ['1/../w3'])
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ['other', 'w2', 'w3', 'w4'])


if __name__ == '__main__':
    unittest.main()
