-- The engine's store. Facts only: the stage of work, the place of an agent and every queue follow from them.
-- Times are seconds, given by the caller. Text written by a model or a stranger is data; nothing here runs it.
CREATE TABLE setting (name TEXT PRIMARY KEY, value) WITHOUT ROWID;   -- mode, day_minutes, clock (as given), time (the engine's own)

CREATE TABLE machine (                                               -- what forge/machines/allocate.py wants to know, and its last report
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
  size_mb INTEGER NOT NULL CHECK (size_mb > 0), fixed_mb INTEGER NOT NULL DEFAULT 0 CHECK (fixed_mb BETWEEN 0 AND size_mb), -- fixed: never for agents
  inside INTEGER REFERENCES machine CHECK (inside <> id),            -- a Linux machine on a Mac takes its size from it
  processors INTEGER NOT NULL DEFAULT 1, offers TEXT NOT NULL DEFAULT '{}',        -- {"xcode": 1}: how many agents at a time; null: any number
  up INTEGER NOT NULL DEFAULT 1, heard_at REAL, down_at REAL, disk REAL NOT NULL DEFAULT 0,       -- disk: the part in use, 0 to 1
  version INTEGER NOT NULL DEFAULT 0, boot INTEGER NOT NULL DEFAULT 0, power TEXT); -- both numbers only grow; power: the state in forge/machines/power.py, empty: unknown

CREATE TABLE model (                                                 -- a program with a sign-in, such as claude or codex
  name TEXT PRIMARY KEY, state TEXT NOT NULL DEFAULT 'ok' CHECK (state IN ('ok', 'limit', 'signed out')),
  until REAL, sure INTEGER NOT NULL DEFAULT 0,                       -- sure: somebody said when the limit ends; otherwise it is only when to try again
  used REAL CHECK (used BETWEEN 0 AND 1),                            -- the part of the limit that is used; empty: unknown
  since REAL NOT NULL DEFAULT 0, version INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID;

CREATE TABLE project (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, rank INTEGER NOT NULL,          -- the person's order; the lowest goes first
  state TEXT NOT NULL DEFAULT 'off' CHECK (state IN ('off', 'on', 'stopped')),
  ship TEXT NOT NULL CHECK (ship IN ('merge', 'script', 'iphone')),
  checks TEXT NOT NULL DEFAULT '["test","code"]',                    -- always required, in this order
  checks_when TEXT NOT NULL DEFAULT '{}',                            -- {"security": ["**/auth*"]}: one more when such a file changed
  scans TEXT NOT NULL DEFAULT '[]',                                  -- [{"name": "logs", "every": 86400}]
  tip TEXT NOT NULL, tip_version INTEGER NOT NULL DEFAULT 0,         -- the newest commit seen on the main branch
  lock TEXT, lock_tip TEXT, lock_version INTEGER NOT NULL DEFAULT 0, -- what installed packages depend on, and the main version that is about
  live TEXT, synced_at REAL NOT NULL DEFAULT 0);                     -- live: the release that last worked

CREATE TABLE agent (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
  role TEXT NOT NULL CHECK (role IN ('manager', 'builder', 'watch', 'test', 'code', 'tryout', 'privacy', 'security', 'simulator', 'mac')),
  model TEXT REFERENCES model, machine INTEGER REFERENCES machine, memory_mb INTEGER NOT NULL CHECK (memory_mb >= 0),
  needs TEXT NOT NULL DEFAULT '[]', can TEXT NOT NULL DEFAULT '[]',               -- needs: what its machine must offer (machine empty: any that does). can: what jobs may ask of it
  manages INTEGER UNIQUE REFERENCES project, active INTEGER NOT NULL DEFAULT 1,
  CHECK ((role = 'manager') = (manages IS NOT NULL)), CHECK ((role IN ('test', 'mac')) = (model IS NULL)));
CREATE TABLE allowed (project INTEGER NOT NULL REFERENCES project, agent INTEGER NOT NULL REFERENCES agent, PRIMARY KEY (project, agent)) WITHOUT ROWID;

CREATE TABLE issue (
  project INTEGER NOT NULL REFERENCES project, number INTEGER NOT NULL, version INTEGER NOT NULL, open INTEGER NOT NULL,
  trusted INTEGER NOT NULL, title TEXT NOT NULL, text_hash TEXT NOT NULL DEFAULT '', PRIMARY KEY (project, number)) WITHOUT ROWID;

CREATE TABLE work (
  id INTEGER PRIMARY KEY AUTOINCREMENT, project INTEGER NOT NULL REFERENCES project, title TEXT NOT NULL, why TEXT NOT NULL,
  cause TEXT UNIQUE,                                                 -- work the engine makes itself, once for each cause
  repairs TEXT CHECK (repairs IN ('main', 'release')), release INTEGER REFERENCES release,
  urgent INTEGER NOT NULL DEFAULT 0, rank INTEGER NOT NULL DEFAULT 0, after INTEGER REFERENCES work,
  checks TEXT NOT NULL, needs TEXT NOT NULL DEFAULT '[]', wish INTEGER REFERENCES agent, wish_by TEXT CHECK (wish_by IN ('manager', 'person')),
  minutes_limit REAL NOT NULL, fresh_from INTEGER NOT NULL DEFAULT 0, -- failures of sessions up to this one are forgiven
  final INTEGER NOT NULL DEFAULT 0, permit INTEGER REFERENCES question, -- a step that cannot be undone, and the option that allowed it
  head TEXT UNIQUE, pull INTEGER, merged TEXT, dropped TEXT,         -- head: the commit on GitHub, as GitHub signed it
  built_on TEXT,                                                     -- the newest main version that is in it; a Mac build is only about head with this one
  merged_on TEXT, merged_by TEXT CHECK (merged_by IN ('forge', 'person')), -- the main version it was merged onto
  stop TEXT, strange TEXT,                                           -- why it must stop; what somebody else put on its branch
  made_at REAL NOT NULL, CHECK (merged IS NULL OR dropped IS NULL));
CREATE INDEX work_open ON work (project) WHERE merged IS NULL AND dropped IS NULL;
CREATE INDEX work_merged ON work (project, merged) WHERE merged IS NOT NULL;
CREATE TABLE work_issue (work INTEGER NOT NULL REFERENCES work, project INTEGER NOT NULL, number INTEGER NOT NULL,
  PRIMARY KEY (work, number), FOREIGN KEY (project, number) REFERENCES issue) WITHOUT ROWID;
CREATE INDEX issue_work ON work_issue (project, number);

CREATE TABLE session (                                               -- one turn of one agent; it runs until it has ended
  id INTEGER PRIMARY KEY AUTOINCREMENT, agent INTEGER NOT NULL REFERENCES agent, machine INTEGER NOT NULL REFERENCES machine, memory_mb INTEGER NOT NULL, -- booked until released
  project INTEGER NOT NULL REFERENCES project, work INTEGER REFERENCES work,
  task TEXT NOT NULL CHECK (task IN ('manage', 'scan', 'build', 'check', 'ready')), about TEXT NOT NULL DEFAULT '',
  on_mac INTEGER GENERATED ALWAYS AS (task = 'check' AND about = 'mac'),            -- GitHub builds it on the Mac: no container, so no machine reports it
  head TEXT, tip TEXT, continues INTEGER REFERENCES session, reason TEXT NOT NULL, fence TEXT NOT NULL UNIQUE,
  started_at REAL NOT NULL, seen INTEGER,  -- seen: the machine's report that it runs
  progress_at REAL NOT NULL, deadline REAL NOT NULL,
  ended_at REAL, ending TEXT CHECK (ending IN ('done', 'lost', 'quiet', 'late', 'failed', 'away', 'paused', 'dropped')),
  model TEXT, made TEXT,                                             -- the model as it was then; the commit it handed in
  tokens_in INTEGER, tokens_cached INTEGER, tokens_out INTEGER,      -- as reported; empty when nobody said
  minutes REAL NOT NULL DEFAULT 0, released_at REAL,                 -- released: its container is proven gone
  CHECK ((ended_at IS NULL) = (ending IS NULL)), CHECK (task <> 'build' OR work IS NOT NULL));
CREATE UNIQUE INDEX one_place ON session (agent) WHERE ended_at IS NULL;
CREATE UNIQUE INDEX one_agent ON session (work) WHERE ended_at IS NULL;
CREATE INDEX session_work ON session (work, id);
CREATE INDEX session_time ON session (started_at);
CREATE INDEX session_scan ON session (project, about, id) WHERE task = 'scan';
CREATE INDEX session_ready ON session (project, machine, id) WHERE task = 'ready';
CREATE INDEX session_holds ON session (machine) WHERE released_at IS NULL;

CREATE TABLE event (                                                 -- wakes a manager, once
  id INTEGER PRIMARY KEY, project INTEGER NOT NULL REFERENCES project, kind TEXT NOT NULL, key TEXT NOT NULL, work INTEGER REFERENCES work, number INTEGER,
  data TEXT NOT NULL DEFAULT '{}', at REAL NOT NULL, session INTEGER REFERENCES session, tries INTEGER NOT NULL DEFAULT 0, handled_at REAL, UNIQUE (project, key));
CREATE INDEX event_open ON event (project, id) WHERE handled_at IS NULL;

CREATE TABLE waiting (                                               -- every turn that could start but has nowhere to; written anew at each step
  turn TEXT PRIMARY KEY, project INTEGER NOT NULL REFERENCES project, work INTEGER REFERENCES work, task TEXT NOT NULL, about TEXT NOT NULL,
  since REAL NOT NULL, no_room_since REAL, until REAL,
  code TEXT NOT NULL, data TEXT NOT NULL DEFAULT '{}') WITHOUT ROWID; -- code: 'day used up' or one of CODES in forge/machines/allocate.py; data: the agent (its id), machine, model or thing it is about

CREATE TABLE trial (                                                 -- the tests, run on head and tip together. head '': the main branch alone
  session INTEGER PRIMARY KEY REFERENCES session, project INTEGER NOT NULL REFERENCES project, head TEXT NOT NULL, tip TEXT NOT NULL,
  result TEXT NOT NULL CHECK (result IN ('passed', 'failed', 'conflict')));
CREATE INDEX trial_on ON trial (project, head, tip);
CREATE TABLE public (                                                -- what the public checks on GitHub say about a commit
  work INTEGER NOT NULL REFERENCES work, head TEXT NOT NULL, state TEXT NOT NULL CHECK (state IN ('running', 'passed', 'failed')),
  failed TEXT NOT NULL DEFAULT '[]', after INTEGER NOT NULL, PRIMARY KEY (work, head)) WITHOUT ROWID;           -- after: the newest session then
CREATE TABLE verdict (                                               -- what an inspector decided about one commit
  work INTEGER NOT NULL REFERENCES work, head TEXT NOT NULL, name TEXT NOT NULL, passed INTEGER NOT NULL CHECK (passed IN (0, 1)),
  counts INTEGER NOT NULL DEFAULT 1,                                 -- 0: only behind the main branch, nobody's mistake
  session INTEGER NOT NULL REFERENCES session, finding TEXT NOT NULL DEFAULT '', PRIMARY KEY (work, head, name)) WITHOUT ROWID;

CREATE TABLE release (
  id INTEGER PRIMARY KEY AUTOINCREMENT, project INTEGER NOT NULL REFERENCES project, kind TEXT NOT NULL CHECK (kind IN ('new', 'back')), target TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'running' CHECK (state IN ('running', 'succeeded', 'failed')),
  started_at REAL NOT NULL, deadline REAL NOT NULL, ended_at REAL, CHECK ((state = 'running') = (ended_at IS NULL)));
CREATE UNIQUE INDEX one_release ON release (project) WHERE state = 'running';
CREATE INDEX release_last ON release (project, id);
CREATE TABLE shipped_in (work INTEGER NOT NULL REFERENCES work, release INTEGER NOT NULL REFERENCES release, PRIMARY KEY (work, release)) WITHOUT ROWID;

CREATE TABLE effect (                                                -- everything the engine wants done outside. Open until the world answers
  id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, project INTEGER REFERENCES project, work INTEGER REFERENCES work,
  kind TEXT NOT NULL CHECK (kind IN ('publish', 'update', 'again', 'merge', 'issue', 'comment', 'close', 'sync', 'clean', 'lock', 'unlock')), data TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'done', 'refused')), made_at REAL NOT NULL, ended_at REAL, CHECK ((state = 'open') = (ended_at IS NULL)));
CREATE INDEX effect_work ON effect (work, kind) WHERE work IS NOT NULL;
CREATE INDEX effect_open ON effect (kind, project) WHERE state = 'open';
CREATE UNIQUE INDEX one_publish ON effect (work) WHERE kind = 'publish' AND state = 'open';
CREATE UNIQUE INDEX one_update ON effect (project) WHERE kind = 'update' AND state = 'open';
CREATE UNIQUE INDEX one_merge ON effect (work) WHERE kind = 'merge' AND state <> 'refused';
CREATE UNIQUE INDEX merge_in_turn ON effect (project) WHERE kind = 'merge' AND state = 'open';

CREATE TABLE question (                                              -- the one list for the person
  id INTEGER PRIMARY KEY, project INTEGER REFERENCES project, kind TEXT NOT NULL, cause TEXT NOT NULL, text TEXT NOT NULL, why TEXT NOT NULL,
  options TEXT NOT NULL, advice INTEGER NOT NULL, quiet TEXT NOT NULL,      -- [{"text", "then"}]; the advised one; what happens without an answer
  default_at REAL, rings INTEGER NOT NULL DEFAULT 0, data TEXT NOT NULL DEFAULT '{}', asked_at REAL NOT NULL,
  ended_at REAL, how TEXT CHECK (how IN ('answered', 'text', 'default', 'withdrawn')), choice INTEGER,
  said TEXT, final INTEGER NOT NULL DEFAULT 0,                        -- said: the person's own words, for the manager only. final: cannot be undone
  CHECK (json_array_length(options) BETWEEN 2 AND 3 AND advice BETWEEN 0 AND json_array_length(options) - 1),
  CHECK (length(text) > 0 AND length(quiet) > 0), CHECK (rings = 0 OR kind IN ('down', 'break-in')),
  CHECK ((ended_at IS NULL) = (how IS NULL)), CHECK ((how IS NOT NULL AND how IN ('answered', 'default')) = (choice IS NOT NULL)),
  CHECK ((how IS NOT NULL AND how = 'text') = (said IS NOT NULL)), CHECK (said IS NULL OR kind = 'manager'), CHECK (final = 0 OR default_at IS NULL));
CREATE UNIQUE INDEX one_cause ON question (cause) WHERE ended_at IS NULL;
CREATE INDEX cause_ever ON question (cause);
CREATE TABLE question_work (question INTEGER NOT NULL REFERENCES question, work INTEGER NOT NULL REFERENCES work, PRIMARY KEY (question, work)) WITHOUT ROWID;
CREATE INDEX work_question ON question_work (work);

CREATE TABLE history (id INTEGER PRIMARY KEY, at REAL NOT NULL, project INTEGER, work INTEGER, did TEXT NOT NULL, code TEXT); -- code: for switches, limits, power and versions, so that nobody has to read the words
-- Why something waited, kept for good: a row for each reason, no words of an issue or a person. until: empty while it lasts. forge/engine/account.py reads it.
CREATE TABLE waited (id INTEGER PRIMARY KEY, turn TEXT NOT NULL, project INTEGER, work INTEGER, code TEXT NOT NULL, data TEXT NOT NULL DEFAULT '{}', since REAL NOT NULL, until REAL);
CREATE UNIQUE INDEX waited_open ON waited (turn) WHERE until IS NULL;
CREATE INDEX waited_work ON waited (work) WHERE work IS NOT NULL;

-- Where everything is.
CREATE VIEW stage AS SELECT w.id AS work, w.project, CASE
  WHEN w.dropped IS NOT NULL THEN 'dropped'
  WHEN w.merged IS NOT NULL AND (p.ship = 'merge' OR EXISTS (SELECT 1 FROM shipped_in x JOIN release r ON r.id = x.release WHERE x.work = w.id AND r.state = 'succeeded')) THEN 'shipped'
  WHEN w.merged IS NOT NULL THEN 'dock'
  WHEN EXISTS (SELECT 1 FROM session s WHERE s.work = w.id AND s.task = 'build' AND s.ended_at IS NULL) THEN 'workshop'
  WHEN w.head IS NULL THEN CASE WHEN EXISTS (SELECT 1 FROM session s WHERE s.work = w.id) THEN 'workshop' ELSE 'waiting' END
  WHEN EXISTS (SELECT 1 FROM verdict v WHERE v.work = w.id AND v.head = w.head AND NOT v.passed) THEN 'workshop'
  WHEN EXISTS (SELECT 1 FROM public c WHERE c.work = w.id AND c.head = w.head AND c.state = 'failed') THEN 'workshop'
  WHEN EXISTS (SELECT 1 FROM json_each(w.checks) n WHERE n.value <> 'test' AND NOT EXISTS (SELECT 1 FROM verdict v WHERE v.work = w.id AND v.head = w.head AND v.name = n.value))
    OR NOT EXISTS (SELECT 1 FROM trial t WHERE t.project = w.project AND t.head = w.head AND t.tip = p.tip AND t.result = 'passed')
    OR (w.built_on IS NOT p.tip AND EXISTS (SELECT 1 FROM json_each(w.checks) WHERE value = 'mac')) THEN 'inspection'
  ELSE 'dock' END AS stage FROM work w JOIN project p ON p.id = w.project;
CREATE VIEW place AS SELECT a.id AS agent, a.name, s.project, s.work, CASE WHEN a.role = 'manager' THEN 'office' WHEN s.id IS NULL THEN 'break room'
  WHEN s.work IS NULL THEN 'watch' ELSE g.stage END AS place FROM agent a LEFT JOIN session s ON s.agent = a.id AND s.ended_at IS NULL LEFT JOIN stage g ON g.work = s.work;
CREATE VIEW room AS SELECT m.id AS machine, m.size_mb - m.fixed_mb - (SELECT coalesce(sum(size_mb), 0) FROM machine WHERE inside = m.id) AS size_mb,
  (SELECT coalesce(sum(memory_mb), 0) FROM session WHERE machine = m.id AND released_at IS NULL) AS booked_mb FROM machine m;
CREATE VIEW held AS                                                  -- waits for the person, or for the manager to look again
  SELECT qw.work FROM question_work qw JOIN question q ON q.id = qw.question WHERE q.ended_at IS NULL
  UNION SELECT work FROM event WHERE handled_at IS NULL AND work IS NOT NULL
  UNION SELECT id FROM work WHERE strange IS NOT NULL OR stop IS NOT NULL
  UNION SELECT work FROM effect WHERE kind IN ('publish', 'update', 'again') AND state = 'open'
  UNION SELECT i.work FROM event e JOIN work_issue i ON i.project = e.project AND i.number = e.number WHERE e.handled_at IS NULL;
CREATE VIEW outcome AS                                               -- what became of each finished session, to compare models later
  SELECT s.id AS session, s.agent, s.model, s.project, s.work, s.task, s.about, s.started_at, s.ended_at, s.minutes, s.tokens_in, s.tokens_cached, s.tokens_out, s.ending,
    (SELECT json_group_array(v.name) FROM verdict v WHERE v.work = s.work AND v.head = s.made AND NOT v.passed AND v.counts) AS sent_back_by,
    EXISTS (SELECT 1 FROM work w JOIN shipped_in x ON x.work = w.id JOIN release r ON r.id = x.release WHERE w.id = s.work AND w.head = s.made AND r.state = 'failed') AS release_failed
  FROM session s WHERE s.ended_at IS NOT NULL;
CREATE VIEW inbox AS SELECT q.* FROM question q LEFT JOIN project p ON p.id = q.project WHERE q.ended_at IS NULL
  ORDER BY q.rings DESC, q.project IS NOT NULL, p.rank, q.id;

-- What may never happen, even if the code is wrong.
CREATE TRIGGER session_begins BEFORE INSERT ON session WHEN
  coalesce((SELECT value FROM setting WHERE name = 'mode'), 'stopped') <> 'running' OR (SELECT state FROM project WHERE id = NEW.project) <> 'on' OR NEW.ended_at IS NOT NULL
  OR (NEW.work IS NOT NULL AND NEW.project <> (SELECT project FROM work WHERE id = NEW.work))
  OR (SELECT role FROM agent WHERE id = NEW.agent) <> CASE NEW.task WHEN 'manage' THEN 'manager' WHEN 'scan' THEN 'watch' WHEN 'build' THEN 'builder' WHEN 'ready' THEN 'test' ELSE NEW.about END
  OR (NEW.task = 'ready' AND (NEW.work IS NOT NULL OR NEW.head IS NOT NULL OR NEW.tip IS NOT (SELECT tip FROM project WHERE id = NEW.project)))   -- packages come from the main branch alone
  OR (NEW.task = 'manage' AND NEW.project <> (SELECT manages FROM agent WHERE id = NEW.agent))
  OR (NEW.task <> 'manage' AND NOT EXISTS (SELECT 1 FROM allowed WHERE project = NEW.project AND agent = NEW.agent))
BEGIN SELECT RAISE(ABORT, 'this agent may not do this here'); END;
CREATE TRIGGER session_on_time BEFORE INSERT ON session WHEN NEW.work IS NOT NULL AND (
  (NEW.task = 'build' AND (SELECT stage FROM stage WHERE work = NEW.work) NOT IN ('waiting', 'workshop'))
  OR (NEW.task = 'check' AND ((SELECT stage FROM stage WHERE work = NEW.work) <> 'inspection' OR NEW.head IS NOT (SELECT head FROM work WHERE id = NEW.work)
    OR EXISTS (SELECT 1 FROM verdict WHERE work = NEW.work AND head = NEW.head AND name = NEW.about))))
BEGIN SELECT RAISE(ABORT, 'this work is not there yet'); END;
CREATE TRIGGER session_fits BEFORE INSERT ON session WHEN (SELECT size_mb - booked_mb FROM room WHERE machine = NEW.machine) < NEW.memory_mb
BEGIN SELECT RAISE(ABORT, 'the machine is full'); END;
CREATE TRIGGER session_offered BEFORE INSERT ON session WHEN EXISTS (SELECT 1 FROM agent a WHERE a.id = NEW.agent AND a.machine <> NEW.machine) OR EXISTS (
  SELECT 1 FROM agent a, json_each(a.needs) n LEFT JOIN (SELECT key, value FROM machine m, json_each(m.offers) WHERE m.id = NEW.machine) o ON o.key = n.value
  WHERE a.id = NEW.agent AND (o.key IS NULL OR o.value <= (SELECT count(*) FROM session s JOIN agent b ON b.id = s.agent
    WHERE s.machine = NEW.machine AND s.released_at IS NULL AND EXISTS (SELECT 1 FROM json_each(b.needs) x WHERE x.value = n.value))))
BEGIN SELECT RAISE(ABORT, 'the machine does not offer this now'); END;
CREATE TRIGGER session_over BEFORE UPDATE OF ended_at, ending ON session WHEN OLD.ended_at IS NOT NULL BEGIN SELECT RAISE(ABORT, 'a session ends once'); END;
CREATE TRIGGER verdict_current BEFORE INSERT ON verdict WHEN NEW.head IS NOT (SELECT head FROM work WHERE id = NEW.work)
  OR NOT EXISTS (SELECT 1 FROM work w, json_each(w.checks) n WHERE w.id = NEW.work AND n.value = NEW.name)
  OR NOT EXISTS (SELECT 1 FROM session s WHERE s.id = NEW.session AND s.head = NEW.head AND s.work = NEW.work AND s.about = NEW.name)
BEGIN SELECT RAISE(ABORT, 'a verdict is about the current commit'); END;
CREATE TRIGGER verdict_stays BEFORE UPDATE ON verdict BEGIN SELECT RAISE(ABORT, 'a verdict never changes'); END;
CREATE TRIGGER verdict_kept BEFORE DELETE ON verdict WHEN OLD.passed OR NOT OLD.counts OR OLD.name IN ('test', 'mac', 'security')
  OR OLD.head IS NOT (SELECT head FROM work WHERE id = OLD.work)
  OR NOT EXISTS (SELECT 1 FROM event e JOIN work w ON w.project = e.project WHERE w.id = OLD.work AND e.key = 'overruled:' || OLD.work || ':' || OLD.head || ':' || OLD.name || ':' || OLD.session)
BEGIN SELECT RAISE(ABORT, 'a verdict never goes, unless a manager overruled the finding'); END;
CREATE TRIGGER checks_complete BEFORE INSERT ON work WHEN EXISTS (SELECT 1 FROM project p, json_each(p.checks) n WHERE p.id = NEW.project AND n.value NOT IN (SELECT value FROM json_each(NEW.checks)))
BEGIN SELECT RAISE(ABORT, 'a required check cannot be left out'); END;
CREATE TRIGGER final_allowed BEFORE INSERT ON work WHEN NEW.final AND NOT EXISTS (SELECT 1 FROM question q WHERE q.id = NEW.permit AND q.project = NEW.project
  AND q.final AND q.how = 'answered' AND json_extract(q.options, '$[' || q.choice || '].allows') AND NOT EXISTS (SELECT 1 FROM work WHERE permit = q.id))
BEGIN SELECT RAISE(ABORT, 'only a picked option allows what cannot be undone'); END;
CREATE TRIGGER checks_stay BEFORE UPDATE OF checks ON work WHEN EXISTS (SELECT 1 FROM json_each(OLD.checks) o WHERE o.value NOT IN (SELECT value FROM json_each(NEW.checks)))
BEGIN SELECT RAISE(ABORT, 'a required check cannot be left out'); END;
CREATE TRIGGER work_over BEFORE UPDATE OF head, merged, dropped, checks ON work WHEN OLD.merged IS NOT NULL OR OLD.dropped IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'finished work never changes'); END;
CREATE TRIGGER no_circle BEFORE UPDATE OF after ON work WHEN NEW.after IS NOT NULL AND EXISTS (
  WITH RECURSIVE up(id) AS (SELECT NEW.after UNION SELECT w.after FROM work w JOIN up ON w.id = up.id WHERE w.after IS NOT NULL) SELECT 1 FROM up WHERE id = NEW.id)
BEGIN SELECT RAISE(ABORT, 'work cannot wait for itself'); END;
CREATE TRIGGER merge_checked BEFORE INSERT ON effect WHEN NEW.kind = 'merge' AND ((SELECT strange FROM work WHERE id = NEW.work) IS NOT NULL OR (SELECT stage FROM stage WHERE work = NEW.work) IS NOT 'dock'
  OR json_extract(NEW.data, '$.head') IS NOT (SELECT head FROM work WHERE id = NEW.work) OR json_extract(NEW.data, '$.tip') IS NOT (SELECT tip FROM project WHERE id = NEW.project))
BEGIN SELECT RAISE(ABORT, 'only work that passed every check is merged'); END;
CREATE TRIGGER merge_proven BEFORE UPDATE OF merged ON work WHEN NEW.merged IS NOT NULL AND NEW.merged_by IS NOT 'person' AND NOT EXISTS (SELECT 1 FROM effect WHERE work = NEW.id AND kind = 'merge' AND state = 'done')
BEGIN SELECT RAISE(ABORT, 'merged is what was confirmed'); END;
CREATE TRIGGER ship_merged BEFORE INSERT ON shipped_in WHEN (SELECT merged FROM work WHERE id = NEW.work) IS NULL
  OR (SELECT project FROM work WHERE id = NEW.work) <> (SELECT project FROM release WHERE id = NEW.release) BEGIN SELECT RAISE(ABORT, 'only merged work ships'); END;
CREATE TRIGGER release_over BEFORE UPDATE OF state ON release WHEN OLD.state <> 'running' BEGIN SELECT RAISE(ABORT, 'a release ends once'); END;
CREATE TRIGGER effect_over BEFORE UPDATE OF state ON effect WHEN OLD.state <> 'open' BEGIN SELECT RAISE(ABORT, 'an effect ends once'); END;
CREATE TRIGGER effect_fixed BEFORE UPDATE OF key, kind, data, work, project ON effect BEGIN SELECT RAISE(ABORT, 'an effect never changes'); END;
CREATE TRIGGER question_over BEFORE UPDATE OF how, choice, said ON question WHEN OLD.how IS NOT NULL BEGIN SELECT RAISE(ABORT, 'a question ends once'); END;
CREATE TRIGGER event_once BEFORE UPDATE OF handled_at ON event WHEN OLD.handled_at IS NOT NULL BEGIN SELECT RAISE(ABORT, 'an event is handled once'); END;
