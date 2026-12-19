-- Optional external alerts (overhaul track F). Everything here is additive and
-- inert until a person subscribes: no subscription row means no delivery row.
-- All timestamps use the fixed-width UTC millisecond form so they compare as text.

CREATE TABLE external_alert_subscriptions (
    id TEXT PRIMARY KEY,
    actor_id TEXT NOT NULL UNIQUE REFERENCES actors(id) ON DELETE CASCADE,
    paused INTEGER NOT NULL DEFAULT 0 CHECK (paused IN (0, 1)),
    consent_version INTEGER NOT NULL,
    -- Fingerprint of the operator destination the person consented to.
    destination_id TEXT NOT NULL,
    consented_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- The operator's runtime switch. Pausing stops sends and keeps the queue.
CREATE TABLE external_alert_channel (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    paused INTEGER NOT NULL DEFAULT 0 CHECK (paused IN (0, 1)),
    updated_at TEXT
);
INSERT INTO external_alert_channel(id, paused) VALUES (1, 0);

CREATE TABLE external_alert_deliveries (
    id TEXT PRIMARY KEY,
    occurrence_id TEXT NOT NULL,
    recipient_id TEXT NOT NULL REFERENCES actors(id) ON DELETE CASCADE,
    subscription_id TEXT NOT NULL,
    notification_id TEXT NOT NULL,
    request_id TEXT,
    project_id TEXT,
    task_id TEXT,
    state TEXT NOT NULL DEFAULT 'pending'
        CHECK (state IN ('pending', 'sending', 'delivered', 'suppressed', 'uncertain', 'exhausted')),
    reason TEXT NOT NULL DEFAULT '',
    -- Counted when a worker takes the lease, so a crash cannot hide an attempt.
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 5),
    next_attempt_at TEXT NOT NULL,
    lease_token TEXT,
    lease_expires_at TEXT,
    -- Set immediately before the provider call. A lost lease with this set
    -- means the provider may already have accepted the request.
    call_started_at TEXT,
    -- Stable across every attempt and operator retry of this delivery.
    provider_key TEXT NOT NULL,
    last_status INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    finished_at TEXT,
    UNIQUE (occurrence_id, recipient_id)
);
CREATE INDEX external_alert_due ON external_alert_deliveries(next_attempt_at, id) WHERE state = 'pending';
CREATE INDEX external_alert_leased ON external_alert_deliveries(lease_expires_at, id) WHERE state = 'sending';
CREATE INDEX external_alert_listing ON external_alert_deliveries(state, updated_at DESC, id);
CREATE INDEX external_alert_recipient ON external_alert_deliveries(recipient_id, state);

CREATE TABLE external_alert_audit (
    id TEXT PRIMARY KEY,
    actor_id TEXT,
    action TEXT NOT NULL,
    delivery_id TEXT,
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX external_alert_audit_recent ON external_alert_audit(created_at DESC, id);

-- The delivery intent commits with the inbox item that caused it. The request
-- identity comes from the notification payload, else the task's open request,
-- else the notification itself. INSERT OR IGNORE keeps one intent per
-- occurrence and recipient and can never fail the inbox write.
CREATE TRIGGER external_alert_intent AFTER INSERT ON notifications
WHEN NEW.event_type = 'work.requested'
 AND EXISTS (SELECT 1 FROM external_alert_subscriptions WHERE actor_id = NEW.recipient_id)
BEGIN
    INSERT OR IGNORE INTO external_alert_deliveries(
        id, occurrence_id, recipient_id, subscription_id, notification_id, request_id, project_id, task_id,
        next_attempt_at, provider_key, created_at, updated_at)
    SELECT lower(hex(randomblob(16))), coalesce(source.request_id, NEW.id), NEW.recipient_id, s.id, NEW.id,
        source.request_id, NEW.project_id, NEW.task_id,
        strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), lower(hex(randomblob(16))),
        strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
    FROM external_alert_subscriptions s,
        (SELECT coalesce(
            (SELECT w.id FROM work_requests w WHERE w.id IN (
                json_extract(NEW.payload, '$.request_id'), json_extract(NEW.payload, '$.work_request_id'),
                json_extract(NEW.payload, '$.source_id')) LIMIT 1),
            (SELECT w.id FROM work_requests w WHERE w.task_id = NEW.task_id AND w.resolved_at IS NULL LIMIT 1)
        ) AS request_id) AS source
    WHERE s.actor_id = NEW.recipient_id;
END;
