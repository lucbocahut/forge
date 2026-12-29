#!/usr/bin/env python3
"""Run the test modules side by side, each in a process of its own.

    tools/run_tests.py [--part 1/3] [--jobs 4] [NAME ...]

Without names it runs every tests/**/test_*.py. A part takes every n-th module.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]


def modules():
    # Largest first: a long module started last would keep everything waiting.
    files = sorted((ROOT / 'tests').rglob('test_*.py'), key=lambda path: (-path.stat().st_size, path))
    return ['.'.join(path.relative_to(ROOT).with_suffix('').parts) for path in files]


def run(module):
    started = time.monotonic()
    result = subprocess.run([sys.executable, '-m', 'unittest', module], cwd=ROOT, text=True, errors='replace',
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    count = re.search(r'^Ran (\d+) tests?', result.stdout, re.M)
    # A module without tests is a mistake, whatever the Python version thinks of it.
    good = result.returncode == 0 and bool(count) and int(count[1]) > 0
    return module, good, int(count[1]) if count else 0, time.monotonic() - started, result.stdout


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
    args = parser.parse_args()
    index, count = args.part
    chosen, total, failed = (args.names or modules())[index - 1::count], 0, []
    with ThreadPoolExecutor(args.jobs) as pool:
        for module, good, tests, seconds, output in pool.map(run, chosen):
            total += tests
            print(f'{"ok  " if good else "FAIL"} {module}: {tests} tests in {seconds:.1f} s', flush=True)
            if not good:
                failed.append(module)
                print(output, flush=True)
    print(f'{total} tests in {len(chosen)} modules; failed: {", ".join(failed) or "none"}')
    return bool(failed) or not chosen


if __name__ == '__main__':
    sys.exit(main())
