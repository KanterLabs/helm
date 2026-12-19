package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"strings"
	"time"
)

// Collection reads share the single-task wire format. Fetch each relationship
// once per page. Joining on both IDs also handles a ticket being filed while
// this read is in flight. Never pull children from another project.
type pageRow struct {
	rows *sql.Rows
	id   string
}

func (r *pageRow) Scan(dst ...any) error {
	return r.rows.Scan(append([]any{&r.id}, dst...)...)
}

func (s *Store) enrichTaskPage(ctx context.Context, tasks []Task, at time.Time) error {
	return s.enrichTaskPageProjection(ctx, tasks, at, false)
}

func (s *Store) enrichTaskPageProjection(ctx context.Context, tasks []Task, at time.Time, board bool) error {
	if len(tasks) == 0 {
		return nil
	}
	byID := make(map[string]*Task, len(tasks))
	args := make([]any, 0, len(tasks)*2)
	for i := range tasks {
		t := &tasks[i]
		byID[t.ID] = t
		args = append(args, t.ID, t.ProjectID)
		t.BoardSummary = board
		t.Labels = []Label{}
		t.Checklist = []TaskChecklistItem{}
		t.HierarchySummary = HierarchySummary{StateCounts: map[string]int{"backlog": 0, "ready": 0, "active": 0, "blocked": 0, "completed": 0}}
	}
	prefix := "WITH page(id,pid) AS (VALUES " + strings.TrimSuffix(strings.Repeat("(?,?),", len(tasks)), ",") +
		"), visible AS (SELECT t.* FROM page JOIN tasks t ON t.id=page.id AND t.project_id=page.pid WHERE t.deleted_at IS NULL) "
	tx, release, err := s.readSnapshot(ctx)
	if err != nil {
		return err
	}
	defer release()
	read := func(query string, handle func(*pageRow) error, extra ...any) error {
		rows, err := tx.QueryContext(ctx, prefix+query, append(args, extra...)...)
		if err != nil {
			return err
		}
		defer rows.Close()
		for rows.Next() {
			if err := handle(&pageRow{rows: rows}); err != nil {
				return err
			}
		}
		return rows.Err()
	}
	seen := 0
	parents := map[string][]*TaskHierarchyReference{}
	// Reuse the visible-page, column and assignee joins. Apply the status once
	// progress and prerequisites have been read from this same snapshot.
	work := make(map[string]*workProjectionRow, len(tasks))
	err = read(`SELECT t.id,p.key,p.checklist_completion_policy,COALESCE(a.next_action,''),COALESCE(a.finish_condition,''),
 (SELECT count(*) FROM comments cm WHERE cm.task_id=t.id AND cm.deleted_at IS NULL),
 tk.origin,tk.created_at,
 COALESCE(owner.name,''),COALESCE(claimant.name,''),COALESCE(reporter.name,''),`+workProjection+`
 FROM visible t JOIN projects p ON p.id=t.project_id JOIN columns c ON c.id=t.column_id
 LEFT JOIN actors owner ON owner.id=t.assignee_id LEFT JOIN actors claimant ON claimant.id=t.claimed_by
 LEFT JOIN task_agent_work pulse ON pulse.task_id=t.id LEFT JOIN actors reporter ON reporter.id=pulse.actor_id
 LEFT JOIN task_agent_admissions a ON a.task_id=t.id LEFT JOIN tickets tk ON tk.task_id=t.id`+workJoins, func(r *pageRow) error {
		var key, policy, next, finish string
		var owner, claimant, reporter string
		var origin, created sql.NullString
		var count int
		var projection workProjectionRow
		if err := projection.scan(r, &key, &policy, &next, &finish, &count, &origin, &created, &owner, &claimant, &reporter); err != nil {
			return err
		}
		work[r.id] = &projection
		t := byID[r.id]
		seen++
		t.AssigneeName, t.ClaimName, t.AgentName = owner, claimant, reporter
		t.Key = fmt.Sprintf("%s-%d", key, t.Number)
		t.NextAction, t.FinishCondition, t.CommentCount = next, finish, count
		if policy != "require" {
			policy = "warn"
		}
		t.ChecklistSummary.CompletionPolicy = policy
		if origin.Valid {
			t.Ticket = &TicketMembership{Origin: origin.String, CreatedAt: created.String, Status: ticketStatusForState(projection.state)}
		}
		return nil
	}, at.UTC().Format(time.RFC3339Nano))
	if err != nil {
		return err
	}
	if seen != len(tasks) {
		return conflict("task collection changed during read", map[string]any{"restart": true})
	}
	if err = read(`SELECT t.id,l.id,l.project_id,l.name,l.color,l.created_at,l.updated_at FROM visible t JOIN task_labels tl ON tl.task_id=t.id JOIN labels l ON l.id=tl.label_id AND l.project_id=t.project_id ORDER BY t.id,lower(l.name),l.id`, func(r *pageRow) error {
		l, err := labelFromRow(r)
		if err == nil {
			t := byID[r.id]
			t.Labels = append(t.Labels, l)
		}
		return err
	}); err != nil {
		return err
	}
	if board {
		if err = read(`SELECT task_id,count(*),sum(completed) FROM task_checklist_items WHERE task_id IN (SELECT id FROM visible) GROUP BY task_id`, func(r *pageRow) error {
			var total, done int
			if err := r.Scan(&total, &done); err != nil {
				return err
			}
			byID[r.id].ChecklistSummary.Total = total
			byID[r.id].ChecklistSummary.Completed = done
			return nil
		}); err != nil {
			return err
		}
	} else if err = read(`SELECT task_id,`+checklistItemColumns+` FROM task_checklist_items WHERE task_id IN(SELECT id FROM visible) ORDER BY task_id,position,id`, func(r *pageRow) error {
		item, err := checklistItemFromRow(r)
		if err != nil {
			return err
		}
		t := byID[r.id]
		t.Checklist = append(t.Checklist, item)
		t.ChecklistSummary.Total++
		if item.Completed {
			t.ChecklistSummary.Completed++
		}
		return nil
	}); err != nil {
		return err
	}
	for i := range tasks {
		t := &tasks[i]
		c := &t.ChecklistSummary
		c.Open = c.Total - c.Completed
		if c.Total > 0 {
			c.Percent = float64(c.Completed) * 100 / float64(c.Total)
		}
		c.Warning = t.CompletedAt != nil && c.Open > 0 && c.CompletionPolicy == "warn"
	}
	bugFields := "actual_behavior,expected_behavior,reproduction_steps,environment,affected_version"
	if board {
		bugFields = "substr(actual_behavior,1,160),'','','',''"
	}
	if err = read(`SELECT task_id,reporter_id,severity,`+bugFields+`,resolution,resolved_by,resolved_at,duplicate_of FROM bug_details WHERE task_id IN (SELECT id FROM visible WHERE kind='bug')`, func(r *pageRow) error {
		v, err := bugFromRow(r)
		if err == nil {
			byID[r.id].Bug = &v
		}
		return err
	}); err != nil {
		return err
	}
	if !board {
		if err = read(`SELECT t.id,ac.integration,ac.alert_type,ac.resource_name,ac.resource_id,ac.evidence,ac.occurrence_count,ac.first_received_at,ac.last_received_at,prev.id,pp.key || '-' || prev.number
 FROM visible t JOIN alert_conditions ac ON ac.task_id=t.id
 LEFT JOIN alert_conditions original ON original.id=ac.previous_condition_id
 LEFT JOIN tasks prev ON prev.id=original.task_id AND prev.deleted_at IS NULL
 LEFT JOIN projects pp ON pp.id=prev.project_id`, func(r *pageRow) error {
			var a AlertSource
			var raw string
			if err := r.Scan(&a.Integration, &a.AlertType, &a.ResourceName, &a.ResourceID, &raw, &a.OccurrenceCount, &a.FirstReceivedAt, &a.LastReceivedAt, &a.PreviousTaskID, &a.PreviousTaskKey); err != nil {
				return err
			}
			if err := json.Unmarshal([]byte(raw), &a.Evidence); err != nil {
				return err
			}
			byID[r.id].AlertSource = &a
			return nil
		}); err != nil {
			return err
		}
	}
	if err = read(`SELECT v.id,p.id,p.number,pr.key || '-' || p.number,p.project_id,p.title,p.kind,p.column_id,c.semantic_state,p.version,p.parent_task_id,p.completed_at
 FROM visible v JOIN tasks p ON p.id=v.parent_task_id AND p.project_id=v.project_id AND p.deleted_at IS NULL
 JOIN columns c ON c.id=p.column_id JOIN projects pr ON pr.id=p.project_id`, func(r *pageRow) error {
		var p TaskHierarchyReference
		if err := r.Scan(&p.ID, &p.Number, &p.Key, &p.ProjectID, &p.Title, &p.Kind, &p.ColumnID, &p.SemanticState, &p.Version, &p.ParentID, &p.CompletedAt); err != nil {
			return err
		}
		p.State = p.SemanticState
		t := byID[r.id]
		t.Parent = &p
		t.ParentID = t.ParentTaskID
		parents[p.ID] = append(parents[p.ID], &p)
		return nil
	}); err != nil {
		return err
	}
	cutoff := agentWorkStaleCutoff(at)
	if err = read(`SELECT aw.task_id,aw.operation_id,aw.actor_id,aw.state,aw.phase,aw.summary,aw.next_action,aw.checkpoint_refs,aw.checkpoint_completed,aw.checkpoint_total,aw.started_at,aw.updated_at,
 julianday(aw.updated_at)<=julianday(?),t.completed_at IS NOT NULL FROM task_agent_work aw JOIN tasks t ON t.id=aw.task_id
 WHERE aw.task_id IN (SELECT id FROM visible UNION SELECT p.id FROM visible v JOIN tasks p ON p.id=v.parent_task_id AND p.project_id=v.project_id AND p.deleted_at IS NULL)`, func(r *pageRow) error {
		w, err := scanAgentWork(r)
		if err != nil {
			return err
		}
		if t := byID[r.id]; t != nil {
			t.AgentWork = &w
		}
		for _, p := range parents[r.id] {
			p.AgentWork = &w
		}
		return nil
	}, cutoff); err != nil {
		return err
	}
	if err = read(`SELECT v.id,c.semantic_state,count(*),
 SUM(c.semantic_state='blocked' OR EXISTS (SELECT 1 FROM task_dependencies d JOIN tasks pre ON pre.id=d.prerequisite_task_id
 JOIN columns pc ON pc.id=pre.column_id WHERE d.task_id=ch.id AND pre.project_id=ch.project_id AND pre.deleted_at IS NULL
 AND (pre.completed_at IS NULL OR pc.semantic_state<>'completed'))),
 SUM(ch.completed_at IS NULL AND aw.task_id IS NOT NULL),
 SUM(CASE WHEN ch.completed_at IS NULL AND `+actionablePulseSQL+` THEN 1 ELSE 0 END),
 SUM(CASE WHEN ch.completed_at IS NULL AND julianday(aw.updated_at)<=julianday(?) THEN 1 ELSE 0 END)
 FROM visible v JOIN tasks ch ON ch.parent_task_id=v.id AND ch.project_id=v.project_id AND ch.deleted_at IS NULL
 JOIN columns c ON c.id=ch.column_id LEFT JOIN task_agent_work aw ON aw.task_id=ch.id GROUP BY v.id,c.semantic_state`, func(r *pageRow) error {
		var state string
		var n, b, live, action, stale int
		if err := r.Scan(&state, &n, &b, &live, &action, &stale); err != nil {
			return err
		}
		h := &byID[r.id].HierarchySummary
		h.ChildCount += n
		h.StateCounts[state] = n
		h.BlockedChildCount += b
		h.LiveAgentWorkCount += live
		h.ActionNeededCount += action
		h.StaleAgentWorkCount += stale
		h.CompletedChildCount = h.StateCounts["completed"]
		h.CompletionPercent = float64(h.CompletedChildCount) * 100 / float64(h.ChildCount)
		return nil
	}, cutoff, cutoff); err != nil {
		return err
	}
	for i := range tasks {
		if tasks[i].Parent == nil {
			tasks[i].ParentID = nil
		}
		if err := work[tasks[i].ID].apply(ctx, &tasks[i], at); err != nil {
			return err
		}
	}
	return nil
}
