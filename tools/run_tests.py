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


SLICE = 16_000  # Bytes of source. A longer file is shared by several processes.


def slices(names):
    """(module, slice, slices), longest work first: started last, it would keep everything waiting."""
    found = []
    for name in names:
        path = ROOT / (name.replace('.', '/') + '.py')
        size = path.stat().st_size if path.exists() else 0
        count = 1 + size // SLICE
        found += [(size / count, name, index, count) for index in range(count)]
    return [tuple(rest) for _, *rest in sorted(found, key=lambda item: (-item[0], *item[1:]))]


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
    chosen, total, failed = slices(args.names or modules())[index - 1::count], 0, []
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
