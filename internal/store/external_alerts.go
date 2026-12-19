package store

import (
	"context"
	"database/sql"
	"errors"
	"strconv"
	"strings"
	"time"
)

// Optional external alerts (migration 048). A subscription is a person's
// explicit consent to one operator-configured destination. Without a row here
// the notification trigger records no delivery intent and nothing is sent.

const (
	// ExternalAlertMaxAttempts bounds automatic provider attempts per delivery.
	// The schema enforces the same ceiling.
	ExternalAlertMaxAttempts = 5
	externalAlertTimeLayout  = "2006-01-02T15:04:05.000Z"
)

func externalAlertTime(t time.Time) string { return t.UTC().Format(externalAlertTimeLayout) }

type ExternalAlertSubscription struct {
	ID             string `json:"id"`
	ActorID        string `json:"-"`
	Paused         bool   `json:"-"`
	State          string `json:"state"`
	ConsentVersion int    `json:"consent_version"`
	DestinationID  string `json:"-"`
	ConsentedAt    string `json:"consented_at"`
	UpdatedAt      string `json:"updated_at"`
}

type ExternalAlertAuditEntry struct {
	Action     string `json:"action"`
	ActorName  string `json:"actor_name"`
	DeliveryID string `json:"delivery_id,omitempty"`
	Detail     string `json:"detail"`
	CreatedAt  string `json:"created_at"`
}

func (s *Store) GetExternalAlertSubscription(ctx context.Context, actorID string) (ExternalAlertSubscription, bool, error) {
	var sub ExternalAlertSubscription
	var paused int
	err := s.sql().QueryRowContext(ctx, `SELECT id, actor_id, paused, consent_version, destination_id, consented_at, updated_at
		FROM external_alert_subscriptions WHERE actor_id=?`, actorID).
		Scan(&sub.ID, &sub.ActorID, &paused, &sub.ConsentVersion, &sub.DestinationID, &sub.ConsentedAt, &sub.UpdatedAt)
	if errors.Is(err, sql.ErrNoRows) {
		return ExternalAlertSubscription{}, false, nil
	}
	if err != nil {
		return ExternalAlertSubscription{}, false, err
	}
	sub.Paused = paused != 0
	sub.State = "active"
	if sub.Paused {
		sub.State = "paused"
	}
	return sub, true, nil
}

// A grant ID binds an intent to the exact consent in force at creation.
// Renewing consent rotates it, even on the same destination. A pause or
// resume never re-grants consent or changes the grant time.
func (s *Store) SaveExternalAlertSubscription(ctx context.Context, actorID, destinationID string, consentVersion int, paused *bool, grant bool) error {
	return s.WithMutation(ctx, func(st *Store) error {
		sub, found, err := st.GetExternalAlertSubscription(ctx, actorID)
		if err != nil {
			return err
		}
		current := found && sub.DestinationID == destinationID && sub.ConsentVersion == consentVersion
		tx := st.sql()
		stamp := externalAlertTime(time.Now())
		// Older settings clients also included consent on pause-only saves.
		if !grant || (paused != nil && current) {
			if !found || paused == nil {
				return conflict("an existing subscription is required", nil)
			}
			if !*paused && !current {
				return conflict("review the current destination and terms before resuming", nil)
			}
			if _, err := tx.ExecContext(ctx, `UPDATE external_alert_subscriptions SET paused=?, updated_at=? WHERE id=?`, boolInt(*paused), stamp, sub.ID); err != nil {
				return err
			}
			// A personal mute discards queued alerts, including those created
			// during an operator outage. A channel pause only holds the queue.
			if *paused || sub.Paused {
				if _, err := tx.ExecContext(ctx, `UPDATE external_alert_deliveries SET state='suppressed',reason='subscription_paused',
                    updated_at=?,finished_at=?,lease_token=NULL,lease_expires_at=NULL
                    WHERE recipient_id=? AND subscription_id=? AND (state='pending' OR (state='sending' AND call_started_at IS NULL))`,
					stamp, stamp, actorID, sub.ID); err != nil {
					return err
				}
			}
			action := "subscription.resume"
			if *paused {
				action = "subscription.pause"
			}
			return externalAlertAuditTx(ctx, tx, actorID, action, "", "")
		}
		if destinationID == "" || consentVersion <= 0 {
			return invalid("a current destination and terms are required", nil)
		}
		muted := paused != nil && *paused
		if _, err := tx.ExecContext(ctx, `INSERT INTO external_alert_subscriptions(id, actor_id, paused, consent_version, destination_id, consented_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(actor_id) DO UPDATE SET id=excluded.id,paused=excluded.paused, consent_version=excluded.consent_version,
                destination_id=excluded.destination_id, consented_at=excluded.consented_at, updated_at=excluded.updated_at`,
			newID(), actorID, boolInt(muted), consentVersion, destinationID, stamp, stamp); err != nil {
			return err
		}
		detail := "active"
		if muted {
			detail = "paused"
		}
		return externalAlertAuditTx(ctx, tx, actorID, "subscription.consent", "", detail)
	})
}

// DeleteExternalAlertSubscription withdraws consent and suppresses every
// delivery that has not been handed to a worker. It is always available.
func (s *Store) DeleteExternalAlertSubscription(ctx context.Context, actorID string) error {
	return s.withTx(ctx, func(tx *sql.Tx) error {
		result, err := tx.ExecContext(ctx, `DELETE FROM external_alert_subscriptions WHERE actor_id=?`, actorID)
		if err != nil {
			return err
		}
		stamp := externalAlertTime(time.Now())
		if _, err := tx.ExecContext(ctx, `UPDATE external_alert_deliveries SET state='suppressed', reason='unsubscribed',
			updated_at=?, finished_at=? WHERE recipient_id=? AND state='pending'`, stamp, stamp, actorID); err != nil {
			return err
		}
		if removed, _ := result.RowsAffected(); removed == 0 {
			return nil
		}
		return externalAlertAuditTx(ctx, tx, actorID, "subscription.remove", "", "")
	})
}

func (s *Store) ExternalAlertChannelPaused(ctx context.Context) (bool, error) {
	var paused int
	err := s.sql().QueryRowContext(ctx, `SELECT paused FROM external_alert_channel WHERE id=1`).Scan(&paused)
	return paused != 0, err
}

// SetExternalAlertChannelPaused is the operator switch. It never touches the
// queue: paused deliveries stay pending and resume when the switch reopens.
func (s *Store) SetExternalAlertChannelPaused(ctx context.Context, actorID string, paused bool, reason string) error {
	reason = strings.TrimSpace(reason)
	if reason == "" || len(reason) > 500 {
		return invalid("reason must be 1 to 500 characters", map[string]any{"field": "reason"})
	}
	return s.withTx(ctx, func(tx *sql.Tx) error {
		if _, err := tx.ExecContext(ctx, `UPDATE external_alert_channel SET paused=?, updated_at=? WHERE id=1`,
			boolInt(paused), externalAlertTime(time.Now())); err != nil {
			return err
		}
		action := "channel.resume"
		if paused {
			action = "channel.pause"
		}
		return externalAlertAuditTx(ctx, tx, actorID, action, "", reason)
	})
}

func externalAlertAuditTx(ctx context.Context, tx dependencySQL, actorID, action, deliveryID, detail string) error {
	_, err := tx.ExecContext(ctx, `INSERT INTO external_alert_audit(id, actor_id, action, delivery_id, detail, created_at)
		VALUES (?, ?, ?, NULLIF(?, ''), ?, ?)`, newID(), actorID, action, deliveryID, detail, externalAlertTime(time.Now()))
	return err
}

func (s *Store) ListExternalAlertAudit(ctx context.Context, limit int) ([]ExternalAlertAuditEntry, error) {
	rows, err := s.sql().QueryContext(ctx, `SELECT e.action, coalesce(a.name, ''), coalesce(e.delivery_id, ''), e.detail, e.created_at
		FROM external_alert_audit e LEFT JOIN actors a ON a.id=e.actor_id
		ORDER BY e.created_at DESC, e.id LIMIT ?`, limit)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	entries := []ExternalAlertAuditEntry{}
	for rows.Next() {
		var entry ExternalAlertAuditEntry
		if err := rows.Scan(&entry.Action, &entry.ActorName, &entry.DeliveryID, &entry.Detail, &entry.CreatedAt); err != nil {
			return nil, err
		}
		entries = append(entries, entry)
	}
	return entries, rows.Err()
}

// externalAlertRecipientEligible is the current-access check shared by the
// worker and the deep link. Only an enabled human with present access to the
// project qualifies; an agent actor can never receive an external alert.
func externalAlertRecipientEligible(ctx context.Context, q dependencySQL, actorID, projectID string) (bool, error) {
	var eligible int
	err := q.QueryRowContext(ctx, `SELECT EXISTS(
		SELECT 1 FROM actors a JOIN workspace_memberships wm ON wm.actor_id=a.id
		WHERE a.id=? AND a.kind='human' AND a.disabled_at IS NULL
		  AND (wm.role IN ('owner','admin')
		       OR EXISTS (SELECT 1 FROM project_memberships pm WHERE pm.actor_id=a.id AND pm.project_id=?)))`,
		actorID, projectID).Scan(&eligible)
	return eligible != 0, err
}

// ExternalAlertLink is what an authorized recipient may learn from a link.
type ExternalAlertLink struct {
	Path         string `json:"path"`
	RequestState string `json:"request_state"`
}

// ResolveExternalAlertLink re-authorizes an alert link at open time. Every
// refusal is the same not-found error so a link reveals nothing by itself.
func (s *Store) ResolveExternalAlertLink(ctx context.Context, actorID, deliveryID string) (ExternalAlertLink, error) {
	missing := notFound("alert link not found")
	var projectID, slug, key string
	var number int64
	var requestID, resolvedAt sql.NullString
	err := s.sql().QueryRowContext(ctx, `SELECT p.id, p.slug, p.key, t.number, d.request_id, w.resolved_at
		FROM external_alert_deliveries d
		JOIN tasks t ON t.id=d.task_id AND t.project_id=d.project_id AND t.deleted_at IS NULL
		JOIN projects p ON p.id=t.project_id AND p.archived_at IS NULL
		LEFT JOIN work_requests w ON w.id=d.request_id
		WHERE d.id=? AND d.recipient_id=?`, deliveryID, actorID).Scan(&projectID, &slug, &key, &number, &requestID, &resolvedAt)
	if errors.Is(err, sql.ErrNoRows) {
		return ExternalAlertLink{}, missing
	}
	if err != nil {
		return ExternalAlertLink{}, err
	}
	eligible, err := externalAlertRecipientEligible(ctx, s.sql(), actorID, projectID)
	if err != nil {
		return ExternalAlertLink{}, err
	}
	if !eligible {
		return ExternalAlertLink{}, missing
	}
	link := ExternalAlertLink{Path: "/p/" + slug + "/tasks/" + key + "-" + strconv.FormatInt(number, 10), RequestState: "open"}
	if !requestID.Valid {
		link.RequestState = "unknown"
	} else if resolvedAt.Valid {
		link.RequestState = "resolved"
	}
	return link, nil
}
