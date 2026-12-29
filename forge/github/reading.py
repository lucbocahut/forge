"""What happens on GitHub, turned into facts. It goes on where it stopped, so nothing is missed and nothing counts twice."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from urllib.parse import quote, urlencode

from .wire import Away, No

PAGE = 100
OVERLAP = timedelta(minutes=5)               # GitHub may show a change a little late
STALE = 120                                  # seconds in which GitHub may still show the main branch as it was
SURE = 60                                    # seconds a branch has to look wrong before Forge believes it
SWEEP = 86400                                # once a day: which open issues are gone without a trace

ISSUE = '''query($owner: String!, $name: String!, $number: Int!) { repository(owner: $owner, name: $name) { issue(number: $number) {
  title body state updatedAt createdAt author { __typename login }
  labels(first: 100) { nodes { name } }
  userContentEdits(first: 100) { totalCount nodes { editedAt editor { __typename login } } }
  timelineItems(last: 100, itemTypes: [LABELED_EVENT, RENAMED_TITLE_EVENT, CLOSED_EVENT]) { pageInfo { hasPreviousPage } nodes { __typename
    ... on LabeledEvent { createdAt label { name } actor { __typename login } }
    ... on RenamedTitleEvent { createdAt actor { __typename login } }
    ... on ClosedEvent { createdAt actor { __typename login } } } } } } }'''
COMMENT = '''query($id: ID!) { node(id: $id) { ... on IssueComment { body updatedAt author { __typename login }
  userContentEdits(first: 100) { totalCount nodes { editor { __typename login } } } } } }'''


def who(actor):
    """A login, written as GitHub's other interface does. Nobody for a deleted account."""
    if not isinstance(actor, dict) or not actor.get('login'):
        return ''
    name = actor['login'].lower()
    return name + '[bot]' if actor.get('__typename') == 'Bot' and not name.endswith('[bot]') else name


def short(*parts):
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:16]


class Reading:
    """The half of a Project that only looks."""

    # ---- the project and its main branch

    def look_around(self, now):
        """The project itself: is it still there, and still the same one?"""
        there = self.api('GET', '')
        if type(there.get('id')) is not int or not there.get('default_branch'):
            raise Away('GitHub gave half an answer.')
        known = self.store.get('id')
        if known is None:
            self.store.set(id=there['id'])
        elif known != there['id']:
            raise No(404, 'Another project has this name now.')
        self.main, self.node = there['default_branch'], there.get('node_id')

    def ref(self, branch):
        try:
            found = self.api('GET', '/git/ref/heads/' + quote(branch))
        except No as no:
            if no.status == 404:
                return None
            raise
        return found['object']['sha']

    def tip(self, now):
        """The newest commit of the main branch, as a fact with a number that only grows."""
        seen, s = self.ref(self.main), self.store
        if seen is None:
            raise No(404, 'The main branch is gone.')
        if seen != s.get('tip') and not (seen == s.get('tip_before') and now - s.get('tip_at', 0) < STALE):
            with s.together():
                self.new_tip(now, seen)
        return self.known_tip()

    def new_tip(self, now, commit):
        s = self.store
        version = max(s.get('tip_version', 0) + 1, int(now))      # grows even if this file was lost
        s.set(tip_before=s.get('tip'), tip=commit, tip_version=version, tip_at=now)
        s.fact(f'tip:{version}', kind='tip', project=self.name, tip=commit, version=version)

    def known_tip(self):
        return dict(project=self.name, tip=self.store.get('tip'), version=self.store.get('tip_version', 0))

    # ---- everything that changed

    def read_all(self, now):
        self.tip(now)
        if self.store.get('issues_from') is None:
            self.sweep(now)
            begun = stamp(datetime.fromtimestamp(now, timezone.utc))
            with self.store.together():
                self.store.set(issues_from=begun, comments_from=begun)
        else:
            self.changed('issues', '/issues?state=all', self.on_issue, now)
            self.changed('comments', '/issues/comments?', self.on_comment, now)
            if now - self.store.get('swept_at', 0) > SWEEP:
                self.sweep(now)
        for branch in self.store.all("SELECT * FROM branch WHERE state = 'open'"):
            self.on_branch(now, branch)

    def pages(self, path):
        page = 1
        while True:
            rows = self.rows(f'{path}&per_page={PAGE}&page={page}')
            yield from rows
            if len(rows) < PAGE:
                return
            page += 1

    def rows(self, path):
        rows = self.api('GET', path.replace('?&', '?'))
        if not isinstance(rows, list):
            raise Away('GitHub gave half an answer.')
        return rows

    def changed(self, what, path, each, now):
        """Oldest change first. The next page starts at the last change seen, because the list moves while it is read."""
        at, page = parse(self.store.get(what + '_from')) - OVERLAP, 1
        while True:
            rows = self.rows(path + '&' + urlencode(dict(sort='updated', direction='asc', since=stamp(at), per_page=PAGE, page=page)))
            for row in rows:
                each(now, row)
            last = max([at] + [parse(row['updated_at']) for row in rows])
            if last > parse(self.store.get(what + '_from')):
                with self.store.together():
                    self.store.set(**{what + '_from': stamp(last)})
            if len(rows) < PAGE:
                return
            at, page = (last, 1) if last > at else (at, page + 1)   # a whole page within one second

    # ---- issues

    def on_issue(self, now, row):
        known = self.store.row('SELECT * FROM issue WHERE number = ?', row['number'])
        if 'pull_request' in row or known and known['updated'] == row['updated_at'] or not known and row['state'] != 'open':
            return
        if row['state'] != 'open':
            self.gone(now, known, row['updated_at'])
        elif known and known['updated'] or not row['comments']:
            self.fresh_issue(now, row['number'])
        elif self.fresh_issue(now, row['number'], half=True):         # new here: also read what was said before
            for comment in self.pages(f'/issues/{row["number"]}/comments?'):
                self.on_comment(now, comment)
            with self.store.together():
                self.store.write('UPDATE issue SET updated = ? WHERE number = ?', row['updated_at'], row['number'])

    def gone(self, now, known, updated=''):
        with self.store.together():
            self.save_issue(now, known['number'], dict(open=0, trusted=known['trusted'], title=known['title'], body=known['body'], author=known['author'], updated=updated))

    def fresh_issue(self, now, number, half=False):
        """Read one issue together with who wrote it, all from one moment -> its row, or None when it is gone."""
        owner, name = self.name.split('/')
        try:
            i = self.wire.graph(ISSUE, owner=owner, name=name, number=number)['repository']['issue']
        except No as no:
            if no.status != 404:
                raise
            i = None
        if i is None:
            known = self.store.row('SELECT * FROM issue WHERE number = ?', number)
            if known and known['open']:
                self.gone(now, known)
            return None
        closed = [e for e in i['timelineItems']['nodes'] if e['__typename'] == 'ClosedEvent' and who(e['actor']) == self.me]
        with self.store.together():
            self.save_issue(now, number, dict(open=int(i['state'] == 'OPEN'), trusted=int(self.may_start(i)), title=i['title'], body=i['body'] or '',
                                              author=who(i['author']), updated='' if half else i['updatedAt']))
        return {**self.store.row('SELECT * FROM issue WHERE number = ?', number), 'closed_by_me': len(closed)}

    def may_start(self, i):
        """Whether the words count and the owner wants it done."""
        labels = {row['name'].lower() for row in i['labels']['nodes']}
        if 'hold' in labels:
            return False
        events, edits = i['timelineItems'], i['userContentEdits']
        changes = [(e['createdAt'], who(e['actor'])) for e in events['nodes'] if e['__typename'] == 'RenamedTitleEvent']
        changes += [(e['editedAt'], who(e['editor'])) for e in edits['nodes']]
        whole = edits['totalCount'] <= len(edits['nodes'])
        ready = [e for e in events['nodes'] if e['__typename'] == 'LabeledEvent' and e['label']['name'].lower() == 'ready']
        if 'ready' in labels and ready and who(ready[-1]['actor']) in self.people:
            at = ready[-1]['createdAt']                               # what they saw counts, and what others on the list changed since
            whole = whole or min(e['editedAt'] for e in edits['nodes']) < at
            return whole and all(by in self.people for when, by in changes if when >= at)
        whole = whole and not events['pageInfo']['hasPreviousPage']
        return self.start == 'people' and whole and all(by in self.people for by in [who(i['author']), *(by for _, by in changes)])

    def save_issue(self, now, number, new):
        s, old = self.store, self.store.row('SELECT * FROM issue WHERE number = ?', number)
        if old and new['updated'] and new['updated'] < old['updated']:
            return                                                    # an old picture that came late
        text = hashlib.sha256(json.dumps([new['title'], new['body']]).encode()).hexdigest()
        same = old and (old['open'], old['trusted'], old['text_hash']) == (new['open'], new['trusted'], text)
        version = old['version'] if same else max(old['version'] + 1 if old else 1, int(now))
        s.write('''INSERT INTO issue VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO UPDATE SET version = excluded.version, open = excluded.open, trusted = excluded.trusted,
            title = excluded.title, body = excluded.body, author = excluded.author, text_hash = excluded.text_hash, updated = excluded.updated''',
                number, version, new['open'], new['trusted'], new['title'], new['body'], new['author'], text, new['updated'])
        s.fact(f'issue:{number}:{version}', kind='issue', project=self.name, number=number, version=version, open=bool(new['open']), trusted=bool(new['trusted']),
               title=new['title'], text_hash=text)

    def sweep(self, now):
        """Every open issue. A deleted or moved one leaves no change behind, so ask for each that should be here and is not."""
        there = set()
        for row in self.pages('/issues?state=open&sort=created&direction=asc'):
            there.add(row['number'])
            self.on_issue(now, row)
        for row in self.store.all('SELECT number FROM issue WHERE open'):
            if row['number'] not in there:
                self.fresh_issue(now, row['number'])
        with self.store.together():
            self.store.set(swept_at=now)

    # ---- comments

    def on_comment(self, now, row):
        known = self.store.row('SELECT * FROM comment WHERE id = ?', row['id'])
        author = (row.get('user') or {}).get('login', '').lower()
        if author == self.me or known and known['updated'] == row['updated_at']:
            return
        body, updated, trusted = row['body'] or '', row['updated_at'], author in self.people
        if trusted and row['updated_at'] != row['created_at']:    # somebody else may have changed it
            try:
                c = self.wire.graph(COMMENT, id=row['node_id'])['node']
            except No as no:
                if no.status != 404:
                    raise
                c = None
            if not c:
                return
            edits = c['userContentEdits']
            body, updated = c['body'] or '', c['updatedAt']
            trusted = edits['totalCount'] <= len(edits['nodes']) and all(who(e['editor']) in self.people for e in edits['nodes'])
        number = int(row['issue_url'].rsplit('/', 1)[1])
        with self.store.together():
            self.store.write('''INSERT INTO comment VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO UPDATE SET trusted = excluded.trusted, body = excluded.body, updated = excluded.updated''',
                             row['id'], number, author, int(trusted), body, updated)
            self.store.fact(f'comment:{row["id"]}:{short(body, trusted)}', kind='comment', project=self.name, number=number, comment=row['id'], author=author, trusted=trusted)

    # ---- Forge's own branches

    def on_branch(self, now, b):
        """Is it still ours, is it merged, and what do the public checks say?"""
        s = self.store
        if s.value("SELECT 1 FROM job WHERE state = 'open' AND kind IN ('publish', 'merge', 'again', 'close') AND json_extract(data, '$.work') = ?", b['work']):
            return                                                  # it is being changed right now
        pull = self.api('GET', f'/pulls/{b["pull"]}') if b['pull'] else {'state': 'open'}
        if pull.get('merged') or pull['state'] != 'open':
            state = 'merged' if pull.get('merged') else 'closed'
            with s.together():
                s.write('UPDATE branch SET state = ? WHERE work = ?', state, b['work'])
                s.fact(f'pull:{b["work"]}:{state}', kind='pull', project=self.name, work=b['work'], number=b['pull'], state=state, head=pull['head']['sha'], commit=pull.get('merge_commit_sha') if state == 'merged' else None)
                if state == 'merged' and pull['head']['sha'] == b['head']:
                    self.save_job(now, f'tidy:{b["work"]}', 'tidy', dict(work=b['work']))
            return
        there = self.ref(b['name'])
        if self.own(now, b, there):
            self.on_checks(b)

    def own(self, now, b, there):
        """Whether the branch still ends where Forge left it. None: it looks different, but that may be an old answer."""
        odd, since = None if there == b['head'] else there or 'deleted', b['odd_at']
        with self.store.together():
            if odd != b['odd']:
                since = now
                self.store.write('UPDATE branch SET odd = ?, odd_at = ? WHERE work = ?', odd, now, b['work'])
            if odd and now - since >= SURE:
                self.store.fact(f'strange:{b["work"]}:{b["head"]}:{odd}', kind='strange', project=self.name, work=b['work'], head=b['head'], found=there, why=odd_words(there))
        return True if not odd else False if now - since >= SURE else None

    def on_checks(self, b):
        state, names = self.checks(b['head'])
        if state:
            with self.store.together():
                self.store.fact(f'checks:{b["head"]}:{state}:{short(names)}', kind='checks', project=self.name, work=b['work'], head=b['head'], state=state, failed=names)

    def checks(self, commit):
        """-> (None, 'running', 'passed' or 'failed'; the names of those that failed)"""
        try:
            return self.read_checks(commit)
        except No as no:
            if no.status != 403:
                raise
            return None, []                                           # this login may not see them

    def read_checks(self, commit):
        page, runs = 1, []
        while True:
            answer = self.api('GET', f'/commits/{commit}/check-runs?per_page={PAGE}&page={page}')
            runs += answer['check_runs']
            if len(answer['check_runs']) < PAGE:
                break
            page += 1
        old = self.api('GET', f'/commits/{commit}/status?per_page={PAGE}')['statuses']
        failed = sorted({r['name'] for r in runs if r['status'] == 'completed' and r['conclusion'] not in ('success', 'neutral', 'skipped')}
                        | {r['context'] for r in old if r['state'] in ('failure', 'error')})
        running = any(r['status'] != 'completed' for r in runs) or any(r['state'] == 'pending' for r in old)
        return ('running' if running else 'failed' if failed else 'passed' if runs or old else None), failed


def odd_words(there):
    return 'Someone else changed the branch of this work.' if there else 'Someone deleted the branch of this work.'


def parse(text):
    return datetime.fromisoformat(text.replace('Z', '+00:00'))


def stamp(when):
    return when.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
