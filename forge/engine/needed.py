"""Whether a build that has just got the Mac is still worth its minutes. Asked by the build itself, see docs/mac.md.

It changes nothing, so any thread may ask with a store of its own. When in doubt a commit is built. One that was left out by
mistake costs time, but no answer: when its turn comes the engine has it built, as after a mistake of the Mac.
"""
import json

from .reports import awaits_simulator


def unneeded(engine, project, head):
    """None: build it. Otherwise why not: 'over', 'replaced', 'refused' or 'behind'."""
    db = engine.db
    w = db.row('''SELECT w.*, g.stage, p.tip, p.state FROM work w JOIN project p ON p.id = w.project JOIN stage g ON g.work = w.id WHERE p.name = ? AND w.head = ?
        ORDER BY w.merged IS NOT NULL OR w.dropped IS NOT NULL, w.id DESC LIMIT 1''', project, head)
    if not w:                              # not of Forge, or not known yet, or an earlier commit of a work
        w = db.row('''SELECT w.*, p.state FROM session s JOIN work w ON w.id = s.work JOIN project p ON p.id = w.project
            WHERE p.name = ? AND ? IN (s.head, s.made) ORDER BY s.id DESC LIMIT 1''', project, head)
        return None if not w or w['state'] != 'on' or on_its_way(db, w) else 'over' if finished(w) else 'replaced'
    if w['state'] != 'on' or on_its_way(db, w):
        return None
    if finished(w):
        return 'over'
    if awaits_simulator(db, project, head):
        return None                        # its inspector needs the app, whatever else is known
    if w['stage'] == 'workshop':           # refused. What the Mac says still helps the next builder, if there is none yet and nobody else waits
        return 'refused' if engine.open_session(w['id']) or engine.mac_checks(engine.t) else None
    if w['stage'] != 'inspection' or 'mac' not in json.loads(w['checks']) or w['built_on'] == w['tip']:
        return None
    p = db.row('SELECT * FROM project WHERE id = ?', w['project'])
    return 'behind' if not set(engine.left(p, w)) - {'mac', 'simulator'} or up_to_date(engine) else None


def finished(w):
    return w['merged'] is not None or w['dropped'] is not None


def on_its_way(db, w):
    """GitHub may have a commit that the engine has not heard of."""
    return db.value("SELECT 1 FROM effect WHERE work = ? AND kind IN ('publish', 'update') AND state = 'open'", w['id'])


def up_to_date(engine):
    """Whether a commit on top of its main branch waits for the Mac, in any project. It can be merged; one that is behind cannot, whatever the Mac says."""
    return any(w['built_on'] == p['tip'] and not w['held'] and 'mac' in engine.left(p, w) for p in engine.projects() if 'mac' in json.loads(p['checks']) for w in engine.works(p, 'inspection'))
