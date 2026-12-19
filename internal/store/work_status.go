package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"time"
)

type WorkRequest struct {
	ID               string `json:"id"`
	Kind             string `json:"kind"`
	OriginatorID     string `json:"originator_id"`
	ReviewerID       string `json:"reviewer_id,omitempty"`
	Summary          string `json:"summary"`
	NextAction       string `json:"next_action"`
	FinishCondition  string `json:"finish_condition"`
	HistoryID        string `json:"history_id,omitempty"`
	CreatedAt        string `json:"created_at"`
	SubmittedVersion int64  `json:"submitted_version"`
	RecipientCount   int    `json:"recipient_count"`
	FanoutLimited    bool   `json:"fanout_limited,omitempty"`
}

type WorkDecision struct {
	RequestID string `json:"request_id"`
	Action    string `json:"action"`
	ActorID   string `json:"actor_id"`
	ActorName string `json:"actor_name"`
	At        string `json:"at"`
	Reason    string `json:"reason"`
}

type WorkStatus struct {
	Reason             string        `json:"reason"`
	Facts              []string      `json:"facts"`
	ServerTime         string        `json:"server_time"`
	Deadline           string        `json:"deadline,omitempty"`
	ResponsibleActorID string        `json:"responsible_actor_id,omitempty"`
	ClaimGeneration    string        `json:"claim_generation,omitempty"`
	Actions            []string      `json:"actions"`
	Request            *WorkRequest  `json:"request,omitempty"`
	LastDecision       *WorkDecision `json:"last_decision,omitempty"`
}

type workViewer struct {
	actor        string
	human, admin bool
}
type workViewerKey struct{}

// WithWorkViewer restricts action hints. The write path independently checks
// the authenticated actor's current project membership inside the transaction.
func WithWorkViewer(ctx context.Context, actor string, human, admin bool) context.Context {
	return context.WithValue(ctx, workViewerKey{}, workViewer{actor, human, admin})
}

// A single indexed join serves both detail and collection reads. Only the
// most recent decision is needed here. Evidence stays on the history row.
const workProjection = `c.semantic_state,coalesce(d.generation,''),coalesce(owner.kind,''),
 coalesce(julianday(t.claim_expires_at)>julianday(?),0),coalesce(d.started_at,''),coalesce(d.has_progress,0),
 CASE WHEN w.id IS NOT NULL THEN json_object('id',w.id,'kind',w.kind,'originator_id',w.originator_id,
 'reviewer_id',w.reviewer_id,'summary',w.summary,'next_action',w.next_action,'finish_condition',w.finish_condition,
 'history_id',w.history_id,'created_at',w.created_at,'submitted_version',w.submitted_version,'recipient_count',w.recipient_count) END,
 coalesce(w.fanout_limited,0),
 CASE WHEN last.id IS NOT NULL THEN json_object('request_id',last.id,'action',last.resolution,'actor_id',last.responder_id,
 'actor_name',last.responder_name,'at',last.resolved_at,'reason',last.reason) END,
 CASE WHEN last.id IS NULL THEN 0 WHEN last.history_id IS NULL THEN NOT EXISTS(SELECT 1 FROM task_agent_work_history h WHERE h.task_id=t.id AND h.created_at>last.resolved_at) ELSE coalesce(last.history_id=(SELECT h.id FROM task_agent_work_history h WHERE h.task_id=t.id ORDER BY h.progress_event_cursor DESC LIMIT 1),0) END`
const workJoins = ` LEFT JOIN work_claim_deadlines d ON d.task_id=t.id
 LEFT JOIN work_requests w ON w.task_id=t.id AND w.resolved_at IS NULL
 LEFT JOIN work_requests last ON last.id=(SELECT z.id FROM work_requests z WHERE z.task_id=t.id AND z.resolved_at IS NOT NULL ORDER BY z.resolved_at DESC,z.rowid DESC LIMIT 1)`

type workProjectionRow struct {
	state, generation, assigneeKind     string
	claimStart                          string
	live, limited, handled, hasProgress bool
	request, decision                   sql.NullString
}

func (p *workProjectionRow) scan(row interface{ Scan(...any) error }, prefix ...any) error {
	return row.Scan(append(prefix, &p.state, &p.generation, &p.assigneeKind, &p.live, &p.claimStart, &p.hasProgress,
		&p.request, &p.limited, &p.decision, &p.handled)...)
}

func (s *Store) populateWorkStatus(ctx context.Context, t *Task, at time.Time) error {
	var p workProjectionRow
	err := p.scan(s.sql().QueryRowContext(ctx, `SELECT `+workProjection+` FROM tasks t JOIN columns c ON c.id=t.column_id
		LEFT JOIN actors owner ON owner.id=t.assignee_id`+workJoins+` WHERE t.id=?`, at.UTC().Format(time.RFC3339Nano), t.ID))
	if errors.Is(err, sql.ErrNoRows) {
		return notFound("task not found")
	}
	if err != nil {
		return err
	}
	return p.apply(ctx, t, at)
}

func (p *workProjectionRow) apply(ctx context.Context, t *Task, at time.Time) error {
	viewer, withViewer := ctx.Value(workViewerKey{}).(workViewer)
	status := &WorkStatus{Reason: "idle", ServerTime: at.UTC().Format(time.RFC3339Nano), Actions: []string{}, Facts: []string{}}
	if !withViewer {
		status.ServerTime = ""
	}
	t.WorkStatus = status
	if p.decision.Valid {
		if err := json.Unmarshal([]byte(p.decision.String), &status.LastDecision); err != nil {
			return err
		}
	}
	if t.CompletedAt != nil {
		status.Reason = "completed"
		return nil
	}
	if p.request.Valid {
		if err := json.Unmarshal([]byte(p.request.String), &status.Request); err != nil {
			return err
		}
		status.Request.FanoutLimited = p.limited
	}
	if t.Assignee != nil {
		status.ResponsibleActorID = *t.Assignee
		status.Reason = "assigned"
	}
	if t.ClaimExpiresAt != nil {
		status.Deadline = *t.ClaimExpiresAt
	}
	aw := t.AgentWork
	if (p.handled || (p.live && !p.hasProgress)) && aw != nil && status.Request == nil {
		aw.ActionNeeded = false
	}
	if p.live && t.ClaimedBy != nil {
		status.ClaimGeneration = p.generation
		status.ResponsibleActorID = *t.ClaimedBy
		status.Reason = "working"
		if !p.hasProgress {
			if start, err := time.Parse(time.RFC3339Nano, p.claimStart); err == nil && !at.Before(start.Add(AgentWorkStaleAfter)) {
				status.Reason = "quiet"
			}
		} else if aw != nil && aw.ActorID == *t.ClaimedBy {
			switch {
			case aw.State == "handoff" && !p.handled:
				status.Reason = "legacy_handoff"
			case aw.State == "waiting" && !p.handled:
				status.Reason = "waiting"
			case aw.Stale:
				status.Reason = "quiet"
			case aw.State == "verifying":
				status.Reason = "verifying"
			}
		}
		if viewer.admin {
			status.Actions = append(status.Actions, "recover")
			if status.Reason == "legacy_handoff" && status.Request == nil {
				status.Actions = append(status.Actions, "convert_review", "convert_continuation")
			}
		}
	} else if p.state == "active" {
		if t.ClaimedBy != nil {
			status.Reason = "expired"
		} else if p.assigneeKind != "human" {
			status.Reason = "unclaimed"
		}
		// A legacy release leaves the evidence available for review, but
		// there is no longer a held claim to recover or convert.
		if status.Request == nil && aw != nil && !p.handled && aw.State == "waiting" {
			status.Reason = "waiting"
		}
	}
	if status.Reason != "idle" {
		status.Facts = append(status.Facts, status.Reason)
	}
	if r := status.Request; r != nil {
		status.Reason = r.Kind
		if len(status.Facts) == 0 || status.Facts[0] != r.Kind {
			status.Facts = append(status.Facts, r.Kind)
		}
		status.ResponsibleActorID = r.ReviewerID
		if r.ReviewerID == "" && t.Assignee != nil {
			status.ResponsibleActorID = *t.Assignee
		}
		if viewer.human {
			switch r.Kind {
			case "review":
				if viewer.actor != r.OriginatorID {
					status.Actions = append(status.Actions, "accept")
				}
				status.Actions = append(status.Actions, "changes", "ready", "backlog", "continue", "cancel")
			case "waiting":
				status.Actions = append(status.Actions, "answer", "cancel")
				if !p.live {
					status.Actions = append(status.Actions, "ready", "backlog", "continue")
				}
			case "continuation":
				status.Actions = append(status.Actions, "cancel", "ready", "backlog")
			}
		}
	}
	if p.state == "blocked" || t.DependencySummary.Blocked {
		status.blocked()
	}
	return nil
}

// Pulse filters and rollups must agree with the request's disposition. A
// historical Waiting or handoff pulse stays readable after the decision.
const actionablePulseSQL = `(EXISTS(SELECT 1 FROM work_requests wr WHERE wr.task_id=aw.task_id AND wr.resolved_at IS NULL)
 OR ((aw.state IN ('waiting','handoff') OR julianday(aw.updated_at)<=julianday(?))
 AND NOT EXISTS (SELECT 1 FROM work_requests wr WHERE wr.task_id=aw.task_id AND wr.resolved_at IS NOT NULL
 AND wr.history_id=(SELECT h.id FROM task_agent_work_history h WHERE h.task_id=aw.task_id ORDER BY h.progress_event_cursor DESC LIMIT 1))))`

func (w *WorkStatus) blocked() {
	if w == nil || w.Reason == "blocked" || w.Reason == "completed" {
		return
	}
	w.Reason = "blocked"
	w.Facts = append(w.Facts, "blocked")
	allowed := w.Actions[:0]
	for _, a := range w.Actions {
		if a != "accept" && a != "continue" {
			allowed = append(allowed, a)
		}
	}
	w.Actions = allowed
}
