-- Only live submissions create requests. Historical progress is evidence,
-- never proof of surrender or consent to a new reminder.
ALTER TABLE notification_preferences ADD COLUMN work_requests INTEGER NOT NULL DEFAULT 1 CHECK (work_requests IN (0,1));
CREATE TABLE work_requests (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK(kind IN ('review','waiting','continuation','intervention')),
    originator_id TEXT NOT NULL,
    reviewer_id TEXT,
    submitted_version INTEGER NOT NULL,
    history_id TEXT REFERENCES task_agent_work_history(id) ON DELETE SET NULL,
    summary TEXT NOT NULL,
    next_action TEXT NOT NULL,
    finish_condition TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    event_cursor INTEGER,
    recipient_count INTEGER NOT NULL DEFAULT 0,
    fanout_limited INTEGER NOT NULL DEFAULT 0,
    resolved_at TEXT,
    responder_id TEXT,
    responder_name TEXT,
    resolution TEXT,
    reason TEXT,
    decision_cursor INTEGER,
    CHECK(kind <> 'intervention' OR resolved_at IS NOT NULL)
);
CREATE UNIQUE INDEX work_request_open ON work_requests(task_id) WHERE resolved_at IS NULL;
CREATE INDEX work_request_queue ON work_requests(project_id,kind,created_at) WHERE resolved_at IS NULL;
CREATE INDEX work_history_latest ON task_agent_work_history(task_id,progress_event_cursor DESC);
CREATE INDEX work_request_history ON work_requests(task_id,resolved_at DESC);
CREATE INDEX work_request_acceptance ON work_requests(project_id,originator_id) WHERE resolution='accept';

-- Enforce these invariants even for a bulk, import or compatibility writer.
CREATE TRIGGER protect_pending_work BEFORE UPDATE OF claimed_by,claim_expires_at,completed_at,column_id,project_id ON tasks
WHEN NEW.deleted_at IS NULL AND (
    NEW.column_id IS NOT OLD.column_id OR NEW.project_id IS NOT OLD.project_id
    OR NEW.completed_at IS NOT OLD.completed_at
    OR (NEW.claimed_by IS NOT NULL AND (NEW.claimed_by IS NOT OLD.claimed_by
        OR (NEW.claim_expires_at IS NOT OLD.claim_expires_at AND coalesce(julianday(OLD.claim_expires_at),0)<=julianday('now'))))
) AND EXISTS(SELECT 1 FROM work_requests WHERE task_id=NEW.id AND resolved_at IS NULL AND kind IN ('review','waiting'))
BEGIN
    SELECT RAISE(ABORT,'work_request_pending');
END;
CREATE TRIGGER protect_pending_column BEFORE UPDATE OF semantic_state,archived_at ON columns
WHEN (NEW.semantic_state IS NOT OLD.semantic_state OR NEW.archived_at IS NOT OLD.archived_at)
AND EXISTS(SELECT 1 FROM tasks t JOIN work_requests w ON w.task_id=t.id WHERE t.column_id=NEW.id AND w.resolved_at IS NULL)
BEGIN
    SELECT RAISE(ABORT,'work_request_pending');
END;
CREATE TRIGGER close_work_on_delete AFTER UPDATE OF deleted_at ON tasks WHEN NEW.deleted_at IS NOT NULL
BEGIN
    UPDATE work_requests SET resolved_at=NEW.deleted_at,resolution='deleted' WHERE task_id=NEW.id AND resolved_at IS NULL;
END;
CREATE TRIGGER close_work_on_archive AFTER UPDATE OF archived_at ON projects WHEN NEW.archived_at IS NOT NULL
BEGIN
    UPDATE work_requests SET resolved_at=NEW.archived_at,resolution='archived' WHERE project_id=NEW.id AND resolved_at IS NULL;
END;
CREATE TRIGGER finish_continuation AFTER UPDATE OF claimed_by,column_id,completed_at ON tasks
WHEN NEW.claimed_by IS NOT NULL OR NEW.column_id IS NOT OLD.column_id OR NEW.completed_at IS NOT NULL
BEGIN
    UPDATE work_requests SET resolved_at=strftime('%Y-%m-%dT%H:%M:%fZ','now'),
        resolution=CASE WHEN NEW.claimed_by IS NULL THEN 'redirected' ELSE 'resumed' END,
        responder_id=NEW.claimed_by,responder_name=(SELECT name FROM actors WHERE id=NEW.claimed_by)
    WHERE task_id=NEW.id AND resolved_at IS NULL AND kind='continuation';
END;

-- A public claim generation is unrelated to the secret session fence.
-- Index only pending deadlines so a quiet project cannot starve behind old rows.
CREATE TABLE work_claim_deadlines (
    task_id TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
    generation TEXT NOT NULL,
    deadline TEXT NOT NULL,
    started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    has_progress INTEGER NOT NULL DEFAULT 0 CHECK(has_progress IN (0,1)),
    reminded_at TEXT
);
CREATE INDEX work_deadline_due ON work_claim_deadlines(julianday(deadline),task_id) WHERE reminded_at IS NULL;
INSERT INTO work_claim_deadlines(task_id,generation,deadline,has_progress,reminded_at)
SELECT id,lower(hex(randomblob(16))),claim_expires_at,
    EXISTS (SELECT 1 FROM task_agent_work aw WHERE aw.task_id=tasks.id AND aw.actor_id=tasks.claimed_by),
    CASE WHEN julianday(claim_expires_at)<=julianday('now') THEN claim_expires_at END
FROM tasks WHERE claimed_by IS NOT NULL AND claim_expires_at IS NOT NULL AND completed_at IS NULL AND deleted_at IS NULL;
CREATE TRIGGER work_claim_created AFTER INSERT ON tasks
WHEN NEW.claimed_by IS NOT NULL AND NEW.claim_expires_at IS NOT NULL
BEGIN
    INSERT INTO work_claim_deadlines(task_id,generation,deadline) VALUES(NEW.id,lower(hex(randomblob(16))),NEW.claim_expires_at);
END;
CREATE TRIGGER work_claim_changed AFTER UPDATE OF claimed_by,claim_expires_at,completed_at,deleted_at ON tasks
BEGIN
    DELETE FROM work_claim_deadlines WHERE task_id=NEW.id AND
        (NEW.claimed_by IS NULL OR NEW.claim_expires_at IS NULL OR NEW.completed_at IS NOT NULL OR NEW.deleted_at IS NOT NULL);
    INSERT INTO work_claim_deadlines(task_id,generation,deadline)
    SELECT NEW.id,lower(hex(randomblob(16))),NEW.claim_expires_at
    WHERE NEW.claimed_by IS NOT NULL AND NEW.claim_expires_at IS NOT NULL AND NEW.completed_at IS NULL AND NEW.deleted_at IS NULL
    ON CONFLICT(task_id) DO UPDATE SET
        generation=CASE WHEN NEW.claimed_by IS NOT OLD.claimed_by OR coalesce(julianday(OLD.claim_expires_at),0)<=julianday('now')
                        THEN excluded.generation ELSE generation END,
        started_at=CASE WHEN NEW.claimed_by IS NOT OLD.claimed_by OR coalesce(julianday(OLD.claim_expires_at),0)<=julianday('now')
                        THEN excluded.started_at ELSE started_at END,
        has_progress=CASE WHEN NEW.claimed_by IS NOT OLD.claimed_by OR coalesce(julianday(OLD.claim_expires_at),0)<=julianday('now')
                          THEN 0 ELSE has_progress END,
        deadline=excluded.deadline,reminded_at=NULL;
END;

-- Only an actual publication binds a pulse to this generation. Renewal,
-- heartbeat and a previous session's report cannot impersonate a new pulse.
CREATE TRIGGER work_claim_progress AFTER INSERT ON task_agent_work_history
BEGIN
    UPDATE work_claim_deadlines SET has_progress=1 WHERE task_id=NEW.task_id AND has_progress=0
        AND EXISTS (SELECT 1 FROM tasks WHERE id=NEW.task_id AND claimed_by=NEW.actor_id);
END;

-- Undo restores the original occurrence without reissuing notices or
-- resurrecting an execution lease. Explicit decisions are never undone.
CREATE TRIGGER restore_deleted_request AFTER UPDATE OF deleted_at ON tasks
WHEN NEW.deleted_at IS NULL AND OLD.deleted_at IS NOT NULL AND NEW.completed_at IS NULL
BEGIN
    UPDATE work_requests SET resolution=NULL,resolved_at=NULL
    WHERE task_id=NEW.id AND project_id=NEW.project_id AND resolution IN ('deleted','archived')
    AND EXISTS(SELECT 1 FROM projects p WHERE p.id=NEW.project_id AND p.archived_at IS NULL);
END;
CREATE TRIGGER restore_archived_requests AFTER UPDATE OF archived_at ON projects
WHEN OLD.archived_at IS NOT NULL AND NEW.archived_at IS NULL
BEGIN
    UPDATE work_requests SET resolution=NULL,resolved_at=NULL
    WHERE project_id=NEW.id AND resolution IN ('deleted','archived')
    AND EXISTS(SELECT 1 FROM tasks t WHERE t.id=work_requests.task_id AND t.project_id=NEW.id
       AND t.completed_at IS NULL AND t.deleted_at IS NULL);
END;
