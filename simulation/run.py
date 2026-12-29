"""Plays the scenarios, leaves out one rule after another, and lives through random weeks.

    python3 -m simulation.run scenarios [seeds]     every scenario, for each seed
    python3 -m simulation.run rules [seeds]         which scenario misses which rule
    python3 -m simulation.run weeks FROM TO         random weeks with these seeds
    python3 -m simulation.run crashes               a crash at every single write of some scenarios, compared with the same run without
"""
import collections
import signal
import sys
import time
import traceback
from multiprocessing import Pool

from forge.engine import RULES

from .scenarios import ALL, chaos, play


def too_long(*_):
    raise TimeoutError('no end in sight')


def one(job):
    index, seed, without = job
    signal.signal(signal.SIGALRM, too_long)
    signal.alarm(90)
    try:
        w, bad = play(index, seed, without)
        return index, seed, without, bad, len(w.asked), w.calls, w.longest
    except Exception:
        return index, seed, without, ['error: ' + traceback.format_exc(limit=-3)], 0, 0, (0, '')
    finally:
        signal.alarm(0)


def week(seed):
    try:
        w, bad, used = chaos(seed)
        how = collections.Counter(q[0] for q in w.db.all('SELECT how FROM question'))
        return seed, bad, used, w.jobs, len(w.shipped_at), w.crashes, w.calls, w.duplicates, w.longest[0], how
    except Exception:
        return seed, ['error: ' + traceback.format_exc(limit=-3)], [], 0, 0, 0, 0, 0, 0, {}


def scenarios(seeds=1, workers=2):
    failed = 0
    with Pool(workers) as pool:
        for index, seed, _, bad, asked, _, longest in pool.imap(one, [(i, s, ()) for i in range(len(ALL)) for s in range(seeds)]):
            failed += bool(bad)
            print(f'{"FAIL" if bad else "ok  "} {ALL[index][0]:62} seed {seed}  questions {asked}  longest wait {longest[0]} h  {"; ".join(bad[:4])}', flush=True)
    print('failed:', failed)
    return failed


def rules(seeds=1, workers=2):
    missed = collections.defaultdict(set)
    with Pool(workers) as pool:
        base = {(i, s) for i, s, _, bad, *_ in pool.imap(one, [(i, s, ()) for i in range(len(ALL)) for s in range(seeds)]) if bad}
        jobs = [(i, s, (r,)) for r in RULES for i in range(len(ALL)) for s in range(seeds)]
        for i, s, without, bad, _, calls, _ in pool.imap_unordered(one, jobs):
            if calls > 40_000:
                print(f'slow without {without[0]}: {ALL[i][0]}, {calls} calls', flush=True)
            if bad and (i, s) not in base:
                missed[without[0]].add(ALL[i][0])
                if bad[0].startswith('error'):
                    print(f'without {without[0]}: {ALL[i][0]}: {bad[0]}', flush=True)
    for r in RULES:
        print(f'{r:12} {len(missed[r]):3}  {"; ".join(sorted(missed[r])[:3]) or "NOBODY MISSES IT"}')
    return [r for r in RULES if not missed[r]]


def weeks(first, last, workers=1):
    total, bad_weeks, waits, start = collections.Counter(), 0, [], time.time()
    with Pool(workers) as pool:
        for seed, bad, used, *numbers, longest, how in pool.imap_unordered(week, range(first, last)):
            total.update(dict(zip(('jobs', 'shipped', 'crashes', 'calls', 'duplicates'), numbers)))
            total.update({'question ' + str(k): v for k, v in how.items()})
            total['weeks'] += 1
            waits.append(longest)
            if bad:
                bad_weeks += 1
                print(f'week {seed}: {"; ".join(bad[:5])}  {used}', flush=True)
    print(f'weeks {first}-{last}: bad {bad_weeks}, {dict(total)}, longest waits {sorted(waits)[-3:]} h, {time.time() - start:.0f} s', flush=True)
    return bad_weeks


def same(index, seed=0):
    """Dies before every single write, starts again, and must end with exactly the same store."""
    plain, _ = play(index, seed)
    dying, _ = play(index, seed, exhaustive=True)
    return dying.crashes, list(plain.db.db.iterdump()) == list(dying.db.db.iterdump())


def crashes():
    with Pool(2) as pool:
        results = pool.map(same, range(len(ALL)), 1)
    for (name, *_), (n, equal) in zip(ALL, results):
        print(f'{"ok  " if equal else "FAIL"} {name:62} {n} crash points')
    print('crash points:', sum(n for n, _ in results), 'different ends:', sum(not e for _, e in results))
    return sum(not e for _, e in results)


if __name__ == '__main__':
    what, *rest = sys.argv[1:]
    raise SystemExit(bool(globals()[what](*map(int, rest))))
