-- The store of the Work, Run and Check core.
--
-- Never edit this file once a store was made from it: its checksum is recorded
-- in every store. Schema changes are new migrations, starting at 002.

-- A Work normally starts planned. It may also start in checking, with a pull
-- request and no issue, run or approval; without approval it can never merge.
CREATE TABLE works (
    id TEXT PRIMARY KEY NOT NULL,
    repository_id INTEGER NOT NULL REFERENCES repositories(id),
    goal TEXT NOT NULL CHECK (goal != ''),
    done_when_json TEXT NOT NULL DEFAULT '[]' CHECK (json_type(done_when_json) = 'array'),
    risk TEXT NOT NULL CHECK (risk IN ('low','normal','high')),
    needs_json TEXT NOT NULL DEFAULT '[]' CHECK (json_type(needs_json) = 'array'),
    state TEXT NOT NULL CHECK (state IN ('planned','building','checking','waiting','finished')),
    outcome TEXT CHECK (outcome IN ('merged','dropped')),
    problem TEXT,
    problem_key TEXT,
    ask_json TEXT CHECK (ask_json IS NULL OR json_type(ask_json) = 'object'),
    back_to TEXT CHECK (back_to IN ('planned','building','checking')),
    scope_hash TEXT NOT NULL CHECK (length(scope_hash) = 64),
    approval_json TEXT CHECK (approval_json IS NULL OR json_type(approval_json) = 'object'),
    parent_number INTEGER CHECK (parent_number > 0), -- Of a group, with all its issues, as a person approved it.
    members_json TEXT NOT NULL DEFAULT '[]' CHECK (json_type(members_json) = 'array'),
    ready_at REAL, -- The time of the last label that counted. One label never counts twice.
    base_branch TEXT NOT NULL,
    branch TEXT,
    pull_number INTEGER CHECK (pull_number > 0),
    head_oid TEXT,
    base_oid TEXT,
    github_tests INTEGER CHECK (github_tests IN (0, 1)), -- What github_tests said when this Work finished.
    merge_oid TEXT,
    foreign_merge_json TEXT CHECK (json_type(foreign_merge_json) = 'object'), -- A program merged without Forge.
    go_ahead TEXT, -- The last answer that was not about one run, until a run used it.
    minutes_used REAL NOT NULL DEFAULT 0 CHECK (minutes_used >= 0),
    minutes_limit INTEGER NOT NULL DEFAULT 240 CHECK (minutes_limit > 0),
    builds_used INTEGER NOT NULL DEFAULT 0,
    faults_used INTEGER NOT NULL DEFAULT 0,
    swaps_used INTEGER NOT NULL DEFAULT 0,
    mac_rounds INTEGER NOT NULL DEFAULT 0,
    position INTEGER NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    moved_at REAL NOT NULL,
    moved_why TEXT NOT NULL,
    CHECK ((state = 'waiting') = (ask_json IS NOT NULL)),
    CHECK ((state = 'waiting') = (back_to IS NOT NULL)),
    CHECK ((state = 'finished') = (outcome IS NOT NULL)),
    CHECK ((problem IS NULL) = (problem_key IS NULL)),
    CHECK ((outcome IS 'merged') = (merge_oid IS NOT NULL)),
    CHECK (merge_oid IS NULL OR pull_number IS NOT NULL)
) STRICT;
CREATE INDEX works_by_state ON works(state, moved_at);

-- latest_* is what GitHub shows now; title and body are what was approved.
CREATE TABLE work_issues (
    work_id TEXT NOT NULL REFERENCES works(id),
    repository_id INTEGER NOT NULL REFERENCES repositories(id),
    number INTEGER NOT NULL CHECK (number > 0),
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    text_hash TEXT NOT NULL,
    latest_title TEXT NOT NULL,
    latest_body TEXT NOT NULL,
    latest_hash TEXT NOT NULL,
    seen_hash TEXT,
    closed INTEGER NOT NULL DEFAULT 0 CHECK (closed IN (0,1)),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1)),
    PRIMARY KEY (work_id, number)
) STRICT;
CREATE UNIQUE INDEX one_unfinished_work_per_issue ON work_issues(repository_id, number) WHERE active = 1;

-- A planner may run before any Work; every other run belongs to one. saw_json
-- holds the [number, latest_hash] of each changed issue when the run started.
CREATE TABLE runs (
    id TEXT PRIMARY KEY NOT NULL,
    repository_id INTEGER NOT NULL REFERENCES repositories(id),
    work_id TEXT REFERENCES works(id),
    ordinal INTEGER NOT NULL CHECK (ordinal > 0),
    returns TEXT NOT NULL CHECK (returns IN ('change','verdict','security','plan')),
    template TEXT NOT NULL,
    template_hash TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT,
    input_oid TEXT NOT NULL,
    output_oid TEXT,
    base_oid TEXT NOT NULL,
    scope_hash TEXT NOT NULL,
    access_json TEXT NOT NULL CHECK (json_type(access_json) = 'array'),
    saw_json TEXT NOT NULL DEFAULT '[]' CHECK (json_type(saw_json) = 'array'),
    fence TEXT NOT NULL UNIQUE,
    stopping INTEGER NOT NULL DEFAULT 0 CHECK (stopping IN (0,1)), -- An issue changed: new fence, and it can only end as stopped.
    minutes_reserved INTEGER NOT NULL CHECK (minutes_reserved > 0),
    log_ref TEXT,
    state TEXT NOT NULL CHECK (state IN ('starting','running','ended')),
    ending TEXT CHECK (ending IN ('done','blocked','failed','stopped')),
    result_json TEXT CHECK (result_json IS NULL OR json_type(result_json) = 'object'),
    fault TEXT CHECK (fault IN ('forge','provider')),
    minutes REAL NOT NULL DEFAULT 0 CHECK (minutes >= 0),
    tokens_json TEXT CHECK (tokens_json IS NULL OR json_valid(tokens_json)),
    started_at REAL NOT NULL,
    ended_at REAL,
    UNIQUE (work_id, ordinal),
    CHECK ((state = 'ended') = (ending IS NOT NULL)),
    CHECK ((state = 'ended') = (ended_at IS NOT NULL)),
    CHECK (fault IS NULL OR ending = 'failed'),
    CHECK (work_id IS NOT NULL OR returns = 'plan')
) STRICT;
CREATE UNIQUE INDEX one_live_run_per_work ON runs(work_id) WHERE state != 'ended';
CREATE UNIQUE INDEX one_live_planner_per_repository ON runs(repository_id) WHERE work_id IS NULL AND state != 'ended';

CREATE TABLE checks (
    work_id TEXT NOT NULL REFERENCES works(id),
    name TEXT NOT NULL CHECK (name IN ('tests','review','security','mac')),
    commit_oid TEXT NOT NULL,
    base_oid TEXT NOT NULL,
    scope_hash TEXT NOT NULL,
    verdict TEXT NOT NULL CHECK (verdict IN ('pending','pass','changes','ask')),
    findings_json TEXT NOT NULL DEFAULT '[]' CHECK (json_type(findings_json) = 'array'),
    run_id TEXT REFERENCES runs(id),
    url TEXT,
    source_json TEXT NOT NULL CHECK (json_type(source_json) = 'array'),
    at REAL NOT NULL,
    PRIMARY KEY (work_id, name, commit_oid, base_oid, scope_hash),
    CHECK (verdict != 'ask' OR name = 'security')
) STRICT;

CREATE TABLE moves (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    work_id TEXT NOT NULL REFERENCES works(id),
    from_state TEXT,
    to_state TEXT NOT NULL,
    why TEXT NOT NULL CHECK (why != ''),
    at REAL NOT NULL
) STRICT;

-- What people answered, once per question.
CREATE TABLE decisions (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    question_id TEXT NOT NULL UNIQUE,
    work_id TEXT NOT NULL REFERENCES works(id),
    subject TEXT NOT NULL CHECK (subject != ''),
    kind TEXT NOT NULL,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    action TEXT NOT NULL,
    actor TEXT NOT NULL,
    at REAL NOT NULL
) STRICT;
CREATE INDEX decisions_by_work ON decisions(work_id, sequence);

CREATE TABLE effects (
    id TEXT PRIMARY KEY NOT NULL,
    work_id TEXT REFERENCES works(id),
    key TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK (kind IN ('commit','push','pull','comment','check','merge','issue','label')),
    payload_json TEXT NOT NULL CHECK (json_type(payload_json) = 'object'),
    status TEXT NOT NULL DEFAULT 'intended' CHECK (status IN ('intended','sent','uncertain','confirmed','refused')),
    remote_id TEXT,
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    uncertain_at REAL, -- It may once have happened: a commit or merge is never sent again.
    proof_json TEXT CHECK (json_type(proof_json) = 'object') -- The pull request, read when this merge could no longer happen.
) STRICT;
CREATE UNIQUE INDEX one_merge_per_work ON effects(work_id) WHERE kind = 'merge' AND status != 'refused';
CREATE INDEX open_effects ON effects(status, created_at) WHERE status IN ('intended','sent','uncertain');

-- The status comment of a work: the text it should show. Each revision is
-- delivered by its own effect; `shown` is the newest one GitHub has.
-- There is one comment: its id never changes once it is known.
CREATE TABLE comments (
    work_id TEXT PRIMARY KEY NOT NULL REFERENCES works(id),
    body TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision > 0),
    shown INTEGER NOT NULL DEFAULT 0 CHECK (shown BETWEEN 0 AND revision),
    remote_id TEXT
) STRICT;

-- A container belongs to one run until it is proven gone.
CREATE TABLE leases (
    run_id TEXT PRIMARY KEY NOT NULL REFERENCES runs(id),
    container TEXT NOT NULL UNIQUE,
    container_id TEXT,
    slot TEXT NOT NULL,
    acquired_at REAL NOT NULL,
    released_at REAL
) STRICT;
CREATE UNIQUE INDEX one_container_per_slot ON leases(slot) WHERE released_at IS NULL;

CREATE TRIGGER work_starts BEFORE INSERT ON works WHEN NEW.state NOT IN ('planned','checking')
BEGIN SELECT RAISE(ABORT,'a work starts planned or in checking'); END;
CREATE TRIGGER work_started AFTER INSERT ON works
BEGIN INSERT INTO moves(work_id,from_state,to_state,why,at) VALUES(NEW.id,NULL,NEW.state,NEW.moved_why,NEW.moved_at); END;
CREATE TRIGGER work_moves_legally BEFORE UPDATE OF state ON works WHEN NEW.state IS NOT OLD.state AND NOT (
    OLD.state = 'planned' AND NEW.state = 'building'
    OR OLD.state = 'building' AND NEW.state = 'checking'
    OR OLD.state = 'checking' AND NEW.state = 'building'
    OR OLD.state != 'finished' AND NEW.state = 'finished'
    OR OLD.state IN ('planned','building','checking') AND NEW.state = 'waiting' AND NEW.back_to = OLD.state
    OR OLD.state = 'waiting' AND NEW.state = OLD.back_to
    OR OLD.state = 'waiting' AND OLD.back_to = 'checking' AND NEW.state = 'building'
    OR OLD.state != 'finished' AND NEW.state = 'planned' AND NEW.approval_json IS NULL AND NEW.parent_number IS NOT NULL)
BEGIN SELECT RAISE(ABORT,'illegal move'); END;
CREATE TRIGGER work_builds_only_approved BEFORE UPDATE OF state ON works
WHEN NEW.state = 'building' AND json_extract(NEW.approval_json,'$.scope_hash') IS NOT NEW.scope_hash
BEGIN SELECT RAISE(ABORT,'building needs an approval of this scope'); END;
CREATE TRIGGER work_moved AFTER UPDATE OF state ON works WHEN NEW.state IS NOT OLD.state
BEGIN
    INSERT INTO moves(work_id,from_state,to_state,why,at) VALUES(NEW.id,OLD.state,NEW.state,NEW.moved_why,NEW.moved_at);
    UPDATE work_issues SET active = 0 WHERE NEW.state = 'finished' AND work_id = NEW.id;
END;
CREATE TRIGGER work_issue_joins BEFORE INSERT ON work_issues WHEN NEW.active != 1 OR NOT EXISTS (
    SELECT 1 FROM works WHERE id = NEW.work_id AND repository_id = NEW.repository_id AND state != 'finished')
BEGIN SELECT RAISE(ABORT,'an issue joins an unfinished work of its repository'); END;
CREATE TRIGGER work_issue_follows BEFORE UPDATE OF work_id, repository_id, number, active ON work_issues
WHEN NEW.work_id != OLD.work_id OR NEW.repository_id != OLD.repository_id OR NEW.number != OLD.number
    OR NEW.active != (SELECT state != 'finished' FROM works WHERE id = OLD.work_id)
BEGIN SELECT RAISE(ABORT,'an issue is active as long as its work'); END;
CREATE TRIGGER work_finished_stays BEFORE UPDATE ON works WHEN OLD.state = 'finished'
BEGIN SELECT RAISE(ABORT,'a finished work never changes'); END;
CREATE TRIGGER work_repository_stays BEFORE UPDATE OF id, repository_id ON works
BEGIN SELECT RAISE(ABORT,'a work stays in its repository'); END;
CREATE TRIGGER work_minutes_only_grow BEFORE UPDATE OF minutes_used, minutes_limit ON works
WHEN NEW.minutes_used < OLD.minutes_used OR NEW.minutes_limit < OLD.minutes_limit
BEGIN SELECT RAISE(ABORT,'minutes never go back'); END;
CREATE TRIGGER work_no_delete BEFORE DELETE ON works BEGIN SELECT RAISE(ABORT,'works are kept'); END;
CREATE TRIGGER moves_no_update BEFORE UPDATE ON moves BEGIN SELECT RAISE(ABORT,'moves are append-only'); END;
CREATE TRIGGER moves_no_delete BEFORE DELETE ON moves BEGIN SELECT RAISE(ABORT,'moves are append-only'); END;
CREATE TRIGGER decisions_no_update BEFORE UPDATE ON decisions BEGIN SELECT RAISE(ABORT,'decisions are append-only'); END;
CREATE TRIGGER decisions_no_delete BEFORE DELETE ON decisions BEGIN SELECT RAISE(ABORT,'decisions are append-only'); END;
CREATE TRIGGER run_ended_stays BEFORE UPDATE ON runs WHEN OLD.state = 'ended'
BEGIN SELECT RAISE(ABORT,'an ended run never changes'); END;
CREATE TRIGGER run_inputs_stay BEFORE UPDATE OF id, repository_id, work_id, ordinal, returns, template, template_hash, provider, model,
    input_oid, base_oid, scope_hash, access_json, saw_json, minutes_reserved, started_at ON runs
BEGIN SELECT RAISE(ABORT,'the inputs of a run never change'); END;
CREATE TRIGGER run_fenced_once BEFORE UPDATE OF fence, stopping ON runs
WHEN OLD.stopping OR NOT NEW.stopping OR NEW.fence = OLD.fence
BEGIN SELECT RAISE(ABORT,'a run gets a new fence once, when it must stop'); END;
CREATE TRIGGER run_no_delete BEFORE DELETE ON runs BEGIN SELECT RAISE(ABORT,'runs are kept'); END;
CREATE TRIGGER effect_stays BEFORE UPDATE OF id, work_id, key, kind, payload_json, created_at ON effects
BEGIN SELECT RAISE(ABORT,'an intended effect never changes'); END;
CREATE TRIGGER effect_starts_intended BEFORE INSERT ON effects WHEN NEW.status != 'intended' OR NEW.uncertain_at IS NOT NULL
BEGIN SELECT RAISE(ABORT,'an effect starts as an intent'); END;
CREATE TRIGGER effect_status_legal BEFORE UPDATE OF status, attempts ON effects WHEN NOT (
    NEW.status = OLD.status AND (NEW.attempts = OLD.attempts OR OLD.kind NOT IN ('commit','merge'))
    OR OLD.status = 'intended' AND NEW.status IN ('sent','refused')
    OR OLD.status = 'sent' AND NEW.status IN ('uncertain','confirmed','refused')
    OR OLD.status = 'uncertain' AND NEW.status = 'confirmed'
    OR OLD.status = 'uncertain' AND NEW.status = 'refused' AND (OLD.kind NOT IN ('commit','merge') OR OLD.kind = 'merge'
        AND NEW.proof_json ->> '$.pull_number' IS OLD.payload_json ->> '$.pull_number'
        AND typeof(NEW.proof_json ->> '$.head_oid') = 'text'
        AND (NEW.proof_json ->> '$.head_oid' IS NOT OLD.payload_json ->> '$.head_oid'
            OR NEW.proof_json ->> '$.state' IS 'closed' AND NEW.proof_json ->> '$.merged' IS 0
            OR NEW.proof_json ->> '$.state' IS 'open' AND NEW.proof_json ->> '$.merged' IS 0 -- No request lives for ten minutes.
                AND NEW.proof_json ->> '$.sent_at' IS OLD.updated_at AND NEW.proof_json ->> '$.read_at' >= OLD.updated_at + 600))
    OR OLD.status IN ('uncertain','refused') AND NEW.status = 'sent'
        AND (OLD.kind NOT IN ('commit','merge') OR OLD.uncertain_at IS NULL AND OLD.proof_json IS NULL))
BEGIN SELECT RAISE(ABORT,'this effect cannot take this status'); END;
CREATE TRIGGER effect_was_uncertain AFTER UPDATE OF status ON effects WHEN NEW.status = 'uncertain' AND OLD.uncertain_at IS NULL
BEGIN UPDATE effects SET uncertain_at = NEW.updated_at WHERE id = NEW.id; END;
CREATE TRIGGER effect_uncertain_stays BEFORE UPDATE OF uncertain_at ON effects WHEN OLD.uncertain_at IS NOT NULL
BEGIN SELECT RAISE(ABORT,'an uncertain effect stays known as one'); END;
CREATE TRIGGER effect_proof_stays BEFORE UPDATE OF proof_json ON effects WHEN OLD.proof_json IS NOT NULL
BEGIN SELECT RAISE(ABORT,'the proof is kept'); END;
CREATE TRIGGER comment_stays BEFORE UPDATE OF work_id, remote_id ON comments
WHEN NEW.work_id != OLD.work_id OR OLD.remote_id IS NOT NULL AND NEW.remote_id IS NOT OLD.remote_id
BEGIN SELECT RAISE(ABORT,'a work has one status comment'); END;
CREATE TRIGGER effect_no_delete BEFORE DELETE ON effects BEGIN SELECT RAISE(ABORT,'effects are kept'); END;
CREATE TRIGGER lease_only_releases BEFORE UPDATE ON leases WHEN OLD.released_at IS NOT NULL
    OR NEW.run_id IS NOT OLD.run_id OR NEW.container IS NOT OLD.container OR NEW.slot IS NOT OLD.slot
    OR NEW.released_at IS NOT NULL AND (SELECT state FROM runs WHERE id = OLD.run_id) != 'ended'
BEGIN SELECT RAISE(ABORT,'a lease is released once, after its run ended'); END;
CREATE TRIGGER lease_no_delete BEFORE DELETE ON leases BEGIN SELECT RAISE(ABORT,'leases are kept'); END;
CREATE TRIGGER lease_slot_free BEFORE INSERT ON leases
WHEN EXISTS (SELECT 1 FROM auxiliary_leases WHERE slot = NEW.slot)
BEGIN SELECT RAISE(ABORT,'capacity is already leased'); END;

-- Kept from the earlier store: settings, installation, accounts, sign-in,
-- publishing and the mirror. In these tables a job is a Run and a unit a Work.
CREATE TABLE schema_migrations (
    version INTEGER PRIMARY KEY CHECK (version > 0),
    checksum TEXT NOT NULL,
    applied_at REAL NOT NULL
) STRICT;
CREATE TABLE store_metadata (
    key TEXT PRIMARY KEY NOT NULL,
    value TEXT NOT NULL CHECK (length(CAST(value AS BLOB)) <= 65536)
) STRICT;
CREATE TABLE repositories (
    id INTEGER PRIMARY KEY CHECK (id > 0),
    full_name TEXT NOT NULL UNIQUE,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1))
) STRICT;
-- A repository that was switched off: only a `ready` label set after this time
-- counts. Switching it on again moves the time forward.
CREATE TABLE ready_after (
    repository_id INTEGER PRIMARY KEY REFERENCES repositories(id),
    at REAL NOT NULL
) STRICT;
CREATE TRIGGER repository_switched AFTER UPDATE OF enabled ON repositories
WHEN NEW.enabled != OLD.enabled AND (NOT NEW.enabled OR EXISTS (SELECT 1 FROM ready_after WHERE repository_id = NEW.id))
BEGIN INSERT INTO ready_after VALUES(NEW.id, unixepoch('subsec')) ON CONFLICT(repository_id) DO UPDATE SET at = excluded.at; END;
-- Whether GitHub runs tests for a project: whether `commit_oid` had a .github/workflows
-- folder. No row: not known, so tests are required. It only gets stricter by itself.
-- A person clears it by switching the repository off and on.
CREATE TABLE github_tests (
    repository_id INTEGER PRIMARY KEY REFERENCES repositories(id),
    present INTEGER NOT NULL CHECK (present IN (0, 1)),
    commit_oid TEXT NOT NULL
) STRICT;
CREATE TRIGGER github_tests_only_stricter BEFORE UPDATE ON github_tests
WHEN NEW.repository_id != OLD.repository_id OR NEW.present < OLD.present
BEGIN SELECT RAISE(ABORT,'only a person can say that a project has no tests any more'); END;
CREATE TRIGGER github_tests_cleared AFTER UPDATE OF enabled ON repositories WHEN NEW.enabled != OLD.enabled
BEGIN DELETE FROM github_tests WHERE repository_id = NEW.id; END;
CREATE TABLE configuration (
    domain TEXT NOT NULL,
    subject TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision > 0),
    active INTEGER NOT NULL CHECK (active IN (0, 1)),
    settings_json TEXT NOT NULL CHECK (json_valid(settings_json) AND length(CAST(settings_json AS BLOB)) <= 65536),
    credential_ref TEXT,
    created_at REAL NOT NULL,
    PRIMARY KEY (domain, subject, revision)
) STRICT;
CREATE TABLE runtime_controls (
    name TEXT PRIMARY KEY NOT NULL,
    generation INTEGER NOT NULL DEFAULT 1 CHECK (generation > 0),
    enabled INTEGER CHECK (enabled IN (0, 1)),
    cursor TEXT,
    heartbeat_at REAL,
    updated_at REAL NOT NULL
, source_generation TEXT, details_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(details_json) AND length(CAST(details_json AS BLOB)) <= 65536)) STRICT;
CREATE TABLE setup_instances (
    scope TEXT PRIMARY KEY NOT NULL CHECK (scope IN ('live','setup')),
    generation TEXT NOT NULL,
    phase TEXT NOT NULL,
    owner TEXT NOT NULL,
    account_type TEXT NOT NULL,
    settings_json TEXT NOT NULL CHECK (json_valid(settings_json) AND length(CAST(settings_json AS BLOB)) <= 65536)
, revision INTEGER NOT NULL DEFAULT 1 CHECK (revision > 0)) STRICT;
CREATE TABLE access_role_observations (
    scope TEXT NOT NULL CHECK (scope IN ('live','setup')),
    role TEXT NOT NULL CHECK (role IN ('build','review','audit','controller')),
    status TEXT NOT NULL,
    observed_at REAL NOT NULL,
    details_json TEXT NOT NULL CHECK (json_valid(details_json) AND length(CAST(details_json AS BLOB)) <= 65536),
    PRIMARY KEY (scope,role)
) STRICT;
CREATE TABLE access_repository_observations (
    scope TEXT NOT NULL,
    role TEXT NOT NULL,
    repository_id INTEGER NOT NULL CHECK (repository_id > 0),
    full_name TEXT NOT NULL,
    archived INTEGER NOT NULL CHECK (archived IN (0,1)),
    disabled INTEGER NOT NULL CHECK (disabled IN (0,1)),
    position INTEGER NOT NULL CHECK (position >= 0),
    PRIMARY KEY (scope,role,repository_id),
    FOREIGN KEY (scope,role) REFERENCES access_role_observations(scope,role)
) STRICT;
CREATE TABLE repository_setup_observations (
    repository_id INTEGER PRIMARY KEY REFERENCES repositories(id),
    status TEXT NOT NULL,
    source_revision TEXT NOT NULL,
    started_at REAL NOT NULL,
    previous_status TEXT,
    report_json TEXT CHECK (report_json IS NULL OR (json_valid(report_json) AND length(CAST(report_json AS BLOB)) <= 65536)),
    last_known_json TEXT CHECK (last_known_json IS NULL OR (json_valid(last_known_json) AND length(CAST(last_known_json AS BLOB)) <= 65536)),
    source_fields_json TEXT NOT NULL CHECK (json_valid(source_fields_json))
) STRICT;
CREATE TABLE provider_cooldowns (
    account_ref TEXT PRIMARY KEY NOT NULL,
    provider TEXT NOT NULL,
    reason_code TEXT NOT NULL,
    retry_at REAL NOT NULL,
    observed_at REAL NOT NULL
, source_job_id TEXT REFERENCES runs(id)) STRICT;
CREATE TABLE provider_observations (
    id TEXT PRIMARY KEY NOT NULL,
    provider TEXT NOT NULL,
    account_ref TEXT NOT NULL,
    readiness TEXT NOT NULL CHECK (readiness IN ('ready', 'unavailable', 'unknown')),
    reason_code TEXT,
    observed_at REAL NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(details_json) AND length(CAST(details_json AS BLOB)) <= 65536)
) STRICT;
CREATE TABLE auxiliary_executions (
 id TEXT PRIMARY KEY NOT NULL,
 domain TEXT NOT NULL CHECK(domain IN('setup','qualification')),
 owner_id TEXT NOT NULL,
 position INTEGER NOT NULL CHECK(position>=0),
 phase TEXT NOT NULL CHECK(phase IN('reserved','running','collecting','cleaned')),
 fenced INTEGER NOT NULL CHECK(fenced IN(0,1)),
 cleanup INTEGER NOT NULL CHECK(cleanup IN(0,1)),
 created_at REAL,
 CHECK(cleanup=0 OR (fenced=1 AND phase='cleaned')),
 UNIQUE(domain,owner_id,position)
) STRICT;
CREATE TABLE auxiliary_runtime (
    execution_id TEXT PRIMARY KEY NOT NULL REFERENCES auxiliary_executions(id),
    manifest_json TEXT NOT NULL CHECK (json_valid(manifest_json) AND length(CAST(manifest_json AS BLOB)) <= 65536),
    deadline REAL NOT NULL,
    container_id TEXT,
    capacity_wait_since REAL,
    capture_digest TEXT
) STRICT;
CREATE TABLE auxiliary_artifacts (
    execution_id TEXT NOT NULL REFERENCES auxiliary_executions(id),
    kind TEXT NOT NULL,
    sequence INTEGER NOT NULL CHECK (sequence >= 0),
    digest TEXT NOT NULL,
    content BLOB NOT NULL CHECK (length(content) <= 1048576),
    PRIMARY KEY (execution_id,kind,sequence)
) STRICT;
CREATE TABLE auxiliary_leases (
    slot TEXT PRIMARY KEY NOT NULL,
    execution_id TEXT NOT NULL UNIQUE REFERENCES auxiliary_executions(id),
    execution_fence TEXT NOT NULL UNIQUE,
    acquired_at REAL NOT NULL
) STRICT;
CREATE TABLE operator_identities (
    id TEXT PRIMARY KEY NOT NULL,
    github_id INTEGER NOT NULL UNIQUE CHECK (github_id > 0),
    login TEXT NOT NULL,
    authorization_epoch INTEGER NOT NULL DEFAULT 1 CHECK (authorization_epoch > 0),
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1))
) STRICT;
CREATE TABLE operator_sessions (
    id TEXT PRIMARY KEY NOT NULL,
    operator_id TEXT NOT NULL REFERENCES operator_identities(id),
    token_hash TEXT NOT NULL UNIQUE,
    authorization_epoch INTEGER NOT NULL CHECK (authorization_epoch > 0),
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    revoked_at REAL, csrf TEXT, operator_login TEXT,
    CHECK (expires_at > created_at)
) STRICT;
CREATE TABLE operator_flows (
    id TEXT PRIMARY KEY NOT NULL,
    state_hash TEXT NOT NULL UNIQUE,
    nonce_hash TEXT NOT NULL,
    return_path TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    consumed_at REAL, verifier TEXT, source_epoch TEXT,
    CHECK (expires_at > created_at)
) STRICT;
CREATE TABLE operator_auth_configuration (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    origin TEXT NOT NULL,
    client_id TEXT NOT NULL,
    credential_ref TEXT NOT NULL,
    credential_digest TEXT NOT NULL,
    instance_id TEXT NOT NULL,
    source_epoch TEXT NOT NULL,
    authorization_epoch INTEGER NOT NULL CHECK (authorization_epoch > 0)
) STRICT;
CREATE TABLE auth_rate_limits (
    kind TEXT NOT NULL CHECK (kind IN ('device','lookup')),
    subject TEXT NOT NULL,
    window_start REAL NOT NULL,
    request_count INTEGER NOT NULL CHECK (request_count >= 0),
    PRIMARY KEY (kind,subject)
) STRICT;
CREATE TABLE client_connections (
    id TEXT PRIMARY KEY NOT NULL,
    operator_id TEXT NOT NULL REFERENCES operator_identities(id),
    token_hash TEXT NOT NULL UNIQUE,
    client_name TEXT NOT NULL,
    authorization_epoch INTEGER NOT NULL CHECK (authorization_epoch > 0),
    scopes_json TEXT NOT NULL CHECK (json_valid(scopes_json) AND json_type(scopes_json) = 'array' AND length(CAST(scopes_json AS BLOB)) <= 65536),
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    revoked_at REAL, source_epoch TEXT, instance_id TEXT, setup_generation TEXT, origin TEXT, scope_json TEXT CHECK (scope_json IS NULL OR (json_valid(scope_json) AND length(CAST(scope_json AS BLOB)) <= 65536)), access_hash TEXT, access_expires REAL, refresh_hash TEXT, idle_expires REAL, last_used_at REAL, revocation_reason TEXT, next_refresh_at REAL, operator_login TEXT,
    CHECK (expires_at > created_at)
) STRICT;
CREATE TABLE client_operations (
    id TEXT PRIMARY KEY NOT NULL,
    request_id TEXT NOT NULL UNIQUE,
    connection_id TEXT NOT NULL REFERENCES client_connections(id),
    repository_id INTEGER REFERENCES repositories(id),
    kind TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'running', 'completed', 'rejected', 'failed')),
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json) AND length(CAST(payload_json AS BLOB)) <= 65536),
    result_json TEXT CHECK (result_json IS NULL OR (json_valid(result_json) AND length(CAST(result_json AS BLOB)) <= 65536)),
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
, finished_at REAL, error_code TEXT, expected_revision TEXT) STRICT;
CREATE TABLE client_pairings (
    device_hash TEXT PRIMARY KEY NOT NULL,
    user_code TEXT NOT NULL UNIQUE,
    instance_id TEXT NOT NULL,
    setup_generation TEXT NOT NULL,
    source_epoch TEXT NOT NULL,
    origin TEXT NOT NULL,
    client_name TEXT NOT NULL,
    capabilities_json TEXT NOT NULL CHECK (json_valid(capabilities_json) AND length(CAST(capabilities_json AS BLOB)) <= 65536),
    scope_json TEXT NOT NULL CHECK (json_valid(scope_json) AND length(CAST(scope_json AS BLOB)) <= 65536),
    expires_at REAL NOT NULL,
    poll_interval REAL NOT NULL CHECK (poll_interval > 0),
    next_poll_at REAL NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending','approved','denied','consumed')),
    connection_id TEXT REFERENCES client_connections(id)
) STRICT;
CREATE TABLE consumed_refresh_tokens (
    token_hash TEXT PRIMARY KEY NOT NULL,
    connection_id TEXT NOT NULL REFERENCES client_connections(id),
    sequence INTEGER NOT NULL CHECK (sequence >= 0),
    UNIQUE (connection_id, sequence)
) STRICT;
CREATE TABLE operator_audit (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    operator_id TEXT REFERENCES operator_identities(id),
    session_id TEXT REFERENCES operator_sessions(id),
    connection_id TEXT REFERENCES client_connections(id),
    request_id TEXT,
    action TEXT NOT NULL,
    outcome TEXT NOT NULL,
    at REAL NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(details_json) AND length(CAST(details_json AS BLOB)) <= 65536)
) STRICT;
CREATE TABLE publication_intents (
 id TEXT PRIMARY KEY NOT NULL,
 job_id TEXT NOT NULL UNIQUE REFERENCES runs(id),
 unit_id TEXT NOT NULL REFERENCES works(id),
 execution_fence TEXT NOT NULL,
 input_manifest_json TEXT NOT NULL CHECK(json_valid(input_manifest_json)),
 output_digest TEXT NOT NULL CHECK(length(output_digest)=64),
 output_json TEXT NOT NULL CHECK(json_valid(output_json) AND length(CAST(output_json AS BLOB))<=2097152),
 target_json TEXT NOT NULL CHECK(json_valid(target_json)),
 report_json TEXT NOT NULL CHECK(json_valid(report_json) AND length(CAST(report_json AS BLOB))<=65536),
 status TEXT NOT NULL CHECK(status IN('pending','working','uncertain','blocked','confirmed','superseded')),
 claim_json TEXT CHECK(claim_json IS NULL OR json_valid(claim_json)),
 version INTEGER NOT NULL DEFAULT 1,
 created_at REAL NOT NULL,
 updated_at REAL NOT NULL
) STRICT;
CREATE TABLE publication_steps (
 intent_id TEXT NOT NULL REFERENCES publication_intents(id),
 key TEXT NOT NULL,
 request_digest TEXT NOT NULL CHECK(length(request_digest)=64),
 status TEXT NOT NULL CHECK(status IN('prepared','sending','confirmed','refused')),
 attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts>=0),
 retry_at REAL,
 uncertain_since REAL,
 escalation_at REAL,
 receipt_json TEXT CHECK(receipt_json IS NULL OR json_valid(receipt_json)),
 created_at REAL NOT NULL,
 updated_at REAL NOT NULL,
 PRIMARY KEY(intent_id,key)
) STRICT;
CREATE TABLE publication_receipts (
 intent_id TEXT PRIMARY KEY NOT NULL REFERENCES publication_intents(id),
 receipt_json TEXT NOT NULL CHECK(json_valid(receipt_json) AND length(CAST(receipt_json AS BLOB))<=65536),
 observed_at REAL NOT NULL
) STRICT;
CREATE TABLE mirror_policies (
 digest TEXT PRIMARY KEY CHECK(length(digest)=64),
 policy_json TEXT NOT NULL CHECK(json_valid(policy_json)),
 created_at REAL NOT NULL
) STRICT;
CREATE TABLE mirror_sources (
 digest TEXT PRIMARY KEY CHECK(length(digest)=64),
 policy_digest TEXT NOT NULL REFERENCES mirror_policies(digest),
 source_json TEXT NOT NULL CHECK(json_valid(source_json)),
 created_at REAL NOT NULL,
 UNIQUE(digest,policy_digest)
) STRICT;
CREATE TABLE mirror_sessions (
 id TEXT PRIMARY KEY,
 job_id TEXT NOT NULL,
 execution_fence TEXT NOT NULL,
 network_generation TEXT NOT NULL,
 source_digest TEXT NOT NULL CHECK(length(source_digest)=64),
 policy_digest TEXT NOT NULL REFERENCES mirror_policies(digest),
 deadline REAL NOT NULL,
 created_at REAL NOT NULL,
 revoked_at REAL,
 FOREIGN KEY(source_digest,policy_digest) REFERENCES mirror_sources(digest,policy_digest),
 UNIQUE(id,job_id,execution_fence,source_digest,policy_digest),
 UNIQUE(job_id,execution_fence,network_generation)
) STRICT;
CREATE TABLE mirror_receipts (
 id TEXT PRIMARY KEY,
 session_id TEXT REFERENCES mirror_sessions(id),
 request_id TEXT REFERENCES mirror_receipts(id),
 job_id TEXT NOT NULL,
 details_json TEXT NOT NULL CHECK(json_valid(details_json) AND length(details_json)<=65536),
 created_at REAL NOT NULL
) STRICT;
CREATE TABLE mirror_claims (
 receipt_id TEXT PRIMARY KEY REFERENCES mirror_receipts(id),
 job_id TEXT NOT NULL,
 reason TEXT NOT NULL,
 details_json TEXT NOT NULL CHECK(json_valid(details_json) AND length(details_json)<=65536),
 created_at REAL NOT NULL
) STRICT;
CREATE TABLE mirror_job_inputs (
 job_id TEXT PRIMARY KEY,
 execution_fence TEXT NOT NULL,
 source_digest TEXT NOT NULL CHECK(length(source_digest)=64),
 policy_digest TEXT NOT NULL REFERENCES mirror_policies(digest),
 session_id TEXT NOT NULL UNIQUE,
 notes_json TEXT NOT NULL CHECK(json_valid(notes_json) AND length(notes_json)<=1048576),
 publication_authorization_json TEXT NOT NULL CHECK(json_valid(publication_authorization_json) AND length(publication_authorization_json)<=65536),
 created_at REAL NOT NULL,
 FOREIGN KEY(source_digest,policy_digest) REFERENCES mirror_sources(digest,policy_digest),
 FOREIGN KEY(session_id,job_id,execution_fence,source_digest,policy_digest) REFERENCES mirror_sessions(id,job_id,execution_fence,source_digest,policy_digest)
) STRICT;
CREATE INDEX provider_readiness ON provider_observations(account_ref, observed_at DESC);
CREATE UNIQUE INDEX one_active_configuration ON configuration(domain, subject) WHERE active = 1;
CREATE INDEX active_operator_sessions ON operator_sessions(operator_id, revoked_at, expires_at);
CREATE INDEX operator_connections ON client_connections(operator_id, revoked_at, expires_at);
CREATE UNIQUE INDEX client_access_hash ON client_connections(access_hash) WHERE access_hash IS NOT NULL AND access_hash != '';
CREATE UNIQUE INDEX client_refresh_hash ON client_connections(refresh_hash) WHERE refresh_hash IS NOT NULL AND refresh_hash != '';
CREATE INDEX live_operator_flows ON operator_flows(expires_at) WHERE consumed_at IS NULL;
CREATE INDEX live_operator_sessions ON operator_sessions(expires_at) WHERE revoked_at IS NULL;
CREATE INDEX live_client_pairings ON client_pairings(expires_at);
CREATE INDEX live_client_connections ON client_connections(expires_at);
CREATE INDEX client_operation_history ON client_operations(connection_id,created_at DESC,id);
CREATE INDEX operator_audit_request_kind
ON operator_audit(request_id, json_extract(details_json,'$.kind'), sequence DESC);
CREATE INDEX publication_pending ON publication_intents(status,updated_at,id);
CREATE UNIQUE INDEX mirror_request_terminal ON mirror_receipts(request_id) WHERE request_id IS NOT NULL;
CREATE INDEX mirror_job_receipts ON mirror_receipts(job_id,created_at);
CREATE INDEX mirror_session_receipts ON mirror_receipts(session_id,created_at);
CREATE TRIGGER operator_audit_no_update BEFORE UPDATE ON operator_audit
BEGIN SELECT RAISE(ABORT, 'operator audit is append-only'); END;
CREATE TRIGGER operator_audit_no_delete BEFORE DELETE ON operator_audit
BEGIN SELECT RAISE(ABORT, 'operator audit is append-only'); END;
CREATE TRIGGER auxiliary_capacity BEFORE INSERT ON auxiliary_leases
WHEN EXISTS (SELECT 1 FROM leases WHERE slot=NEW.slot AND released_at IS NULL)
BEGIN SELECT RAISE(ABORT,'capacity is already leased'); END;
CREATE TRIGGER auxiliary_lease_no_reassign BEFORE UPDATE ON auxiliary_leases
BEGIN SELECT RAISE(ABORT,'leases cannot be reassigned'); END;
CREATE TRIGGER auxiliary_artifacts_no_update BEFORE UPDATE ON auxiliary_artifacts
BEGIN SELECT RAISE(ABORT,'execution artifacts are immutable'); END;
CREATE TRIGGER auxiliary_artifacts_no_delete BEFORE DELETE ON auxiliary_artifacts
BEGIN SELECT RAISE(ABORT,'execution artifact retention requires explicit policy'); END;
CREATE TRIGGER client_operation_request_fixed BEFORE UPDATE ON client_operations
WHEN NEW.id IS NOT OLD.id OR NEW.request_id IS NOT OLD.request_id
 OR NEW.connection_id IS NOT OLD.connection_id OR NEW.kind IS NOT OLD.kind
 OR NEW.payload_json IS NOT OLD.payload_json OR NEW.created_at IS NOT OLD.created_at
BEGIN SELECT RAISE(ABORT,'admitted client operation identity is immutable'); END;
CREATE TRIGGER client_grant_scope_fixed BEFORE UPDATE ON client_connections
WHEN NEW.id IS NOT OLD.id OR NEW.operator_id IS NOT OLD.operator_id
 OR NEW.authorization_epoch IS NOT OLD.authorization_epoch OR NEW.source_epoch IS NOT OLD.source_epoch
 OR NEW.instance_id IS NOT OLD.instance_id OR NEW.setup_generation IS NOT OLD.setup_generation
 OR NEW.scopes_json IS NOT OLD.scopes_json OR NEW.scope_json IS NOT OLD.scope_json
 OR NEW.created_at IS NOT OLD.created_at OR NEW.expires_at IS NOT OLD.expires_at
BEGIN SELECT RAISE(ABORT,'approved client grant authority is immutable'); END;
CREATE TRIGGER auxiliary_manifest_immutable BEFORE UPDATE ON auxiliary_runtime
WHEN NEW.manifest_json IS NOT OLD.manifest_json OR NEW.execution_id IS NOT OLD.execution_id
BEGIN SELECT RAISE(ABORT,'auxiliary launch identity is immutable'); END;
CREATE TRIGGER auxiliary_release_verified BEFORE DELETE ON auxiliary_leases
WHEN NOT EXISTS(SELECT 1 FROM auxiliary_executions WHERE id=OLD.execution_id AND fenced=1 AND cleanup=1)
BEGIN SELECT RAISE(ABORT,'cleanup must be verified before release'); END;
CREATE TRIGGER auxiliary_lease_requires_live_execution BEFORE INSERT ON auxiliary_leases
WHEN NOT EXISTS(SELECT 1 FROM auxiliary_executions WHERE id=NEW.execution_id AND cleanup=0 AND fenced=0)
BEGIN SELECT RAISE(ABORT,'lease requires an unfenced execution awaiting cleanup'); END;
CREATE TRIGGER auxiliary_cleanup_monotonic BEFORE UPDATE ON auxiliary_executions
WHEN NEW.fenced<OLD.fenced OR NEW.cleanup<OLD.cleanup
BEGIN SELECT RAISE(ABORT,'execution fencing and cleanup cannot be reversed'); END;
CREATE TRIGGER publication_identity_immutable BEFORE UPDATE ON publication_intents
WHEN NEW.id IS NOT OLD.id OR NEW.job_id IS NOT OLD.job_id OR NEW.unit_id IS NOT OLD.unit_id OR NEW.execution_fence IS NOT OLD.execution_fence
 OR NEW.input_manifest_json IS NOT OLD.input_manifest_json OR NEW.output_digest IS NOT OLD.output_digest OR NEW.output_json IS NOT OLD.output_json
 OR NEW.target_json IS NOT OLD.target_json OR NEW.report_json IS NOT OLD.report_json OR NEW.created_at IS NOT OLD.created_at
BEGIN SELECT RAISE(ABORT,'publication identity is immutable'); END;
CREATE TRIGGER publication_step_identity_immutable BEFORE UPDATE ON publication_steps
WHEN NEW.intent_id IS NOT OLD.intent_id OR NEW.key IS NOT OLD.key OR NEW.request_digest IS NOT OLD.request_digest OR NEW.created_at IS NOT OLD.created_at
 OR OLD.status='confirmed' AND (NEW.status!='confirmed' OR NEW.receipt_json IS NOT OLD.receipt_json)
BEGIN SELECT RAISE(ABORT,'publication step evidence is immutable'); END;
CREATE TRIGGER publication_receipt_no_update BEFORE UPDATE ON publication_receipts
BEGIN SELECT RAISE(ABORT,'publication receipt is immutable'); END;
CREATE TRIGGER publication_receipt_no_delete BEFORE DELETE ON publication_receipts
BEGIN SELECT RAISE(ABORT,'publication receipt is retained'); END;
CREATE TRIGGER publication_intent_no_delete BEFORE DELETE ON publication_intents
BEGIN SELECT RAISE(ABORT,'publication intent is retained'); END;
CREATE TRIGGER publication_step_no_delete BEFORE DELETE ON publication_steps
BEGIN SELECT RAISE(ABORT,'publication step is retained'); END;
CREATE TRIGGER mirror_sources_immutable BEFORE UPDATE ON mirror_sources
 BEGIN SELECT RAISE(ABORT,'mirror source is immutable'); END;
CREATE TRIGGER mirror_sources_retained BEFORE DELETE ON mirror_sources
 BEGIN SELECT RAISE(ABORT,'mirror source is retained'); END;
CREATE TRIGGER mirror_policies_immutable BEFORE UPDATE ON mirror_policies
 BEGIN SELECT RAISE(ABORT,'mirror input is immutable'); END;
CREATE TRIGGER mirror_policies_retained BEFORE DELETE ON mirror_policies
 BEGIN SELECT RAISE(ABORT,'mirror input is retained'); END;
CREATE TRIGGER mirror_sessions_revoke_only BEFORE UPDATE ON mirror_sessions
 WHEN OLD.revoked_at IS NOT NULL OR NEW.revoked_at IS NULL OR
 NEW.id IS NOT OLD.id OR NEW.job_id IS NOT OLD.job_id OR
 NEW.execution_fence IS NOT OLD.execution_fence OR NEW.network_generation IS NOT OLD.network_generation OR
 NEW.source_digest IS NOT OLD.source_digest OR NEW.policy_digest IS NOT OLD.policy_digest OR
 NEW.deadline IS NOT OLD.deadline OR NEW.created_at IS NOT OLD.created_at
 BEGIN SELECT RAISE(ABORT,'mirror sessions only revoke'); END;
CREATE TRIGGER mirror_sessions_retained BEFORE DELETE ON mirror_sessions
 BEGIN SELECT RAISE(ABORT,'mirror sessions are retained'); END;
CREATE TRIGGER mirror_receipts_immutable BEFORE UPDATE ON mirror_receipts
 BEGIN SELECT RAISE(ABORT,'mirror receipt is immutable'); END;
CREATE TRIGGER mirror_receipts_retained BEFORE DELETE ON mirror_receipts
 BEGIN SELECT RAISE(ABORT,'mirror receipt is retained'); END;
CREATE TRIGGER mirror_claims_immutable BEFORE UPDATE ON mirror_claims
 BEGIN SELECT RAISE(ABORT,'mirror claim is immutable'); END;
CREATE TRIGGER mirror_claims_retained BEFORE DELETE ON mirror_claims
 BEGIN SELECT RAISE(ABORT,'mirror claim is retained'); END;
CREATE TRIGGER mirror_job_inputs_immutable BEFORE UPDATE ON mirror_job_inputs
 BEGIN SELECT RAISE(ABORT,'prepared job inputs are immutable'); END;
CREATE TRIGGER mirror_job_inputs_retained BEFORE DELETE ON mirror_job_inputs
 BEGIN SELECT RAISE(ABORT,'prepared job inputs are retained'); END;
