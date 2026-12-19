package store

import (
	"context"
	"database/sql"
	"errors"
	"time"
)

// Delivery ownership for optional external alerts. A worker takes a short
// lease in one immediate transaction, calls the provider with no transaction
// open, then records the result only while it still holds that lease.

type ExternalAlertDelivery struct {
	ID             string
	OccurrenceID   string
	RecipientID    string
	SubscriptionID string
	RequestID      string
	ProjectID      string
	TaskID         string
	Attempts       int
	ProviderKey    string
	LeaseToken     string
}

// ExternalAlertResult is the worker's classification of one provider call.
type ExternalAlertResult struct {
	// Kind is delivered, retry, rejected, uncertain or suppressed.
	Kind      string
	Reason    string
	Status    int
	NextRetry time.Duration
}

// ExternalAlertDeliveryView is the restricted Operations projection. It names
// the card by key only and never includes task text or provider credentials.
type ExternalAlertDeliveryView struct {
	ID            string  `json:"id"`
	Outcome       string  `json:"outcome"`
	Reason        string  `json:"reason"`
	Attempts      int     `json:"attempts"`
	MaxAttempts   int     `json:"max_attempts"`
	NextAttemptAt *string `json:"next_attempt_at,omitempty"`
	LastStatus    *int    `json:"last_status,omitempty"`
	RecipientName string  `json:"recipient_name"`
	TaskKey       string  `json:"task_key,omitempty"`
	Retryable     bool    `json:"retryable"`
	DuplicateRisk bool    `json:"duplicate_risk"`
	CreatedAt     string  `json:"created_at"`
	UpdatedAt     string  `json:"updated_at"`
	FinishedAt    *string `json:"finished_at,omitempty"`
}

var externalAlertOutcomes = map[string]string{
	"pending":    `d.state='pending' AND d.attempts=0`,
	"delayed":    `d.state='pending' AND d.attempts>0`,
	"sending":    `d.state='sending'`,
	"delivered":  `d.state='delivered'`,
	"suppressed": `d.state='suppressed'`,
	"uncertain":  `d.state='uncertain'`,
	"exhausted":  `d.state='exhausted'`,
}

// ValidExternalAlertOutcome reports whether outcome is a listing filter.
func ValidExternalAlertOutcome(outcome string) bool {
	_, ok := externalAlertOutcomes[outcome]
	return ok
}

func externalAlertOutcome(state string, attempts int) string {
	if state == "pending" && attempts > 0 {
		return "delayed"
	}
	return state
}

// ClaimExternalAlertDelivery leases at most one delivery. progressed reports
// that a stranded lease was settled without a claim, so the caller should ask
// again. A paused channel claims nothing and leaves the queue untouched.
func (s *Store) ClaimExternalAlertDelivery(ctx context.Context, lease time.Duration, providerIdempotent bool) (delivery ExternalAlertDelivery, claimed, progressed bool, err error) {
	err = s.withImmediateTx(ctx, func(tx dependencySQL) error {
		var paused int
		if err := tx.QueryRowContext(ctx, `SELECT paused FROM external_alert_channel WHERE id=1`).Scan(&paused); err != nil || paused != 0 {
			return err
		}
		current := time.Now()
		stamp := externalAlertTime(current)
		var state string
		var callStarted sql.NullString
		var request, project, task sql.NullString
		row := tx.QueryRowContext(ctx, `SELECT id, occurrence_id, recipient_id, subscription_id, request_id, project_id, task_id,
				attempts, provider_key, state, call_started_at
			FROM external_alert_deliveries
			WHERE (state='sending' AND lease_expires_at<=?) OR (state='pending' AND next_attempt_at<=?)
			ORDER BY CASE state WHEN 'sending' THEN 0 ELSE 1 END, next_attempt_at, id LIMIT 1`, stamp, stamp)
		if err := row.Scan(&delivery.ID, &delivery.OccurrenceID, &delivery.RecipientID, &delivery.SubscriptionID, &request, &project, &task,
			&delivery.Attempts, &delivery.ProviderKey, &state, &callStarted); err != nil {
			if errors.Is(err, sql.ErrNoRows) {
				return nil
			}
			return err
		}
		delivery.RequestID, delivery.ProjectID, delivery.TaskID = request.String, project.String, task.String
		settle := func(final, reason string) error {
			progressed = true
			_, err := tx.ExecContext(ctx, `UPDATE external_alert_deliveries SET state=?, reason=?, lease_token=NULL,
				lease_expires_at=NULL, updated_at=?, finished_at=? WHERE id=?`, final, reason, stamp, stamp, delivery.ID)
			return err
		}
		// The previous owner vanished after it began the provider call. Only a
		// provider that honors the delivery key may be asked again.
		if state == "sending" && callStarted.Valid && !providerIdempotent {
			return settle("uncertain", "owner_lost_after_send")
		}
		if delivery.Attempts >= ExternalAlertMaxAttempts {
			return settle("exhausted", "retries_exhausted")
		}
		delivery.Attempts++
		delivery.LeaseToken = newID()
		claimed = true
		_, err := tx.ExecContext(ctx, `UPDATE external_alert_deliveries SET state='sending', attempts=?, lease_token=?,
			lease_expires_at=?, call_started_at=NULL, updated_at=? WHERE id=?`,
			delivery.Attempts, delivery.LeaseToken, externalAlertTime(current.Add(lease)), stamp, delivery.ID)
		return err
	})
	if err != nil {
		return ExternalAlertDelivery{}, false, false, err
	}
	return delivery, claimed, progressed, nil
}

// ExternalAlertSuppression re-checks consent, access, preference and request
// state for a leased delivery. An empty reason means it may still be sent.
func (s *Store) ExternalAlertSuppression(ctx context.Context, delivery ExternalAlertDelivery, destinationID string, consentVersion int) (string, error) {
	sub, found, err := s.GetExternalAlertSubscription(ctx, delivery.RecipientID)
	switch {
	case err != nil:
		return "", err
	case !found:
		return "unsubscribed", nil
	case sub.ID != delivery.SubscriptionID:
		return "consent_changed", nil
	case sub.Paused:
		return "subscription_paused", nil
	case sub.DestinationID != destinationID:
		return "destination_changed", nil
	case sub.ConsentVersion != consentVersion:
		return "consent_outdated", nil
	}
	if delivery.ProjectID == "" || delivery.TaskID == "" {
		return "target_unavailable", nil
	}
	eligible, err := externalAlertRecipientEligible(ctx, s.sql(), delivery.RecipientID, delivery.ProjectID)
	if err != nil {
		return "", err
	}
	if !eligible {
		return "access_revoked", nil
	}
	var enabled int
	err = s.sql().QueryRowContext(ctx, `SELECT work_requests FROM notification_preferences WHERE actor_id=?`, delivery.RecipientID).Scan(&enabled)
	if err != nil && !errors.Is(err, sql.ErrNoRows) {
		return "", err
	}
	if err == nil && enabled == 0 {
		return "category_muted", nil
	}
	var live int
	if err := s.sql().QueryRowContext(ctx, `SELECT EXISTS(SELECT 1 FROM tasks t JOIN projects p ON p.id=t.project_id
		WHERE t.id=? AND t.project_id=? AND t.deleted_at IS NULL AND p.archived_at IS NULL)`, delivery.TaskID, delivery.ProjectID).Scan(&live); err != nil {
		return "", err
	}
	if live == 0 {
		return "target_unavailable", nil
	}
	if delivery.RequestID != "" {
		var open int
		if err := s.sql().QueryRowContext(ctx, `SELECT EXISTS(SELECT 1 FROM work_requests WHERE id=? AND task_id=? AND project_id=? AND resolved_at IS NULL)`, delivery.RequestID, delivery.TaskID, delivery.ProjectID).Scan(&open); err != nil {
			return "", err
		}
		if open == 0 {
			return "request_resolved", nil
		}
	}
	return "", nil
}

// BeginExternalAlertCall records that the provider is about to be called. It
// refuses when the lease was lost. A channel paused since the claim hands the
// delivery back to the queue without spending the attempt.
func (s *Store) BeginExternalAlertCall(ctx context.Context, delivery ExternalAlertDelivery, destinationID string, consentVersion int) (bool, string, error) {
	started := false
	reason := ""
	err := s.WithMutation(ctx, func(st *Store) error {
		tx := st.sql()
		var paused int
		if err := tx.QueryRowContext(ctx, `SELECT paused FROM external_alert_channel WHERE id=1`).Scan(&paused); err != nil {
			return err
		}
		stamp := externalAlertTime(time.Now())
		if paused != 0 {
			_, err := tx.ExecContext(ctx, `UPDATE external_alert_deliveries SET state='pending', attempts=attempts-1, lease_token=NULL,
				lease_expires_at=NULL, updated_at=? WHERE id=? AND lease_token=? AND state='sending'`, stamp, delivery.ID, delivery.LeaseToken)
			return err
		}
		// Nobody may replace the subscription, revoke membership or move the
		// task between this check and marking the provider call in flight.
		var err error
		reason, err = st.ExternalAlertSuppression(ctx, delivery, destinationID, consentVersion)
		if err != nil || reason != "" {
			return err
		}
		stamp = externalAlertTime(time.Now())
		result, err := tx.ExecContext(ctx, `UPDATE external_alert_deliveries SET call_started_at=?, updated_at=?
			WHERE id=? AND lease_token=? AND state='sending' AND lease_expires_at>?`, stamp, stamp, delivery.ID, delivery.LeaseToken, stamp)
		if err != nil {
			return err
		}
		changed, _ := result.RowsAffected()
		started = changed == 1
		return nil
	})
	return started, reason, err
}

// FinishExternalAlertDelivery records a result for the current lease holder.
// A late worker whose lease was reassigned changes nothing.
func (s *Store) FinishExternalAlertDelivery(ctx context.Context, delivery ExternalAlertDelivery, result ExternalAlertResult) (bool, error) {
	current := time.Now()
	stamp := externalAlertTime(current)
	state, reason, finished, next := "", result.Reason, any(stamp), stamp
	switch result.Kind {
	case "delivered":
		state, reason = "delivered", ""
	case "suppressed":
		state = "suppressed"
	case "rejected":
		state = "exhausted"
	case "uncertain":
		state = "uncertain"
	case "retry":
		if delivery.Attempts >= ExternalAlertMaxAttempts {
			state, reason = "exhausted", "retries_exhausted"
		} else {
			state, finished, next = "pending", nil, externalAlertTime(current.Add(result.NextRetry))
		}
	default:
		return false, errors.New("unknown external alert result")
	}
	var status any
	if result.Status > 0 {
		status = result.Status
	}
	applied := false
	err := s.withTx(ctx, func(tx *sql.Tx) error {
		updated, err := tx.ExecContext(ctx, `UPDATE external_alert_deliveries SET state=?, reason=?, last_status=coalesce(?, last_status),
			next_attempt_at=?, lease_token=NULL, lease_expires_at=NULL, updated_at=?, finished_at=?
			WHERE id=? AND lease_token=? AND state='sending'`, state, reason, status, next, stamp, finished, delivery.ID, delivery.LeaseToken)
		if err != nil {
			return err
		}
		changed, _ := updated.RowsAffected()
		applied = changed == 1
		return nil
	})
	return applied, err
}

const externalAlertViewSelect = `SELECT d.id, d.state, d.reason, d.attempts, d.next_attempt_at, d.last_status,
	coalesce(a.name, ''), coalesce(p.key || '-' || t.number, ''), d.created_at, d.updated_at, d.finished_at
	FROM external_alert_deliveries d
	LEFT JOIN actors a ON a.id=d.recipient_id
	LEFT JOIN tasks t ON t.id=d.task_id
	LEFT JOIN projects p ON p.id=t.project_id `

func scanExternalAlertView(scanner interface{ Scan(...any) error }) (ExternalAlertDeliveryView, error) {
	var view ExternalAlertDeliveryView
	var state, next string
	var status sql.NullInt64
	var finished sql.NullString
	if err := scanner.Scan(&view.ID, &state, &view.Reason, &view.Attempts, &next, &status, &view.RecipientName,
		&view.TaskKey, &view.CreatedAt, &view.UpdatedAt, &finished); err != nil {
		return ExternalAlertDeliveryView{}, err
	}
	view.Outcome, view.MaxAttempts = externalAlertOutcome(state, view.Attempts), ExternalAlertMaxAttempts
	view.Retryable = state == "exhausted" || state == "uncertain"
	view.DuplicateRisk = state == "uncertain"
	if state == "pending" {
		view.NextAttemptAt = &next
	}
	if status.Valid {
		value := int(status.Int64)
		view.LastStatus = &value
	}
	if finished.Valid {
		view.FinishedAt = &finished.String
	}
	return view, nil
}

func (s *Store) GetExternalAlertDelivery(ctx context.Context, id string) (ExternalAlertDeliveryView, error) {
	view, err := scanExternalAlertView(s.sql().QueryRowContext(ctx, externalAlertViewSelect+`WHERE d.id=?`, id))
	if errors.Is(err, sql.ErrNoRows) {
		return ExternalAlertDeliveryView{}, notFound("delivery not found")
	}
	return view, err
}

func (s *Store) ListExternalAlertDeliveries(ctx context.Context, outcome string, limit, offset int) ([]ExternalAlertDeliveryView, bool, error) {
	where := "1=1"
	if outcome != "" {
		where = externalAlertOutcomes[outcome]
	}
	rows, err := s.sql().QueryContext(ctx, externalAlertViewSelect+`WHERE `+where+` ORDER BY d.updated_at DESC, d.id LIMIT ? OFFSET ?`, limit+1, offset)
	if err != nil {
		return nil, false, err
	}
	defer rows.Close()
	views := []ExternalAlertDeliveryView{}
	for rows.Next() {
		view, err := scanExternalAlertView(rows)
		if err != nil {
			return nil, false, err
		}
		views = append(views, view)
	}
	if err := rows.Err(); err != nil {
		return nil, false, err
	}
	more := len(views) > limit
	if more {
		views = views[:limit]
	}
	return views, more, nil
}

// ExternalAlertSummary holds low-cardinality queue totals for Operations.
type ExternalAlertSummary struct {
	Counts               map[string]int `json:"counts"`
	Subscriptions        int            `json:"subscriptions"`
	OldestWaitingSeconds int64          `json:"oldest_waiting_seconds"`
}

func (s *Store) ExternalAlertSummary(ctx context.Context) (ExternalAlertSummary, error) {
	summary := ExternalAlertSummary{Counts: map[string]int{}}
	for outcome := range externalAlertOutcomes {
		summary.Counts[outcome] = 0
	}
	rows, err := s.sql().QueryContext(ctx, `SELECT state, attempts>0, count(*) FROM external_alert_deliveries GROUP BY 1, 2`)
	if err != nil {
		return summary, err
	}
	defer rows.Close()
	for rows.Next() {
		var state string
		var attempted, count int
		if err := rows.Scan(&state, &attempted, &count); err != nil {
			return summary, err
		}
		summary.Counts[externalAlertOutcome(state, attempted)] += count
	}
	if err := rows.Err(); err != nil {
		return summary, err
	}
	var oldest sql.NullString
	if err := s.sql().QueryRowContext(ctx, `SELECT (SELECT count(*) FROM external_alert_subscriptions),
		(SELECT min(created_at) FROM external_alert_deliveries WHERE state IN ('pending','sending'))`).Scan(&summary.Subscriptions, &oldest); err != nil {
		return summary, err
	}
	if created, err := time.Parse(externalAlertTimeLayout, oldest.String); err == nil {
		summary.OldestWaitingSeconds = max(int64(time.Since(created).Seconds()), 0)
	}
	return summary, nil
}

// RetryExternalAlertDelivery lets an operator requeue a known failure, or an
// uncertain delivery once the duplicate risk is acknowledged. The provider key
// is kept so a cooperating provider can still discard a repeat.
func (s *Store) RetryExternalAlertDelivery(ctx context.Context, actorID, id string, acknowledgeDuplicateRisk bool) error {
	return s.withTx(ctx, func(tx *sql.Tx) error {
		var state string
		if err := tx.QueryRowContext(ctx, `SELECT state FROM external_alert_deliveries WHERE id=?`, id).Scan(&state); err != nil {
			if errors.Is(err, sql.ErrNoRows) {
				return notFound("delivery not found")
			}
			return err
		}
		if state != "exhausted" && !(state == "uncertain" && acknowledgeDuplicateRisk) {
			return conflict("delivery cannot be retried in its current state", map[string]any{"state": state})
		}
		stamp := externalAlertTime(time.Now())
		if _, err := tx.ExecContext(ctx, `UPDATE external_alert_deliveries SET state='pending', reason='', attempts=0,
			next_attempt_at=?, lease_token=NULL, lease_expires_at=NULL, call_started_at=NULL, updated_at=?, finished_at=NULL
			WHERE id=?`, stamp, stamp, id); err != nil {
			return err
		}
		return externalAlertAuditTx(ctx, tx, actorID, "delivery.retry", id, "from "+state)
	})
}
