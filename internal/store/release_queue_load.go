package store

import (
	"context"
	"database/sql"
	"time"
)

type releaseQueueTask struct {
	Task           Task
	SemanticState  string
	ColumnPosition int
	Archived       bool
	Capture        bool
	UnlocksUrgent  bool
	Depth          int
}

func queueTaskFromRow(scanner interface{ Scan(...any) error }) (releaseQueueTask, error) {
	var result releaseQueueTask
	var assignee, claimed, claimExpiry, due, completed, parent, release sql.NullString
	if err := scanner.Scan(&result.Task.ID, &result.Task.Number, &result.Task.ProjectID, &result.Task.Kind, &result.Task.ColumnID, &result.Task.Title, &result.Task.Description, &result.Task.Priority, &result.Task.Position, &assignee, &claimed, &claimExpiry, &due, &result.Task.Version, &completed, &result.Task.CreatedAt, &result.Task.UpdatedAt, &parent, &release, &result.SemanticState, &result.ColumnPosition, &result.Archived, &result.Capture, &result.UnlocksUrgent); err != nil {
		return releaseQueueTask{}, err
	}
	result.Task.Assignee = nullableString(assignee)
	result.Task.ClaimedBy = nullableString(claimed)
	result.Task.ClaimExpiresAt = nullableString(claimExpiry)
	result.Task.DueAt = nullableString(due)
	result.Task.CompletedAt = nullableString(completed)
	result.Task.ParentTaskID = nullableString(parent)
	result.Task.ParentID = result.Task.ParentTaskID
	result.Task.ReleaseID = nullableString(release)
	return result, nil
}

func (s *Store) loadReleaseQueueTasks(ctx context.Context, releaseID, projectID string) ([]releaseQueueTask, map[string][]string, error) {
	cte := `WITH RECURSIVE required(task_id) AS (
		SELECT id FROM tasks WHERE release_id=? AND project_id=? AND deleted_at IS NULL
		UNION
		SELECT dependency.prerequisite_task_id
		FROM task_dependencies dependency
		JOIN required current ON current.task_id=dependency.task_id
		JOIN tasks dependent ON dependent.id=dependency.task_id AND dependent.project_id=? AND dependent.deleted_at IS NULL
		JOIN tasks prerequisite ON prerequisite.id=dependency.prerequisite_task_id AND prerequisite.project_id=? AND prerequisite.deleted_at IS NULL
	)
	SELECT ` + taskColumns + `, c.semantic_state, c.position,
    (c.archived_at IS NOT NULL OR p.archived_at IS NOT NULL), t.agent_capture_pending, ` + admissionUnlocksUrgent + `
    FROM required
	JOIN tasks t ON t.id=required.task_id AND t.project_id=? AND t.deleted_at IS NULL
	JOIN columns c ON c.id=t.column_id
 JOIN projects p ON p.id=t.project_id
 ORDER BY t.id`
	rows, err := s.sql().QueryContext(ctx, cte, releaseID, projectID, projectID, projectID, projectID)
	if err != nil {
		return nil, nil, err
	}
	defer rows.Close()
	result := make([]releaseQueueTask, 0)
	byID := make(map[string]struct{})
	for rows.Next() {
		if len(result) >= maxReleaseQueueTasks+1 {
			break
		}
		item, scanErr := queueTaskFromRow(rows)
		if scanErr != nil {
			return nil, nil, scanErr
		}
		result = append(result, item)
		byID[item.Task.ID] = struct{}{}
	}
	if err := rows.Err(); err != nil {
		return nil, nil, err
	}
	if len(result) > maxReleaseQueueTasks {
		return nil, nil, invalid("release work queue exceeds the bounded scope", map[string]any{"limit": maxReleaseQueueTasks})
	}

	dependencies := make(map[string][]string, len(result))
	edgeRows, err := s.sql().QueryContext(ctx, `WITH RECURSIVE required(task_id) AS (
		SELECT id FROM tasks WHERE release_id=? AND project_id=? AND deleted_at IS NULL
		UNION
		SELECT dependency.prerequisite_task_id
		FROM task_dependencies dependency
		JOIN required current ON current.task_id=dependency.task_id
		JOIN tasks dependent ON dependent.id=dependency.task_id AND dependent.project_id=? AND dependent.deleted_at IS NULL
		JOIN tasks prerequisite ON prerequisite.id=dependency.prerequisite_task_id AND prerequisite.project_id=? AND prerequisite.deleted_at IS NULL
	)
	SELECT dependency.task_id, dependency.prerequisite_task_id
	FROM task_dependencies dependency JOIN required ON required.task_id=dependency.task_id`, releaseID, projectID, projectID, projectID)
	if err != nil {
		return nil, nil, err
	}
	defer edgeRows.Close()
	for edgeRows.Next() {
		var taskID, prerequisiteID string
		if err := edgeRows.Scan(&taskID, &prerequisiteID); err != nil {
			return nil, nil, err
		}
		if _, ok := byID[taskID]; !ok {
			continue
		}
		if _, ok := byID[prerequisiteID]; !ok {
			continue
		}
		dependencies[taskID] = append(dependencies[taskID], prerequisiteID)
	}
	if err := edgeRows.Err(); err != nil {
		return nil, nil, err
	}
	return result, dependencies, nil
}

func (s *Store) enrichReleaseQueueTasks(ctx context.Context, tasks []releaseQueueTask, readAt time.Time) error {
	plain := make([]Task, len(tasks))
	for i := range tasks {
		plain[i] = tasks[i].Task
		if err := s.enrichTaskAt(ctx, &plain[i], readAt); err != nil {
			return err
		}
		if err := s.populateWorkStatus(ctx, &plain[i], readAt); err != nil {
			return err
		}
	}
	if err := s.populateTaskReleaseReferences(ctx, plain); err != nil {
		return err
	}
	for i := range tasks {
		tasks[i].Task = plain[i]
	}
	return nil
}
