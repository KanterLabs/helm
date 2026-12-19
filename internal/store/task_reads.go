package store

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"strconv"
	"strings"
	"time"
)

func (s *Store) GetTask(ctx context.Context, id string) (Task, error) {
	row := s.sql().QueryRowContext(ctx, `SELECT `+taskColumns+` FROM tasks t WHERE t.id = ? AND t.deleted_at IS NULL`, id)
	task, err := taskFromRow(row)
	if errors.Is(err, sql.ErrNoRows) {
		return Task{}, notFound("task not found")
	}
	if err != nil {
		return Task{}, err
	}
	if err := s.enrichTask(ctx, &task); err != nil {
		return Task{}, err
	}
	if err := s.populateDependencySummary(ctx, &task); err != nil {
		return Task{}, err
	}
	if err := s.populateWorkStatus(ctx, &task, time.Now().UTC()); err != nil {
		return Task{}, err
	}
	if err := s.populateTaskReleaseReference(ctx, &task); err != nil {
		return Task{}, err
	}
	return task, nil
}

// GetTaskForRestore returns the current task snapshot and whether it is soft
// deleted. Restore is intentionally the only caller that can inspect a
// deleted task; normal reads continue to hide deleted work.
func (s *Store) GetTaskForRestore(ctx context.Context, reference string) (Task, bool, error) {
	reference = strings.TrimSpace(reference)
	row := s.sql().QueryRowContext(ctx, `SELECT `+taskColumns+`, t.deleted_at
		FROM tasks t
		JOIN projects p ON p.id=t.project_id
		WHERE t.id=? OR lower(p.key || '-' || CAST(t.number AS TEXT))=lower(?)
		LIMIT 1`, reference, reference)
	var task Task
	var deletedAt sql.NullString
	var assignee, claimed, claimExpiry, due, completed, parent, release sql.NullString
	if err := row.Scan(&task.ID, &task.Number, &task.ProjectID, &task.Kind, &task.ColumnID, &task.Title, &task.Description, &task.Priority, &task.Position, &assignee, &claimed, &claimExpiry, &due, &task.Version, &completed, &task.CreatedAt, &task.UpdatedAt, &parent, &release, &deletedAt); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return Task{}, false, notFound("task not found")
		}
		return Task{}, false, err
	}
	task.Assignee, task.ClaimedBy, task.ClaimExpiresAt, task.DueAt, task.CompletedAt, task.ParentTaskID, task.ReleaseID = nullableString(assignee), nullableString(claimed), nullableString(claimExpiry), nullableString(due), nullableString(completed), nullableString(parent), nullableString(release)
	task.ParentID = task.ParentTaskID
	if err := s.enrichTask(ctx, &task); err != nil {
		return Task{}, false, err
	}
	if err := s.populateDependencySummary(ctx, &task); err != nil {
		return Task{}, false, err
	}
	if err := s.populateWorkStatus(ctx, &task, time.Now().UTC()); err != nil {
		return Task{}, false, err
	}
	if err := s.populateTaskReleaseReference(ctx, &task); err != nil {
		return Task{}, false, err
	}
	return task, deletedAt.Valid, nil
}

func txExecTaskCreate(ctx context.Context, tx dependencySQL, id, projectID string, number int, columnID, kind, title, description, priority string, position float64, assignee, dueAt string, completedAt any, created, parentID, releaseID string) error {
	_, err := tx.ExecContext(ctx, `INSERT INTO tasks(id, project_id, number, column_id, kind, title, description, priority, position, assignee_id, due_at, version, completed_at, created_at, updated_at, parent_task_id, release_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULLIF(?, ''), NULLIF(?, ''), 1, ?, ?, ?, NULLIF(?, ''), NULLIF(?, ''))`, id, projectID, number, columnID, kind, title, description, priority, position, assignee, dueAt, completedAt, created, created, parentID, releaseID)
	return err
}

// TaskLocation provides identity and scope without hydrating a whole card.
type TaskLocation struct {
	ID, ProjectID string
}

// ResolveTaskLocation excludes tombstones, including through old ticket keys.
func (s *Store) ResolveTaskLocation(ctx context.Context, reference string) (TaskLocation, error) {
	return s.taskLocation(ctx, reference, false)
}

func (s *Store) taskLocation(ctx context.Context, reference string, includeDeleted bool) (TaskLocation, error) {
	var loc TaskLocation
	var deleted bool
	reference = strings.TrimSpace(reference)
	byID := func(id string) error {
		return s.sql().QueryRowContext(ctx, `SELECT id, project_id, deleted_at IS NOT NULL FROM tasks WHERE id=?`, id).
			Scan(&loc.ID, &loc.ProjectID, &deleted)
	}
	err := byID(reference)
	if i := strings.LastIndexByte(reference, '-'); errors.Is(err, sql.ErrNoRows) && i > 0 {
		// Compare the full canonical key as well so e.g. OPS-001 is not OPS-1.
		number, parseErr := strconv.ParseInt(reference[i+1:], 10, 64)
		if parseErr == nil {
			err = s.sql().QueryRowContext(ctx, `SELECT t.id,t.project_id,t.deleted_at IS NOT NULL
                FROM projects p JOIN tasks t ON t.project_id=p.id AND t.number=?
                WHERE p.key=? COLLATE NOCASE AND lower(p.key||'-'||t.number)=lower(?) LIMIT 1`,
				number, reference[:i], reference).Scan(&loc.ID, &loc.ProjectID, &deleted)
		}
	}
	if errors.Is(err, sql.ErrNoRows) {
		id, ok, aliasErr := s.resolveTaskAlias(ctx, reference)
		if aliasErr != nil {
			return TaskLocation{}, aliasErr
		}
		if ok {
			err = byID(id)
		}
	}
	if errors.Is(err, sql.ErrNoRows) || (err == nil && deleted && !includeDeleted) {
		return TaskLocation{}, notFound("task not found")
	}
	return loc, err
}

// ResolveTaskReference accepts an opaque ID, canonical key or filed ticket
// alias. Authorization callers must use the project on the returned snapshot.
func (s *Store) ResolveTaskReference(ctx context.Context, reference string) (Task, error) {
	target, err := s.ResolveTaskLocation(ctx, reference)
	if err != nil {
		return Task{}, err
	}
	return s.GetTask(ctx, target.ID)
}

func (s *Store) enrichTask(ctx context.Context, task *Task) error {
	return s.enrichTaskAt(ctx, task, time.Now().UTC())
}

func (s *Store) enrichTaskAt(ctx context.Context, task *Task, at time.Time) error {
	var key string
	if err := s.sql().QueryRowContext(ctx, `SELECT p.key, COALESCE(a.next_action,''), COALESCE(a.finish_condition,''),COALESCE(owner.name,''),COALESCE(claimant.name,''),COALESCE(agent.name,'')
 FROM projects p LEFT JOIN task_agent_admissions a ON a.task_id=?
 LEFT JOIN actors owner ON owner.id=? LEFT JOIN actors claimant ON claimant.id=?
 LEFT JOIN task_agent_work pulse ON pulse.task_id=? LEFT JOIN actors agent ON agent.id=pulse.actor_id WHERE p.id=?`,
		task.ID, task.Assignee, task.ClaimedBy, task.ID, task.ProjectID).Scan(&key, &task.NextAction, &task.FinishCondition, &task.AssigneeName, &task.ClaimName, &task.AgentName); err != nil {
		return err
	}
	task.Key = fmt.Sprintf("%s-%d", key, task.Number)
	rows, err := s.sql().QueryContext(ctx, `SELECT l.id, l.project_id, l.name, l.color, l.created_at, l.updated_at FROM labels l JOIN task_labels tl ON tl.label_id=l.id WHERE tl.task_id=? ORDER BY lower(l.name), l.id`, task.ID)
	if err != nil {
		return err
	}
	for rows.Next() {
		label, err := labelFromRow(rows)
		if err != nil {
			rows.Close()
			return err
		}
		task.Labels = append(task.Labels, label)
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return err
	}
	rows.Close()
	if task.Labels == nil {
		task.Labels = []Label{}
	}
	if task.Kind == bugKind {
		bug, err := s.getBugDetails(ctx, task.ID)
		if err != nil {
			return err
		}
		task.Bug = bug
	}
	if err := s.populateTaskChecklist(ctx, task); err != nil {
		return err
	}
	work, err := s.agentWorkAt(ctx, task.ID, at)
	if err != nil {
		return err
	}
	task.AgentWork = work
	if err := s.populateAlertSource(ctx, task); err != nil {
		return err
	}
	if err := s.populateTicket(ctx, task); err != nil {
		return err
	}
	if err := s.sql().QueryRowContext(ctx, `SELECT COUNT(1) FROM comments WHERE task_id=? AND deleted_at IS NULL`, task.ID).Scan(&task.CommentCount); err != nil {
		return err
	}
	return s.populateTaskHierarchyAt(ctx, task, at)
}
