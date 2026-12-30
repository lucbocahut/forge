"""What became of each finding of an inspector. One event of the kind `finding` for each, whose number is the finding's name.

The manager gives it one word in the answer it gives after a failure anyway. What is certain comes from Forge: whether the next commit
changed the file it names, and whether the Mac built what was said not to compile.
"""
import json
import re

WORDS = ('right', 'more than asked', 'wrong', 'unclear')
NAMED = re.compile(r'[\w@+-][\w@+./-]*\.[A-Za-z]\w*')
NO_BUILD = re.compile(r"(?:not|n't|never|cannot) (?:even )?(?:compile|build)\b", re.I)


def keep(db, s, found, now):
    for n, (where, text) in enumerate(found):
        db.add('event', project=s['project'], kind='finding', key=f'finding:{s["id"]}:{n}', work=s['work'], at=now, handled_at=now,
               data={'session': s['id'], 'check': s['about'], 'head': s['head'], 'where': where[:300], 'text': text[:4000]})


def open_(db, session):
    """The findings about the failed jobs of this manager's session that have no word yet, as they were when it began."""
    return [{'finding': e['id'], 'work': e['work'], **{k: json.loads(e['data'])[k] for k in ('check', 'head', 'where', 'text')}} for e in db.all('''SELECT e.id, e.work, e.data FROM event e JOIN session m ON m.id = ?
        WHERE e.kind = 'finding' AND e.at <= m.started_at AND json_extract(e.data, '$.word') IS NULL AND e.work IN (SELECT work FROM event WHERE session = m.id AND kind = 'failed') ORDER BY e.id''', session)]


def judge(db, session, given):
    """-> the findings that still have no word. Each gets one word, once."""
    words, left = {x['finding']: x['word'] for x in given if x['word'] in WORDS}, []
    for f in open_(db, session):
        if f['finding'] in words:
            db.write("UPDATE event SET data = json_set(data, '$.word', ?) WHERE id = ?", words[f['finding']], f['finding'])
        else:
            left.append(f['finding'])
    return left


def changed(db, work, head, files):
    """The commit after `head` is there, and changed these files. A finding that names no file stays as it is."""
    for e in db.all("SELECT id, data FROM event WHERE work = ? AND kind = 'finding' AND json_extract(data, '$.head') = ? AND json_extract(data, '$.changed') IS NULL", work, head):
        if named := NAMED.findall(json.loads(e['data'])['where']):
            hit = any(f == n or f.endswith('/' + n) for f in files for n in named)
            db.write("UPDATE event SET data = json_set(data, '$.changed', ?) WHERE id = ?", int(hit), e['id'])


def rates(db):
    """{inspector's id: how often it looked, sent back and was overruled, its minutes for each, and what became of its findings}."""
    out = {r['agent']: {**dict(r), 'words': dict.fromkeys(WORDS, 0), 'named': 0, 'changed': 0, 'built': 0} for r in db.all('''SELECT s.agent, count(*) AS checks, sum(o.id IS NOT NULL OR NOT v.passed) AS back, count(o.id) AS overruled, avg(s.minutes) AS minutes
        FROM session s LEFT JOIN verdict v ON v.work = s.work AND v.head = s.head AND v.name = s.about AND v.session = s.id AND v.counts
        LEFT JOIN event o ON o.project = s.project AND o.key = 'overruled:' || s.work || ':' || s.head || ':' || s.about || ':' || s.id
        WHERE s.task = 'check' AND s.ending = 'done' AND s.about NOT IN ('test', 'mac') AND (v.work IS NOT NULL OR o.id IS NOT NULL) GROUP BY s.agent''')}
    for e in db.all('''SELECT e.data, s.agent, coalesce((SELECT v.passed FROM verdict v WHERE v.work = e.work AND v.head = s.head AND v.name = 'mac'),
            (SELECT p.state = 'passed' FROM public p WHERE p.work = e.work AND p.head = s.head AND json_type(p.failed) = 'object')) AS built
            FROM event e JOIN session s ON s.id = json_extract(e.data, '$.session') WHERE e.kind = 'finding' '''):
        f, r = json.loads(e['data']), out.get(e['agent'])
        if r:
            if 'word' in f:
                r['words'][f['word']] += 1
            r['named'] += 'changed' in f
            r['changed'] += f.get('changed', 0)
            r['built'] += bool(e['built'] and NO_BUILD.search(f['text']))
    return out
