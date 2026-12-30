"""What became of each finding of an inspector. One event of the kind `finding` for each, whose number is the finding's name.

The manager gives it one word in the answer it gives after a failure anyway. What is certain comes from Forge: whether the next commit
changed the file it names, and whether the Mac built what was said not to compile. Whether it is repaired says the next look of the same check.
"""
import json
import re

WORDS = ('right', 'more than asked', 'wrong', 'unclear')
NAMED = re.compile(r'[\w@+-][\w@+./-]*\.[A-Za-z]\w*')
OVERRULED = """EXISTS (SELECT 1 FROM event o JOIN session s ON s.id = json_extract(e.data, '$.session')
    WHERE o.project = e.project AND o.key = 'overruled:' || s.work || ':' || s.head || ':' || s.about || ':' || s.id)"""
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


def before(db, session):
    """What this inspector's check sent back earlier and nobody has looked at again. What the manager took back or did not want is not among them."""
    return [{'finding': e['id'], 'commit': e['head'], 'found': e['text']} for e in db.all(f"""SELECT e.id, json_extract(e.data, '$.head') AS head, json_extract(e.data, '$.text') AS text FROM event e JOIN session m ON m.id = ?
        WHERE e.kind = 'finding' AND e.work = m.work AND e.at <= m.started_at AND json_extract(e.data, '$.check') = m.about AND json_extract(e.data, '$.repaired') IS NULL
        AND coalesce(json_extract(e.data, '$.word'), 'right') IN ('right', 'unclear') AND NOT {OVERRULED} ORDER BY e.id""", session)]


def looked_again(db, session, given, passed):
    """-> what is wrong with this answer, or None. One that is not repaired is a finding again, so nothing passes with it."""
    said = {x['finding']: x['repaired'] is True for x in given}
    asked = [f['finding'] for f in before(db, session)]
    if left := [n for n in asked if n not in said]:
        return f'it does not say whether the findings {left} are repaired'
    if passed and not all(said[n] for n in asked):
        return 'it passes with a finding that is not repaired'
    for n in asked:
        db.write("UPDATE event SET data = json_set(data, '$.repaired', ?) WHERE id = ?", int(said[n]), n)
    return None


def rounds(db, work, found, head):
    """What was sent back, as the engine lists it -> (on this commit, on the ones before it with what is known of each finding now)."""
    now, earlier = [], []
    for f in found:
        if not head or f['commit'] == head:
            now.append(f)
            continue
        rows = db.all(f"SELECT e.data FROM event e WHERE e.work = ? AND e.kind = 'finding' AND json_extract(e.data, '$.head') = ? AND json_extract(e.data, '$.check') = ? AND NOT {OVERRULED} ORDER BY e.id", work, f['commit'], f['check'])
        for d in [json.loads(r['data']) for r in rows] or [{'text': f['finding']}]:
            earlier.append({**f, 'finding': d['text'][:len(f['finding'])], 'repaired': {None: 'not known', 0: 'no', 1: 'yes'}[d.get('repaired')],
                            **({'next_commit_changed_its_file': bool(d['changed'])} if 'changed' in d else {}), **({'manager_said': d['word']} if 'word' in d else {})})
    return now, earlier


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
