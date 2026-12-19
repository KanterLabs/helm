package store

import (
	"context"
	"database/sql"
	"errors"
	"strings"
	"unicode/utf8"
)

// Route from the same snapshot as the change. The preference and access
// checks happen before LIMIT so a revoked watcher cannot consume a slot.
func notifyWorkTx(ctx context.Context, tx dependencySQL, project, task, actor, direct, event, occurrence, action string) (int, bool, error) {
	rows, err := tx.QueryContext(ctx, `WITH audience(id,priority) AS (
 SELECT ?,0 UNION ALL SELECT assignee_id,1 FROM tasks WHERE id=?
 UNION ALL SELECT actor_id,2 FROM watches WHERE project_id=? AND (task_id IS NULL OR task_id=?))
 SELECT a.id FROM audience u JOIN actors a ON a.id=u.id
 LEFT JOIN notification_preferences pref ON pref.actor_id=a.id
 WHERE a.id<>? AND a.disabled_at IS NULL AND coalesce(pref.work_requests,1)=1 AND (
  (a.kind='human' AND EXISTS (SELECT 1 FROM workspace_memberships wm WHERE wm.actor_id=a.id AND
   (wm.role IN ('owner','admin') OR EXISTS (SELECT 1 FROM project_memberships pm WHERE pm.actor_id=a.id AND pm.project_id=?))))
  OR (a.kind='agent' AND (NOT EXISTS(SELECT 1 FROM actor_projects WHERE actor_id=a.id)
   OR EXISTS (SELECT 1 FROM actor_projects WHERE actor_id=a.id AND project_id=?))))
 GROUP BY a.id ORDER BY min(u.priority),a.id LIMIT ?`, direct, task, project, task, actor, project, project, MaxNotificationFanout+1)
	if err != nil {
		return 0, false, err
	}
	var recipients []string
	for rows.Next() {
		var id string
		if err = rows.Scan(&id); err != nil {
			rows.Close()
			return 0, false, err
		}
		recipients = append(recipients, id)
	}
	rows.Close()
	if err = rows.Err(); err != nil {
		return 0, false, err
	}
	limited := len(recipients) > MaxNotificationFanout
	if limited {
		recipients = recipients[:MaxNotificationFanout]
	}
	title := map[string]string{"waiting": "A question needs an answer", "review": "Review requested", "continuation": "Work ready to resume", "answer": "Question answered", "changes": "Changes requested", "accept": "Review accepted", "expired": "Work claim expired", "recover": "Work claim released", "continue": "Continuation requested"}[action]
	if title == "" {
		title = "Work request updated"
	}
	var key string
	if err = tx.QueryRowContext(ctx, `SELECT p.key||'-'||t.number FROM tasks t JOIN projects p ON p.id=t.project_id WHERE t.id=?`, task).Scan(&key); err != nil {
		return 0, false, err
	}
	payload := map[string]any{"request_id": occurrence, "action": action}
	timestamp := now()
	for _, recipient := range recipients {
		if err = insertNotificationTx(ctx, tx, recipient, actor, event, project, task, title, key+" · "+title, event+":"+occurrence, payload, timestamp); err != nil {
			return 0, false, err
		}
	}
	return len(recipients), limited, nil
}

func openWorkRequestTx(ctx context.Context, tx dependencySQL, t Task, actor string, r WorkRequest) error {
	if r.ReviewerID != "" {
		eligible, err := notificationActorEligibleTx(ctx, tx, r.ReviewerID, t.ProjectID)
		if err != nil {
			return err
		}
		var human bool
		if err = tx.QueryRowContext(ctx, `SELECT EXISTS(SELECT 1 FROM actors WHERE id=? AND kind='human')`, r.ReviewerID).Scan(&human); err != nil {
			return err
		}
		if !eligible || !human || r.ReviewerID == actor {
			r.ReviewerID = ""
		}
	}
	timestamp := now()
	r.ID = newID()
	_, err := tx.ExecContext(ctx, `INSERT INTO work_requests(id,task_id,project_id,kind,originator_id,reviewer_id,submitted_version,
 history_id,summary,next_action,finish_condition,created_at,updated_at)
 VALUES(?,?,?,?,?,nullif(?,''),?,nullif(?,''),?,?,?,?,?)`, r.ID, t.ID, t.ProjectID, r.Kind, r.OriginatorID, r.ReviewerID, r.SubmittedVersion, r.HistoryID, r.Summary, r.NextAction, r.FinishCondition, timestamp, timestamp)
	if err != nil {
		return err
	}
	cursor, err := insertEvent(ctx, tx, "work.requested", actor, t.ProjectID, t.ID, map[string]any{"request_id": r.ID, "kind": r.Kind, "version": r.SubmittedVersion})
	if err != nil {
		return err
	}
	count, limited, err := notifyWorkTx(ctx, tx, t.ProjectID, t.ID, actor, r.ReviewerID, "work.requested", r.ID, r.Kind)
	if err != nil {
		return err
	}
	_, err = tx.ExecContext(ctx, `UPDATE work_requests SET recipient_count=?,fanout_limited=?,event_cursor=? WHERE id=?`, count, limited, cursor, r.ID)
	return err
}

// Resolve before invoking the normal lifecycle method, inside the same outer
// transaction. A rejected checklist, dependency or placement rolls this back.
func closeWorkRequestTx(ctx context.Context, tx dependencySQL, t Task, id, actor, action, reason string) error {
	result, err := tx.ExecContext(ctx, `UPDATE work_requests SET resolved_at=?,responder_id=?,responder_name=(SELECT name FROM actors WHERE id=?),
 resolution=?,reason=? WHERE id=? AND task_id=? AND resolved_at IS NULL`, now(), actor, actor, action, reason, id, t.ID)
	if err != nil {
		return err
	}
	n, err := result.RowsAffected()
	if err != nil {
		return err
	}
	if n != 1 {
		return conflict("This request has already been decided. Refresh the task.", nil)
	}
	return nil
}

func recordWorkDecisionTx(ctx context.Context, tx dependencySQL, t Task, id, actor, originator, action string) error {
	cursor, err := insertEvent(ctx, tx, "work.decided", actor, t.ProjectID, t.ID, map[string]any{"request_id": id, "action": action, "version": t.Version + 1})
	if err != nil {
		return err
	}
	if _, err = tx.ExecContext(ctx, `UPDATE work_requests SET decision_cursor=? WHERE id=? AND task_id=?`, cursor, id, t.ID); err != nil {
		return err
	}
	_, _, err = notifyWorkTx(ctx, tx, t.ProjectID, t.ID, actor, originator, "work.decided", id, action)
	return err
}

func prepareTransferTx(ctx context.Context, tx dependencySQL, t Task, actor string, in *AgentWorkInput) error {
	if in.Intent == "" {
		return nil
	}
	if !AgentWorkflowEnabled(ctx) {
		return conflict("New handoffs are disabled. Your claim is unchanged.", nil)
	}
	if in.State != "handoff" || (in.Intent != "review" && in.Intent != "continuation") {
		return invalid("handoff requires review or continuation intent", nil)
	}
	var next, finish string
	err := tx.QueryRowContext(ctx, `SELECT next_action,finish_condition FROM task_agent_admissions WHERE task_id=? AND actor_id=? AND ended_at IS NULL`, t.ID, actor).Scan(&next, &finish)
	if err != nil && !errors.Is(err, sql.ErrNoRows) {
		return err
	}
	if in.NextAction == "" {
		in.NextAction = next
	}
	in.FinishCondition = strings.TrimSpace(in.FinishCondition)
	if in.FinishCondition == "" {
		in.FinishCondition = finish
	}
	if in.NextAction == "" || in.FinishCondition == "" || utf8.RuneCountInString(in.FinishCondition) > 1000 {
		return invalid("Provide next_action and finish_condition or use a current admission.", nil)
	}
	_, err = tx.ExecContext(ctx, `UPDATE task_agent_admissions SET finish_condition=? WHERE task_id=? AND ended_at IS NULL`, in.FinishCondition, t.ID)
	return err
}

func publishWorkRequestTx(ctx context.Context, tx dependencySQL, t Task, actor, history string, in AgentWorkInput) error {
	var id, kind string
	err := tx.QueryRowContext(ctx, `SELECT id,kind FROM work_requests WHERE task_id=? AND resolved_at IS NULL`, t.ID).Scan(&id, &kind)
	if err != nil && !errors.Is(err, sql.ErrNoRows) {
		return err
	}
	if id != "" {
		if kind != "waiting" {
			return conflict("There is already a pending work request.", nil)
		}
		if in.State == "waiting" {
			_, err = tx.ExecContext(ctx, `UPDATE work_requests SET updated_at=?,history_id=?,summary=?,next_action=?,submitted_version=? WHERE id=?`, now(), history, in.Summary, in.NextAction, t.Version+1, id)
			return err
		}
		if err = closeWorkRequestTx(ctx, tx, t, id, actor, "withdrawn", "Worker resumed or transferred the task."); err != nil {
			return err
		}
		if err = recordWorkDecisionTx(ctx, tx, t, id, actor, actor, "withdrawn"); err != nil {
			return err
		}
	}
	if !AgentWorkflowEnabled(ctx) {
		return nil
	}
	kind = in.Intent
	if in.State == "waiting" {
		kind = "waiting"
	}
	if kind == "" {
		return nil
	}
	if kind != "waiting" {
		result, err := tx.ExecContext(ctx, `UPDATE tasks SET claimed_by=NULL,claim_expires_at=NULL WHERE id=? AND version=? AND claimed_by=? AND julianday(claim_expires_at)>julianday('now')`, t.ID, t.Version+1, actor)
		if err != nil {
			return err
		}
		if n, _ := result.RowsAffected(); n != 1 {
			return forbidden("The current claim ended before handoff.")
		}
	}
	return openWorkRequestTx(ctx, tx, t, actor, WorkRequest{Kind: kind, OriginatorID: actor, ReviewerID: in.ReviewerID, SubmittedVersion: t.Version + 1, HistoryID: history, Summary: in.Summary, NextAction: in.NextAction, FinishCondition: in.FinishCondition})
}
