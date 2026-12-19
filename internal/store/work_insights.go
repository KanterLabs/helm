package store

import (
	"context"
	"time"
)

// Insights are independent reads. Bound result sizes and always scope before
// grouping so even counts and edges respect the caller's visible projects.
type ProjectHealth struct {
	ProjectID   string `json:"project_id"`
	Active      int    `json:"active"`
	Limit       int    `json:"limit"`
	Free        int    `json:"free_slots"`
	ExitsNeeded int    `json:"exits_needed"`
	Awaiting    int    `json:"awaiting_decision"`
	Missing     int    `json:"missing_claims"`
	Unowned     int    `json:"unowned"`
	Expired     int    `json:"expired"`
	Blocked     int    `json:"blocked"`
	Quiet       int    `json:"quiet"`
	Unknown     int    `json:"unknown"`
	Overdue     int    `json:"overdue"`
}

func (s *Store) ProjectHealth(ctx context.Context, ids []string) ([]ProjectHealth, error) {
	scope, args := visibleWorkProjects(ids)
	now := time.Now().UTC()
	args = append([]any{now.AddDate(0, 0, -14).Format(time.RFC3339Nano), TaskActivityClassificationVersion}, args...)
	rows, err := s.sql().QueryContext(ctx, `WITH open AS (
 SELECT t.project_id,t.id,c.semantic_state='active' AS active,
 t.claimed_by IS NULL AS missing, `+admissionAwaitingDecision+` AS awaiting,
 c.semantic_state='blocked' OR EXISTS(SELECT 1 FROM task_dependencies d JOIN tasks pre ON pre.id=d.prerequisite_task_id
 JOIN columns pc ON pc.id=pre.column_id WHERE d.task_id=t.id AND pre.project_id=t.project_id AND pre.deleted_at IS NULL AND (pre.completed_at IS NULL OR pc.semantic_state<>'completed')) AS blocked,
 t.assignee_id IS NULL AND (t.claimed_by IS NULL OR coalesce(julianday(t.claim_expires_at),0)<=julianday('now')) AS unowned,
 t.claimed_by IS NOT NULL AND julianday(t.claim_expires_at)<=julianday('now') AS expired,
 julianday(t.due_at)<julianday('now') AS overdue,
 CASE WHEN sig.status IN ('known','bounded') AND julianday(sig.not_after)<=julianday(?) THEN 1
 WHEN sig.status='known' AND sig.not_after IS NOT NULL THEN 0 ELSE -1 END AS quiet
 FROM tasks t JOIN columns c ON c.id=t.column_id AND c.archived_at IS NULL
 LEFT JOIN task_activity_signal sig ON sig.task_id=t.id AND sig.classification_version=?
 AND NOT EXISTS(SELECT 1 FROM events e WHERE e.task_id=t.id AND e.cursor>coalesce((SELECT event_cursor FROM task_activity_signal_projection WHERE id=1),0))
 WHERE t.project_id IN (`+scope+`) AND t.deleted_at IS NULL AND (t.completed_at IS NULL OR c.semantic_state='active'))
 SELECT project_id,(SELECT active_task_limit FROM projects WHERE projects.id=open.project_id),
 sum(active AND missing),sum(active AND awaiting),sum(active),sum(active AND unowned),coalesce(sum(active AND expired),0),sum(blocked),sum(quiet=1),sum(quiet=-1),coalesce(sum(overdue),0)
 FROM open GROUP BY project_id ORDER BY sum(blocked) DESC,sum(active AND unowned) DESC,project_id`, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	result := []ProjectHealth{}
	for rows.Next() {
		var h ProjectHealth
		if err := rows.Scan(&h.ProjectID, &h.Limit, &h.Missing, &h.Awaiting, &h.Active, &h.Unowned, &h.Expired, &h.Blocked, &h.Quiet, &h.Unknown, &h.Overdue); err != nil {
			return nil, err
		}
		h.ExitsNeeded = max(0, h.Active-h.Limit+1)
		h.Free = max(0, h.Limit-h.Active)
		result = append(result, h)
	}
	return result, rows.Err()
}

type TaskPointer struct {
	ID    string `json:"id"`
	Key   string `json:"key"`
	Title string `json:"title"`
}
type DependencyEdge struct {
	From      TaskPointer `json:"from"`
	To        TaskPointer `json:"to"`
	Remaining int         `json:"remaining"`
	Unlocks   int         `json:"unlocks"`
}

func (s *Store) WorkDependencies(ctx context.Context, ids []string) ([]DependencyEdge, error) {
	scope, args := visibleWorkProjects(ids)
	rows, err := s.sql().QueryContext(ctx, `WITH edges AS (
 SELECT a.id AS src,p.key||'-'||a.number AS sk,a.title AS st,b.id AS dst,p.key||'-'||b.number AS dk,b.title AS dt,
 COUNT(*) OVER(PARTITION BY b.id) AS remaining
 FROM task_dependencies d JOIN tasks a ON a.id=d.prerequisite_task_id JOIN tasks b ON b.id=d.task_id AND b.project_id=a.project_id
 JOIN projects p ON p.id=a.project_id JOIN columns c ON c.id=a.column_id JOIN columns target ON target.id=b.column_id
 WHERE a.project_id IN (`+scope+`) AND a.deleted_at IS NULL AND b.deleted_at IS NULL AND (a.completed_at IS NULL OR c.semantic_state<>'completed')
 AND b.completed_at IS NULL AND target.semantic_state<>'completed')
 SELECT *,SUM(remaining=1) OVER(PARTITION BY src) AS unlocks FROM edges ORDER BY unlocks DESC,sk,remaining,dk LIMIT 501`, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	result := []DependencyEdge{}
	for rows.Next() {
		var e DependencyEdge
		if err := rows.Scan(&e.From.ID, &e.From.Key, &e.From.Title, &e.To.ID, &e.To.Key, &e.To.Title, &e.Remaining, &e.Unlocks); err != nil {
			return nil, err
		}
		result = append(result, e)
	}
	return result, rows.Err()
}

type WorkChange struct {
	TaskPointer
	Cursor int64  `json:"cursor"`
	Kind   string `json:"kind"`
	Time   string `json:"time"`
}

func (s *Store) WorkChanges(ctx context.Context, ids []string, after int64) ([]WorkChange, error) {
	scope, args := visibleWorkProjects(ids)
	args = append(args, after)
	rows, err := s.sql().QueryContext(ctx, `WITH recent AS (
 SELECT t.id,p.key||'-'||t.number AS key,t.title,e.cursor,e.type,e.created_at,
 row_number() OVER(PARTITION BY t.id ORDER BY e.cursor DESC) AS latest
 FROM events e JOIN tasks t ON t.id=e.task_id AND e.project_id=t.project_id AND t.deleted_at IS NULL JOIN projects p ON p.id=t.project_id
 WHERE e.project_id IN (`+scope+`) AND e.cursor>? AND e.type IN
 ('work.requested','work.decided','work.expired','task.created','bug.created','task.completed','bug.resolved','bug.reopened','task.reopened','task.blocked','task.moved','task.progressed','bug.triaged','task.assigned','bug.updated','task.checklist_item_added','task.checklist_item_removed','task.checklist_item_updated','task.checklist_reordered','task.dependency_added','task.dependency_removed','task.updated','comment.created')
 AND (e.type<>'task.updated' OR coalesce(json_array_length(e.payload,'$.changed_fields'),1)>0 OR json_extract(e.payload,'$.assignment_changed')=1)
 AND (e.type<>'comment.created' OR EXISTS(SELECT 1 FROM comments cm JOIN actors ca ON ca.id=cm.actor_id WHERE cm.task_id=t.id AND cm.id=json_extract(e.payload,'$.comment_id') AND cm.deleted_at IS NULL AND ca.kind='human')))
 SELECT id,key,title,cursor,type,created_at FROM recent WHERE latest=1 ORDER BY cursor DESC LIMIT 101`, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []WorkChange{}
	for rows.Next() {
		var c WorkChange
		if err := rows.Scan(&c.ID, &c.Key, &c.Title, &c.Cursor, &c.Kind, &c.Time); err != nil {
			return nil, err
		}
		out = append(out, c)
	}
	return out, rows.Err()
}

type AgentHistory struct {
	RecordedAcceptances int    `json:"recorded_acceptances"`
	Name                string `json:"name"`
	Finished            int    `json:"finished"`
	Handoffs            int    `json:"handoffs"`
	Accepted            int    `json:"accepted"`
	Rework              int    `json:"rework"`
	WaitSeconds         int64  `json:"wait_seconds"`
}

// Evaluate transitions, never heartbeats. A handoff ends with the next
// distinct state or a recorded completion. Waiting time counts only closed
// intervals. Attribute a completion to the actor who actually recorded it.
func (s *Store) WorkHistory(ctx context.Context, ids []string) ([]AgentHistory, error) {
	scope, args := visibleWorkProjects(ids)
	rows, err := s.sql().QueryContext(ctx, `WITH raw AS (
 SELECT e.task_id,e.cursor,e.actor_id,e.created_at,
 CASE WHEN e.type='task.progressed' THEN json_extract(e.payload,'$.state')
 WHEN e.type IN ('task.completed','bug.resolved') THEN 'done' ELSE 'returned' END AS state
 FROM events e JOIN tasks t ON t.id=e.task_id AND t.project_id=e.project_id AND t.deleted_at IS NULL
 WHERE e.project_id IN (`+scope+`) AND julianday(e.created_at)>=julianday('now','-30 days')
 AND (e.type IN ('task.progressed','task.completed','bug.resolved','task.blocked','task.reopened','bug.reopened')
      OR (e.type='task.moved' AND json_extract(e.payload,'$.to_column_state') IN ('backlog','ready')))),
 steps AS (SELECT *,LAG(state) OVER w AS prev,LAG(actor_id) OVER w AS previous_actor FROM raw WINDOW w AS (PARTITION BY task_id ORDER BY cursor)),
 transitions AS (SELECT *,LEAD(state) OVER w AS next,LEAD(created_at) OVER w AS until_at FROM steps
 WHERE prev IS NULL OR state<>prev OR previous_actor IS NOT actor_id WINDOW w AS (PARTITION BY task_id ORDER BY cursor))
 SELECT a.name, COALESCE(SUM(state='done'),0),COALESCE(SUM(state='handoff'),0),COALESCE(SUM(state='handoff' AND next='done'),0),
 COALESCE(SUM(state='handoff' AND next IN ('working','returned')),0),
 CAST(SUM(CASE WHEN state='waiting' AND until_at IS NOT NULL THEN MAX(0,ROUND((julianday(until_at)-julianday(x.created_at))*86400)) ELSE 0 END) AS INTEGER)
 ,(SELECT count(*) FROM work_requests w JOIN tasks t ON t.id=w.task_id AND t.project_id=w.project_id AND t.deleted_at IS NULL
  WHERE w.project_id IN (`+scope+`) AND w.originator_id=a.id AND w.resolution='accept' AND julianday(w.resolved_at)>=julianday('now','-30 days'))
 FROM transitions x JOIN actors a ON a.id=x.actor_id AND a.kind='agent'
 GROUP BY a.id ORDER BY SUM(state='handoff') DESC,a.name,a.id LIMIT 201`, append(args, args...)...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	result := []AgentHistory{}
	for rows.Next() {
		var a AgentHistory
		if err := rows.Scan(&a.Name, &a.Finished, &a.Handoffs, &a.Accepted, &a.Rework, &a.WaitSeconds, &a.RecordedAcceptances); err != nil {
			return nil, err
		}
		result = append(result, a)
	}
	return result, rows.Err()
}

// Return a change indication only, never event payloads or a global high-water
// mark to a reader with a project ceiling.
func (s *Store) WorkChanged(ctx context.Context, ids []string, after int64) (bool, error) {
	scope, args := visibleWorkProjects(ids)
	args = append([]any{after}, args...)
	var found bool
	err := s.sql().QueryRowContext(ctx, `SELECT EXISTS(SELECT 1 FROM events WHERE cursor>? AND project_id IN (`+scope+`))`, args...).Scan(&found)
	return found, err
}
