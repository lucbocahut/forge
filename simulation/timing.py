"""Where the time went: reads a recording and says for each job what it was doing, or what it was waiting for, minute by minute.

    python3 -m simulation.timing FILE

A job's clock runs from the moment it was planned until it shipped. Every minute of it is counted once.
"""
import argparse
import collections
import json
import statistics

from .record import apply

WORKING = ('building', 'repairing', 'tests', 'inspection', 'release')


def state_of(state, w):
    """What this unfinished job is doing now, in a word or two."""
    now = next((s for s in state['sessions'].values() if s['work'] == w['id'] and s['ended'] is None), None)
    if now:
        if now['task'] == 'build':
            return 'repairing' if w['repairs'] or w['head'] else 'building'
        return 'tests' if now['about'] == 'test' else 'inspection'
    turn = next((t for t in state['queue'].values() if t['work'] == w['id']), None)
    if turn is None:
        if w['stage'] == 'dock':
            merged = w['id'] in state['merged']
            running = any(r['state'] == 'running' and r['project'] == w['project'] for r in state['releases'].values())
            return 'release' if merged and running else 'waits for a release' if merged else 'waits to merge'
        if w['after'] is not None and w['after'] not in state['merged']:
            return 'waits for an earlier job'
        return 'waits for another answer'          # of the person, the manager, or the tests of the main version
    if turn['agent'] is None:
        return 'waits for a model or machine'
    if any(s['agent'] == turn['agent'] and s['ended'] is None for s in state['sessions'].values()):
        return 'waits for a busy agent'
    return 'waits for room'                        # or for the agent's last container to be gone


def timing(recording):
    """-> {work: {'title', 'project', 'shipped', 'minutes': {what: minutes}}}, only for work planned during the recording."""
    state = json.loads(json.dumps(recording['start']), object_hook=lambda d: {int(k) if k.isdigit() else k: v for k, v in d.items()})
    state['merged'] = {i for i, w in state['work'].items() if w['stage'] == 'shipped'}
    jobs, open_, last = {}, {}, state['at']
    for event in recording['events']:
        if event['at'] > last:
            for i, what in open_.items():
                jobs[i]['minutes'][what] += event['at'] - last
            last = event['at']
        apply(state, event)
        if event['kind'] == 'work_added':
            jobs[event['work']] = {'title': event['title'], 'project': event['project'], 'shipped': False, 'minutes': collections.Counter()}
        elif event['kind'] == 'merged':
            state['merged'].add(event['work'])
        open_ = {}
        for i, job in jobs.items():
            w = state['work'][i]
            job['shipped'] = w['stage'] == 'shipped'
            if w['stage'] not in ('shipped', 'dropped'):
                open_[i] = state_of(state, w)
    return jobs


def summary(jobs):
    """Shipped jobs only: how long they took, and the average minutes of each part, the largest first."""
    done = [j for j in jobs.values() if j['shipped']]
    if not done:
        return {'jobs': 0}
    total, parts = sorted(sum(j['minutes'].values()) for j in done), collections.Counter()
    for j in done:
        parts.update(j['minutes'])
    return {'jobs': len(done), 'median': statistics.median(total), 'slowest tenth': total[int(.9 * len(total))],
            'parts': {k: v / len(done) for k, v in parts.most_common() if v}}


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('file')
    with open(parser.parse_args().file) as f:
        jobs = timing(json.load(f))
    s = summary(jobs)
    if not s['jobs']:
        print('Nothing shipped in this recording.')
        return
    print(f"{s['jobs']} jobs shipped. Usual time {s['median']:.0f} minutes, slowest tenth {s['slowest tenth']:.0f} or more. An average job:")
    for what, minutes in s['parts'].items():
        print(f"  {minutes:6.1f}  {what}")
    print('Slowest jobs:')
    for job in sorted((j for j in jobs.values() if j['shipped']), key=lambda j: -sum(j['minutes'].values()))[:5]:
        print(f"  {sum(job['minutes'].values()):6.0f}  {job['title']} ({job['project']}): " + ', '.join(f'{what} {m:.0f}' for what, m in job['minutes'].most_common(3)))


if __name__ == '__main__':
    main()
