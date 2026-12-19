package store

import (
	"context"
	"database/sql"
	"errors"
	"strings"
)

type WorkReviewInput struct {
	RequestID       string  `json:"request_id"`
	Action          string  `json:"action"`
	Reason          string  `json:"reason"`
	ClaimGeneration string  `json:"claim_generation"`
	Resolution      string  `json:"resolution"`
	ResolutionNotes string  `json:"resolution_notes"`
	DuplicateOf     *string `json:"duplicate_of"`
}

// A review has its own durable notification. Nested lifecycle methods still
// publish their normal activity events and notifications on dependent tasks.
type decidingWorkKey struct{}

func (s *Store) DecideWork(ctx context.Context, id, actor string, version int64, in WorkReviewInput) (Task, error) {
	var result Task
	ctx = context.WithValue(ctx, decidingWorkKey{}, id)
	err := s.WithMutation(ctx, func(st *Store) error {
		t, err := st.GetTask(ctx, id)
		if err != nil {
			return err
		}
		tx := st.sql()
		var role string
		err = tx.QueryRowContext(ctx, `SELECT wm.role FROM workspace_memberships wm JOIN actors a ON a.id=wm.actor_id
   JOIN projects p ON p.id=? AND p.archived_at IS NULL
   WHERE a.id=? AND a.kind='human' AND a.disabled_at IS NULL AND
   (wm.role IN ('owner','admin') OR EXISTS(SELECT 1 FROM project_memberships WHERE actor_id=a.id AND project_id=p.id))`, t.ProjectID, actor).Scan(&role)
		if errors.Is(err, sql.ErrNoRows) {
			return forbidden("Current project membership is required.")
		}
		if err != nil {
			return err
		}
		if version != t.Version || t.CompletedAt != nil {
			return conflict("The task changed. Refresh before deciding.", map[string]any{"current": t})
		}
		in.Reason = strings.TrimSpace(in.Reason)
		if len(in.Reason) > 9500 || len(in.ResolutionNotes) > 9500 {
			return invalid("Feedback is too long.", nil)
		}
		if in.Action != "accept" && in.Action != "ready" && in.Action != "backlog" && in.Reason == "" {
			return invalid("Include a reason or answer.", nil)
		}
		if in.Action == "recover" || in.Action == "convert_review" || in.Action == "convert_continuation" {
			if !IsWorkspaceAdminRole(role) {
				return forbidden("A workspace administrator must release another worker's claim.")
			}
			if err = st.recoverWork(ctx, t, actor, in); err != nil {
				return err
			}
		} else {
			r := t.WorkStatus.Request
			if r == nil || r.ID != in.RequestID {
				return conflict("This request changed. Refresh the task.", map[string]any{"current": t})
			}
			if err = st.resolveWork(ctx, t, actor, in, *r); err != nil {
				return err
			}
		}
		result, err = st.GetTask(ctx, id)
		return err
	})
	return result, err
}

func (s *Store) resolveWork(ctx context.Context, t Task, actor string, in WorkReviewInput, r WorkRequest) error {
	tx := s.sql()
	switch in.Action {
	case "accept", "changes":
		if in.Action == "accept" && actor == r.OriginatorID {
			return forbidden("A different project member must accept this handoff.")
		}
		if r.Kind != "review" {
			return conflict("This task is not awaiting review.", nil)
		}
	case "answer":
		if r.Kind != "waiting" {
			return conflict("This question is no longer open.", nil)
		}
	case "continue", "ready", "backlog":
		if t.WorkStatus.ClaimGeneration != "" {
			return conflict("Release the live claim before redirecting work.", nil)
		}
		if in.Action == "continue" && r.Kind == "continuation" {
			return conflict("This task is already available for continuation.", nil)
		}
	case "cancel":
	default:
		return invalid("Unknown decision.", nil)
	}
	if (in.Action == "accept" || in.Action == "continue") && t.WorkStatus.Reason == "blocked" {
		return conflict("Resolve the blocker before deciding.", nil)
	}
	if in.Action != "accept" || t.Kind != bugKind {
		if in.Resolution != "" || in.DuplicateOf != nil || in.ResolutionNotes != "" {
			return invalid("Resolution fields only apply to bug acceptance.", nil)
		}
	}
	if err := closeWorkRequestTx(ctx, tx, t, r.ID, actor, in.Action, in.Reason); err != nil {
		return err
	}
	var err error
	switch in.Action {
	case "accept":
		if t.Kind == bugKind {
			note := strings.TrimSpace(in.ResolutionNotes)
			if note == "" {
				note = in.Reason
			}
			_, err = s.ResolveBug(ctx, t.ID, ResolveBugInput{Resolution: in.Resolution, DuplicateOf: in.DuplicateOf, DuplicateOfSet: in.DuplicateOf != nil, Note: note}, t.Version, actor)
		} else {
			_, err = s.CompleteTaskWithComment(ctx, t.ID, actor, t.Version, in.Reason)
		}
	case "changes":
		_, err = s.BlockTaskWithReason(ctx, t.ID, actor, t.Version, in.Reason)
	case "ready", "backlog":
		dest, e := s.StateColumn(ctx, t.ProjectID, in.Action)
		if e != nil {
			return e
		}
		_, err = s.MoveTask(ctx, t.ID, TaskMoveInput{Source: "review", DestinationColumnID: dest.ID, ExpectedSourceColumnID: t.ColumnID, Reason: in.Reason}, t.Version, actor)
	default:
		_, err = tx.ExecContext(ctx, `UPDATE tasks SET version=version+1,updated_at=? WHERE id=? AND version=?`, now(), t.ID, t.Version)
		if err == nil {
			label := map[string]string{"answer": "Answer", "cancel": "Request cancelled", "continue": "Continuation requested"}[in.Action]
			_, err = s.CreateComment(ctx, t.ID, actor, label+" — "+in.Reason)
		}
	}
	if err != nil {
		return err
	}
	if err = recordWorkDecisionTx(ctx, tx, t, r.ID, actor, r.OriginatorID, in.Action); err != nil {
		return err
	}
	if in.Action == "continue" {
		r.Kind = "continuation"
		r.ReviewerID = ""
		r.SubmittedVersion = t.Version + 1
		if r.NextAction == "" {
			r.NextAction = in.Reason
		}
		if r.FinishCondition == "" {
			r.FinishCondition = t.FinishCondition
		}
		return openWorkRequestTx(ctx, tx, t, actor, r)
	}
	return nil
}

func (s *Store) recoverWork(ctx context.Context, t Task, actor string, in WorkReviewInput) error {
	if t.ClaimedBy == nil || in.ClaimGeneration == "" || in.ClaimGeneration != t.WorkStatus.ClaimGeneration {
		return conflict("The claim changed. Refresh before intervening.", nil)
	}
	if in.Action != "recover" && (t.WorkStatus.Reason != "legacy_handoff" || t.WorkStatus.Request != nil || t.AgentWork == nil || t.AgentWork.ActorID != *t.ClaimedBy) {
		return conflict("Only a held legacy handoff can be converted.", nil)
	}
	tx := s.sql()
	change, err := tx.ExecContext(ctx, `UPDATE tasks SET claimed_by=NULL,claim_expires_at=NULL,version=version+1,updated_at=?
  WHERE id=? AND version=? AND claimed_by=? AND julianday(claim_expires_at)>julianday('now')
  AND EXISTS(SELECT 1 FROM work_claim_deadlines WHERE task_id=tasks.id AND generation=?)`, now(), t.ID, t.Version, *t.ClaimedBy, in.ClaimGeneration)
	if err != nil {
		return err
	}
	if n, _ := change.RowsAffected(); n != 1 {
		return conflict("Claim no longer current.", nil)
	}
	if _, err = s.CreateComment(ctx, t.ID, actor, "Administrator released the claim — "+in.Reason); err != nil {
		return err
	}
	// The public claim generation identifies the intervention, independently
	// of any open question. Resolve it immediately so it never enters a queue.
	timestamp := now()
	if _, err = tx.ExecContext(ctx, `INSERT INTO work_requests
		(id,task_id,project_id,kind,originator_id,submitted_version,history_id,summary,next_action,finish_condition,
		 created_at,updated_at,resolved_at,responder_id,responder_name,resolution,reason)
		VALUES(?,?,?,'intervention',?,?,(SELECT id FROM task_agent_work_history WHERE task_id=? AND actor_id=?
		 ORDER BY progress_event_cursor DESC LIMIT 1),'','','',?,?,?,?,(SELECT name FROM actors WHERE id=?),?,?)`,
		in.ClaimGeneration, t.ID, t.ProjectID, *t.ClaimedBy, t.Version, t.ID, *t.ClaimedBy,
		timestamp, timestamp, timestamp, actor, actor, in.Action, in.Reason); err != nil {
		return err
	}
	if err = recordWorkDecisionTx(ctx, tx, t, in.ClaimGeneration, actor, *t.ClaimedBy, in.Action); err != nil {
		return err
	}
	if in.Action == "recover" {
		return nil
	}
	var history string
	err = tx.QueryRowContext(ctx, `SELECT id FROM task_agent_work_history WHERE task_id=? AND actor_id=? AND state='handoff' ORDER BY progress_event_cursor DESC LIMIT 1`, t.ID, *t.ClaimedBy).Scan(&history)
	if err != nil && !errors.Is(err, sql.ErrNoRows) {
		return err
	}
	next := t.AgentWork.NextAction
	if next == "" {
		next = t.NextAction
	}
	if next == "" {
		next = in.Reason
	}
	return openWorkRequestTx(ctx, tx, t, actor, WorkRequest{Kind: strings.TrimPrefix(in.Action, "convert_"), OriginatorID: *t.ClaimedBy,
		Summary: t.AgentWork.Summary, HistoryID: history, NextAction: next, FinishCondition: t.FinishCondition, SubmittedVersion: t.Version + 1})
}
