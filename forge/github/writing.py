"""What Forge does on GitHub. Each job was saved first. It looks, does the next missing step and looks again.

A job may stop after any line here and is started again from the top, so every step first asks whether it already happened.
"""
import base64
from datetime import datetime, timezone
import hashlib
import json
import re
from urllib.parse import urlencode

from .reading import SURE, odd_words, parse, stamp
from .source import Bad, carries
from .wire import No

NOTHING = '0' * 40
UNSURE = 120          # seconds after a lost answer until "it is not there" may be believed
CHECKS = 3600         # how long a merge waits for public checks that still run
WORKSHOP = 'forge/workshop'
MAC = '.github/workflows/mac.yml'
REBUILD = 3600        # seconds in which a build that was asked for may still appear
BLOCK = 3 * 1024**2   # bytes of text in one request
MOVE = 'mutation($input: UpdateRefsInput!) { updateRefs(input: $input) { clientMutationId } }'


class Later(Exception):
    def __init__(self, seconds):
        self.seconds = seconds


def mark(key):
    return f'<!-- forge:{hashlib.sha256(key.encode()).hexdigest()[:32]} -->'


def plain(text, limit=60000):
    """Words from an agent. They may not call people, close issues or look like one of Forge's marks."""
    text = str(text).replace('\0', '')[:limit].replace('<!--', '&lt;!--')
    text = re.sub(r'@(?=\w)', '@\u200b', text)
    return re.sub(r'(?i)\b(close[sd]?|fix(?:e[sd])?|resolve[sd]?)\b(?=:?\s+(?:\S*#\d|https?:))', lambda m: m[0][0] + '\u200b' + m[0][1:], text)


class Writing:
    """The half of a Project that changes things on GitHub."""

    def say(self, text, limit=60000):
        """An agent's words, ready for GitHub. A login or key in them stops the job."""
        if carries(str(text).encode(), self.hidden()):
            raise Bad('The text holds a login or a key.')
        return plain(text, limit)

    # ---- a result: one commit, its branch and its pull request

    def do_publish(self, now, job, d, plan):
        s, work = self.store, d['work']
        name, b = f'forge/work-{work}', s.row('SELECT * FROM branch WHERE work = ?', work)
        if b and b['state'] != 'open':
            raise Bad('The pull request of this work is already ' + b['state'] + '.')
        if 'parent' not in plan:
            plan = self.keep(job, plan, parent=b['head'] if b else d['base'], fresh=not b)
        if 'commit' not in plan:
            self.source.need(self.main, d['base'], plan['parent'], *d['with'])
            result = self.source.take(d['bundle'], d['head'], d['base'], plan['parent'], d['with'], self.hidden())
            commit = self.commit(plan['parent'], result, self.say(d['title'], 200) + f'\n\nForge work {work}')
            plan = self.keep(job, plan, commit=commit, files=[c.path for c in result.changes], holds=list(result.holds))
        self.put(now, job, d, plan, b, name)

    def do_update(self, now, job, d, plan):
        """Bring the branch of a work up to date with the main version `tip`. It gets a new commit, which has to be checked again."""
        b = self.store.row('SELECT * FROM branch WHERE work = ?', d['work'])
        if not b or b['state'] != 'open' or b['head'] != d['head']:
            raise Bad('This is not the commit of this work any more.')
        if 'commit' not in plan:
            self.source.need(self.main, d['head'], d['tip'])
            result = self.source.join(d['head'], d['tip'], self.hidden())
            commit = self.commit(d['tip'], result, f'Bring it up to date with the main version\n\nForge work {d["work"]}')
            plan = self.keep(job, plan, parent=d['head'], fresh=False, commit=commit, files=[c.path for c in result.changes], holds=[d['tip']])
        self.put(now, job, d, plan, b, b['name'])

    def put(self, now, job, d, plan, b, name):
        """The commit is made. Now its branch and its pull request."""
        s, work = self.store, d['work']
        there, before = self.ref(name), None if plan['fresh'] else plan['parent']
        if there != plan['commit']:
            if there != before:
                if (self.own(now, b, there) if b else self.persists(now, job, plan, 'odd', SURE)) is None:
                    raise Later(20)
                raise Bad(odd_words(there))
            self.move(name, before, plan['commit'])
        with s.together():
            s.write('''INSERT INTO branch (work, name, head) VALUES (?, ?, ?) ON CONFLICT (work) DO UPDATE SET head = excluded.head, odd = NULL, odd_at = NULL''', work, name, plan['commit'])
        pull = self.pull(now, job, d, name, b['pull'] if b else None)
        with s.together():
            s.write('UPDATE branch SET pull = ? WHERE work = ?', pull, work)
            self.finish(job, True, kind='published', work=work, head=plan['commit'], pull=pull, files=plan['files'], **{'with': plan.get('holds', [])})

    def commit(self, parent, result, message):
        """Build the same tree on GitHub. It is right when GitHub names it with the same number. GitHub signs the commit."""
        tree, block, size = self.api('GET', f'/git/commits/{parent}')['tree']['sha'], [], 0
        blocks = [[dict(path=c.path, mode='100644', type='blob', sha=None) for c in result.changes if c.mode is None]]
        for c in result.changes:
            if c.mode is None:
                continue
            row = dict(path=c.path, mode=c.mode, type='commit' if c.mode == '160000' else 'blob')
            try:
                words = None if c.content is None or b'\0' in c.content else c.content.decode()
            except UnicodeDecodeError:
                words = None
            if words is not None:
                row['content'], size = words, size + len(c.content)
            else:
                row['sha'] = c.oid
                if c.content is not None:
                    self.api('POST', '/git/blobs', dict(encoding='base64', content=base64.b64encode(c.content).decode()))
            block.append(row)
            if size > BLOCK:
                blocks.append(block)
                block, size = [], 0
        for rows in filter(None, blocks + [block]):
            tree = self.api('POST', '/git/trees', dict(base_tree=tree, tree=rows))['sha']
        if tree != result.tree:
            raise Bad('GitHub could not take over these files exactly.')
        return self.api('POST', '/git/commits', dict(message=message, tree=tree, parents=list(result.parents)))['sha']

    def move(self, name, before, after):
        """Change where a branch ends, only if it ends at `before` right now."""
        try:
            self.wire.graph(MOVE, input=dict(repositoryId=self.node, refUpdates=[dict(
                name='refs/heads/' + name, beforeOid=before or NOTHING, afterOid=after or NOTHING, force=False)]))
        except No as no:
            there = self.ref(name)
            if there == after:
                return
            if there == before:
                raise No(no.status, no.words) from None
            raise Later(1) from None          # it changed meanwhile: look again from the top
        if self.ref(name) != after:
            raise Later(5)

    def pull(self, now, job, d, name, number):
        if number:
            found = self.api('GET', f'/pulls/{number}')
        else:
            rows = self.rows('/pulls?' + urlencode(dict(state='all', head=self.name.split('/')[0] + ':' + name, base=self.main)))
            found = max(rows, key=lambda r: r['number'], default=None)
        if found is None:
            links = ''.join(f'\n\nFor #{n}.' for n in d['issues'])
            try:
                found = self.api('POST', '/pulls', dict(title=self.say(d['title'], 200), body=self.say(d['text']) + links, head=name, base=self.main))
            except No as no:
                if no.status == 422 and 'already exists' in no.words:
                    raise Later(5) from None                         # an earlier try did arrive
                raise
        if found['state'] != 'open':
            raise Bad('The pull request of this work was closed.')
        return found['number']

    # ---- merging

    def do_merge(self, now, job, d, plan):
        """Merge exactly the commit that was checked, onto exactly the main branch it was checked with."""
        s, b = self.store, self.store.row('SELECT * FROM branch WHERE work = ?', d['work'])
        if not b or not b['pull']:
            raise Bad('This work has no pull request.')
        pull = self.api('GET', f'/pulls/{b["pull"]}')
        if pull['merged']:
            return self.merged(now, job, d, b, pull)
        unsure = job['sent_at'] is not None and now - job['sent_at'] < UNSURE
        if unsure and plan.get('lost'):
            raise Later(10)                                          # an earlier request may still arrive
        if pull['state'] != 'open':
            raise Bad('The pull request of this work was closed.')
        there = self.ref(b['name'])
        ours = self.own(now, b, there)
        if ours is None:
            raise Later(20)
        if not ours or d['head'] != b['head']:
            raise Bad('The branch does not end at the commit that was checked.')
        if self.tip(now)['tip'] != d['tip']:
            raise Bad('The main branch moved.')
        if pull['base']['ref'] != self.main:
            raise Bad('The pull request does not go to the main branch.')
        if pull['head']['sha'] != d['head'] or pull['mergeable'] is None:
            self.wait_for(now, job, plan, 'look', 300, 5, 'GitHub does not say whether it can be merged.')
        if pull['mergeable'] is False:
            raise Bad('GitHub says it does not fit with the main branch.')
        if pull.get('mergeable_state') == 'blocked' and self.checks(d['head'])[0] in (None, 'running'):
            self.wait_for(now, job, plan, 'checks', CHECKS, 30, 'GitHub does not allow it yet, also after an hour.')
        self.keep(job, plan, sent=now, lost=True)
        try:
            self.api('PUT', f'/pulls/{b["pull"]}/merge', dict(sha=d['head'], merge_method='merge'))
        except No as no:
            pull = self.api('GET', f'/pulls/{b["pull"]}')
            if not pull['merged']:
                self.keep(job, plan, lost=False)
                if no.status == 403:
                    raise
                raise Bad(f'GitHub did not merge it ({no.status}). {plain(no.words, 200)}') from None
            return self.merged(now, job, d, b, pull)
        raise Later(0)                                               # a kind answer is no proof: look

    def persists(self, now, job, plan, what, seconds):
        """Whether something was already so this long ago -> True, or None for not yet"""
        if what not in plan:
            self.keep(job, plan, **{what: now})
        return now - plan[what] >= seconds or None

    def wait_for(self, now, job, plan, what, most, pause, why):
        if self.persists(now, job, plan, what, most):
            raise Bad(why)
        raise Later(pause)

    def merged(self, now, job, d, b, pull):
        s = self.store
        if pull['head']['sha'] != d['head']:
            with s.together():
                s.write("UPDATE branch SET state = 'merged' WHERE work = ?", b['work'])
            raise Bad('Someone merged another commit of this work.')
        commit = pull['merge_commit_sha']
        on = self.api('GET', f'/git/commits/{commit}')['parents'][0]['sha']
        with s.together():
            s.write("UPDATE branch SET state = 'merged' WHERE work = ?", b['work'])
            if s.get('tip') != commit and s.get('tip') == d['tip']:
                self.new_tip(now, commit)
            self.save_job(now, f'tidy:{b["work"]}', 'tidy', dict(work=b['work']))
            self.finish(job, True, **{**self.known_tip(), 'tip': commit}, on=on)

    def do_again(self, now, job, d, plan):
        """Have the same commit built once more. Forge may not restart a build, but opening the pull request again starts one."""
        b = self.store.row('SELECT * FROM branch WHERE work = ?', d['work'])
        if not b or not b['pull'] or b['head'] != d['head']:
            raise Bad('This is not the commit of this work any more.')
        at = f'/pulls/{b["pull"]}'
        pull = self.api('GET', at)
        if pull['merged'] or pull['head']['sha'] != d['head']:
            raise Bad('The pull request changed meanwhile.')
        if 'closing' not in plan:
            newest, last = self.builds(d['head']), self.asked_again(d['head'])
            seen = self.seen_build(d['head'])
            before = max([seen, *(place(r) for r in newest)])
            if last and now - last[1] < REBUILD and seen <= last[0] and not any(place(r) > last[0] and r['status'] == 'completed' for r in newest):
                # That build is still on its way, and asking again would only stop it.
                if self.store.value("SELECT 1 FROM job WHERE kind = 'again' AND state = 'open' AND id < ? AND json_extract(data, '$.head') = ?", job['id'], d['head']):
                    raise Later(5)                                   # it has closed the pull request and still has to open it
                if pull['state'] == 'open':
                    with self.store.together():
                        return self.finish(job, True, work=b['work'])
        if 'closing' not in plan:
            if pull['state'] != 'open':
                raise Bad('The pull request of this work was closed.')
            plan = self.keep(job, plan, closing=True, before=before, at=now)
        if 'opening' not in plan:
            if self.api('PATCH', at, dict(state='closed'))['state'] != 'closed':
                raise Later(5)
            plan = self.keep(job, plan, opening=True)
        if self.api('PATCH', at, dict(state='open'))['state'] != 'open':       # also when it is open: an old answer may say so
            raise Later(5)
        with self.store.together():
            self.finish(job, True, work=b['work'])

    def builds(self, head=None):
        """The Mac builds of this commit that GitHub shows now, or the newest of all commits. A new one may be missing for a while."""
        try:
            runs = self.api('GET', f'/actions/runs?{f"head_sha={head}&" if head else ""}event=pull_request&per_page=100')['workflow_runs']
        except No as no:
            if no.status != 404:
                raise
            return []
        return [r for r in runs if head in (None, r['head_sha']) and r['path'] == MAC and r['event'] == 'pull_request'
                and all((r.get(k) or {}).get('full_name') == self.name for k in ('repository', 'head_repository'))]

    def jobs(self, run, attempt):
        return self.api('GET', f'/actions/runs/{run}/attempts/{attempt}/jobs?per_page=100')['jobs']

    def asked_again(self, head):
        """The last time this commit was to be built once more -> (its newest build before that, when), or None. Only a newer build answers it."""
        plan = self.store.value("""SELECT plan FROM job WHERE kind = 'again' AND json_extract(data, '$.head') = ? AND json_extract(plan, '$.before') IS NOT NULL ORDER BY id DESC LIMIT 1""", head)
        return plan and (tuple(json.loads(plan)['before']), json.loads(plan)['at'])

    def seen_build(self, head):
        return tuple(json.loads(self.store.get(f'build:{head}', '[0, 0]')))

    def saw_build(self, head, build):
        """Remember the build an answer was about. GitHub may leave it out of its list a moment later."""
        if build > self.seen_build(head):
            self.store.set(**{f'build:{head}': json.dumps(build)})

    def do_workshop(self, now, job, d, plan):
        """Start the job in which a builder uses the Mac: open its pull request again. That one stays for good, holds no change and is never merged."""
        at = f'/pulls/{int(d["pull"])}'
        pull = self.api('GET', at)
        if pull['merged'] or pull['head']['ref'] != WORKSHOP or ((pull['head'].get('repo') or {}).get('full_name') or '').lower() != self.name.lower() or pull['base']['ref'] != self.main or pull['changed_files']:
            raise Bad(f'Pull request {int(d["pull"])} is not the empty one from {WORKSHOP} to the main branch.')
        if 'opening' not in plan:
            if pull['state'] == 'open' and self.api('PATCH', at, dict(state='closed'))['state'] != 'closed':
                raise Later(5)
            plan = self.keep(job, plan, opening=True)
        if self.api('PATCH', at, dict(state='open'))['state'] != 'open':
            raise Later(5)
        with self.store.together():
            self.finish(job, True)

    def do_tidy(self, now, job, d, plan):
        """Remove a branch that Forge made, that is merged and that nobody touched since."""
        b = self.store.row('SELECT * FROM branch WHERE work = ?', d['work'])
        there = self.ref(b['name'])
        if there is not None:
            pull = self.api('GET', f'/pulls/{b["pull"]}')
            if there != b['head'] or not pull['merged'] or pull['head']['sha'] != there or b['name'] != f'forge/work-{b["work"]}':
                raise Bad('The branch holds something that is not merged, so it stays.')
            self.move(b['name'], there, None)
        with self.store.together():
            self.finish(job, True, kind='tidied', work=b['work'])

    # ---- words

    def do_issue(self, now, job, d, plan):
        body = self.say(d.get('text') or 'Found by Forge while looking around.')
        if d.get('urgent'):
            body = 'Urgent.\n\n' + body
        body += ''.join('\n- ' + self.say(x, 300) for x in d.get('rest', []))
        found = self.once(now, job, plan, '/issues', '/issues?state=all&sort=created&direction=desc',
                          dict(title=self.say(d['title'], 250), body=body + '\n\n' + mark(job['key'])), newest=True)
        with self.store.together():
            self.finish(job, True, number=found['number'])

    def do_comment(self, now, job, d, plan):
        at = f'/issues/{int(d["number"])}/comments'
        found = self.once(now, job, plan, at, at + '?' + urlencode(dict(since=stamp(began(job)))), dict(body=self.say(d['text']) + '\n\n' + mark(job['key'])))
        with self.store.together():
            self.finish(job, True, kind='commented', number=d['number'], comment=found['id'])

    def once(self, now, job, plan, path, where, data, newest=False):
        """Write something GitHub would gladly write twice. Forge's mark in it shows whether it is there."""
        for row in self.pages(where):
            if (row.get('user') or {}).get('login', '').lower() == self.me and mark(job['key']) in (row.get('body') or ''):
                return row
            if newest and parse(row['created_at']) < began(job):
                break
        if job['sent_at'] is not None and plan.get('lost') and now - job['sent_at'] < UNSURE:
            raise Later(15)
        self.keep(job, plan, sent=now, lost=True)
        try:
            return self.api('POST', path, data)
        except No:
            self.keep(job, plan, lost=False)
            raise

    def do_close(self, now, job, d, plan):
        """Close an issue, unless it changed since. If a person opens it again afterwards, it stays open."""
        if d.get('work'):
            return self.close_pull(now, job, d, plan)
        issue = self.fresh_issue(now, int(d['number']))
        if issue and issue['open'] and not issue['closed_by_me'] > plan.get('before', issue['closed_by_me']):
            if issue['version'] != d['version']:
                raise Bad('The issue changed meanwhile.')
            if 'before' not in plan:
                plan = self.keep(job, plan, before=issue['closed_by_me'])
            self.api('PATCH', f'/issues/{int(d["number"])}', dict(state='closed', state_reason='completed'))
            self.fresh_issue(now, int(d['number']))
        with self.store.together():
            self.finish(job, True)

    def close_pull(self, now, job, d, plan):
        """Close Forge's own pull request of work that nobody wants any more. What somebody else added to stays open, and so does the branch."""
        b = self.store.row('SELECT * FROM branch WHERE work = ?', d['work'])
        if b and b['pull'] and self.still_ours(now, b):
            at = f'/issues/{b["pull"]}/comments'
            self.once(now, job, plan, at, at + '?' + urlencode(dict(since=stamp(began(job)))), dict(body=self.say(d['text']) + '\n\n' + mark(job['key'])))
            if self.still_ours(now, b) and self.api('PATCH', f'/pulls/{b["pull"]}', dict(state='closed'))['state'] != 'closed':
                raise Later(5)
        with self.store.together():
            self.finish(job, True, work=d['work'])

    def still_ours(self, now, b):
        """Whether this pull request is open and holds only what Forge put there."""
        pull = self.api('GET', f'/pulls/{b["pull"]}')
        if pull['merged'] or pull['state'] != 'open':
            return False
        ours = self.own(now, b, self.ref(b['name']))
        if ours is False:
            raise Bad('Somebody else changed its branch, so its pull request stays open.')
        if ours is None or pull['head']['sha'] != b['head']:       # perhaps an old answer
            raise Later(15)
        return True

    def do_sync(self, now, job, d, plan):
        self.read_all(now)
        with self.store.together():
            self.finish(job, True, issues=[], tip=self.known_tip())  # the issues went ahead as facts of their own

    # ---- jobs

    def save_job(self, now, key, kind, data):
        return self.store.write('INSERT OR IGNORE INTO job (key, kind, data, made_at) VALUES (?, ?, ?, ?)', key, kind, json.dumps(data), now).rowcount

    def keep(self, job, plan, sent=None, **more):
        """Remember how far a job got, before the next thing is sent."""
        plan.update(more)
        with self.store.together():
            self.store.write('UPDATE job SET plan = ?, sent_at = coalesce(?, sent_at) WHERE id = ?', json.dumps(plan), sent, job['id'])
        return plan

    def finish(self, job, ok, kind='effect', **more):
        """The job ends, and the engine hears it, in the same moment."""
        self.store.write('UPDATE job SET state = ? WHERE id = ?', 'done' if ok else 'refused', job['id'])
        self.store.fact('job:' + job['key'], **{'project': self.name, **more, 'kind': kind, 'key': job['key'], 'ok': ok})

    def refuse(self, now, job, why):
        kind = {'publish': 'published', 'comment': 'commented', 'tidy': 'tidied'}.get(job['kind'], 'effect')
        d = json.loads(job['data'])
        with self.store.together():
            self.finish(job, False, kind=kind, why=why, **({'work': d['work']} if 'work' in d else {}), **(self.known_tip() if job['kind'] == 'merge' else {}))


def place(run):
    """Which build is the newer one: a new run, or the same run once more."""
    return run['run_number'], run['run_attempt']


def began(job):
    return datetime.fromtimestamp(max(0, job['made_at'] - 3600), timezone.utc)     # the clocks may differ
