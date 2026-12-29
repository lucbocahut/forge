#!/usr/bin/env python3
"""Run the test modules side by side, in processes of their own.

    tools/run_tests.py [--part 1/3] [--jobs 4] [NAME ...]

Without names it runs every tests/**/test_*.py. A part takes its share of them.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]


# Seconds on GitHub, for files that take much longer than their size suggests.
# Only used to share the work evenly; a wrong number costs a little time.
SLOW = {'test_core_engine': 230, 'test_core_github_effects': 100, 'test_github': 95, 'test_engine': 80, 'test_core_containers': 60,
        'test_core_recovery': 60, 'test_core_walk': 55, 'test_box': 55, 'test_observation_sweeps': 33, 'test_review_pull_pipeline': 32,
        'test_core_walk_rules': 25, 'test_grouped_lifecycle': 21, 'test_board_selection': 20}
SLICE = 25  # Seconds. A longer file is shared by several processes.


def slices(names, parts=1):
    """For each part its (module, slice, slices), longest first: started last, a long one keeps everything waiting."""
    found = []
    for name in names:
        path = ROOT / (name.replace('.', '/') + '.py')
        seconds = SLOW.get(path.stem) or 1 + (path.stat().st_size / 3000 if path.exists() else 0)
        count = 1 + int(seconds // SLICE)
        found += [(seconds / count, name, index, count) for index in range(count)]
    shares = [[0, []] for _ in range(parts)]
    for seconds, *work in sorted(found, key=lambda item: (-item[0], *item[1:])):
        share = min(shares, key=lambda item: item[0])
        share[0] += seconds
        share[1].append(tuple(work))
    return [work for _, work in shares]


def modules():
    return ['.'.join(path.relative_to(ROOT).with_suffix('').parts) for path in sorted((ROOT / 'tests').rglob('test_*.py'))]


def cases(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from cases(test)
        else:
            yield test


def run_here(module, index, count):
    tests = list(cases(unittest.defaultTestLoader.loadTestsFromName(module)))
    result = unittest.TextTestRunner(verbosity=1).run(unittest.TestSuite(tests[index::count]))
    # A file without tests is a mistake.
    return not (tests and result.wasSuccessful())


def run(work):
    module, index, count = work
    started = time.monotonic()
    result = subprocess.run([sys.executable, __file__, '--slice', f'{index}/{count}', module], cwd=ROOT, text=True, errors='replace',
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    ran = re.search(r'^Ran (\d+) tests?', result.stdout, re.M)
    name = module + (f' ({index + 1}/{count})' if count > 1 else '')
    return name, result.returncode == 0 and bool(ran), int(ran[1]) if ran else 0, time.monotonic() - started, result.stdout


def part(value):
    index, count = map(int, value.split('/'))
    if not 1 <= index <= count:
        raise argparse.ArgumentTypeError('a part is written as 1/3')
    return index, count


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--part', type=part, default=(1, 1))
    parser.add_argument('--jobs', type=int, default=os.cpu_count() or 1)
    parser.add_argument('names', nargs='*', help='modules such as tests.test_store_db')
    parser.add_argument('--slice', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.slice:
        sys.path.insert(0, str(ROOT))
        return run_here(args.names[0], *map(int, args.slice.split('/')))
    index, count = args.part
    chosen, total, failed = slices(args.names or modules(), count)[index - 1], 0, []
    with ThreadPoolExecutor(args.jobs) as pool:
        for module, good, tests, seconds, output in pool.map(run, chosen):
            total += tests
            print(f'{"ok  " if good else "FAIL"} {module}: {tests} tests in {seconds:.1f} s', flush=True)
            if not good:
                failed.append(module)
                print(output, flush=True)
    print(f'{total} tests in {len(chosen)} pieces; failed: {", ".join(failed) or "none"}')
    return bool(failed) or not chosen


if __name__ == '__main__':
    sys.exit(main())
