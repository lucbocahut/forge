"""A recording played back gives exactly what the engine's store held."""
import json
import random
import unittest

from simulation.record import Recorder, apply, picture
from simulation.scenarios import ALL, play


class Playback(unittest.TestCase):
    def check(self, name, seed=0, start=0):
        index = next(i for i, s in enumerate(ALL) if s[0].startswith(name))
        recorder = Recorder(start, keep=random.Random(seed).sample(range(1, 400), 20))
        world, bad = play(index, seed, recorder=recorder)
        self.assertEqual(bad, [])
        events = json.loads(json.dumps(recorder.events))
        self.assertGreaterEqual(len(recorder.kept), 10)
        self.assertEqual([e['n'] for e in events], list(range(1, len(events) + 1)))
        end = picture(world.db, lambda t: round((t - world.start_at) / 60, 2))
        parts = ('work', 'sessions', 'checks', 'releases', 'questions', 'queue', 'away')
        state = json.loads(json.dumps(recorder.start), object_hook=numbers)
        done = 0
        for n, truth in recorder.kept + [(len(events), json.loads(json.dumps(end)))]:
            for e in events[done:n]:
                apply(state, e)
            done = n
            truth = json.loads(json.dumps(truth), object_hook=numbers)
            for part in parts:
                self.assertEqual(state[part], truth[part], f'{part} after event {n}')
        # and against the store itself, not the recorder's own reading of it
        self.assertEqual({w: x['stage'] for w, x in state['work'].items()}, {r['work']: r['stage'] for r in world.db.all('SELECT work, stage FROM stage')})
        self.assertEqual(set(state['questions']), {r['id'] for r in world.db.all('SELECT id FROM inbox')})

    def test_ordinary_day(self):
        self.check('A normal day')

    def test_bad_day(self):
        self.check('A bad day', start=600)

    def test_questions(self):
        self.check('Five product questions')


def numbers(d):
    return {int(k) if k.isdigit() else k: v for k, v in d.items()}


if __name__ == '__main__':
    unittest.main()
