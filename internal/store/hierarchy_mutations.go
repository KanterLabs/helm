package store

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"strings"
)

func (s *Store) checkHierarchyDepth(ctx context.Context, q dependencySQL, childID, parentID string) error {
	var cycle, parentDepth, subtreeDepth int
	if err := q.QueryRowContext(ctx, `SELECT EXISTS(
		WITH RECURSIVE parent_chain(id, depth) AS (
			SELECT ?, 1
			UNION ALL
			SELECT parent.parent_task_id, parent_chain.depth + 1
			FROM tasks parent
			JOIN parent_chain ON parent.id=parent_chain.id
			WHERE parent.parent_task_id IS NOT NULL
			  AND parent_chain.depth < ?
		)
		SELECT 1 FROM parent_chain WHERE id=?
	)`, parentID, MaxTaskHierarchyDepth+2, childID).Scan(&cycle); err != nil {
		return err
	}
	if cycle != 0 {
		return hierarchyInvalid(ErrHierarchyCycle, "parent assignment would create a hierarchy cycle", map[string]any{
			"child_id":  childID,
			"parent_id": parentID,
		}, ErrConflict)
	}
	if err := q.QueryRowContext(ctx, `SELECT COALESCE(MAX(depth), 0)
		FROM (
			WITH RECURSIVE parent_chain(id, depth) AS (
				SELECT ?, 1
				UNION ALL
				SELECT parent.parent_task_id, parent_chain.depth + 1
				FROM tasks parent
				JOIN parent_chain ON parent.id=parent_chain.id
				WHERE parent.parent_task_id IS NOT NULL
				  AND parent_chain.depth < ?
			)
			SELECT depth FROM parent_chain
		)`, parentID, MaxTaskHierarchyDepth+2).Scan(&parentDepth); err != nil {
		return err
	}
	if err := q.QueryRowContext(ctx, `SELECT COALESCE(MAX(depth), 0)
		FROM (
			WITH RECURSIVE descendants(id, depth) AS (
				SELECT ?, 0
				UNION ALL
				SELECT child.id, descendants.depth + 1
				FROM tasks child
				JOIN descendants ON child.parent_task_id=descendants.id
				WHERE child.deleted_at IS NULL
				  AND descendants.depth < ?
			)
			SELECT depth FROM descendants
		)`, childID, MaxTaskHierarchyDepth+2).Scan(&subtreeDepth); err != nil {
		return err
	}
	if parentDepth > MaxTaskHierarchyDepth || parentDepth+subtreeDepth > MaxTaskHierarchyDepth {
		return hierarchyInvalid(ErrHierarchyDepthExceeded, "task hierarchy depth exceeds the configured limit", map[string]any{
			"limit":         MaxTaskHierarchyDepth,
			"parent_depth":  parentDepth,
			"subtree_depth": subtreeDepth,
		}, ErrInvalid)
	}
	return nil
}

func mapHierarchyMutationError(err error, child, parent hierarchyTask) error {
	if err == nil {
		return nil
	}
	lower := strings.ToLower(err.Error())
	switch {
	case strings.Contains(lower, "hierarchy_self_reference"):
		return hierarchyInvalid(ErrHierarchySelfReference, "a task cannot be its own parent", map[string]any{"child_id": child.ID}, ErrInvalid)
	case strings.Contains(lower, "hierarchy_cross_project_or_not_live"):
		return hierarchyInvalid(ErrHierarchyCrossProject, "parent and child must be live tasks in the same project", map[string]any{"child_project_id": child.ProjectID, "parent_project_id": parent.ProjectID}, ErrInvalid)
	case strings.Contains(lower, "hierarchy_fanout_exceeded"):
		return hierarchyInvalid(errors.Join(ErrHierarchyFanoutExceeded, ErrHierarchyLimitExceeded), "parent has reached its direct child limit", map[string]any{"limit": MaxTaskHierarchyChildren, "parent_id": parent.ID}, ErrInvalid)
	case strings.Contains(lower, "hierarchy_depth_exceeded"):
		return hierarchyInvalid(ErrHierarchyDepthExceeded, "task hierarchy depth exceeds the configured limit", map[string]any{"limit": MaxTaskHierarchyDepth}, ErrInvalid)
	case strings.Contains(lower, "hierarchy_parent_in_use"):
		return hierarchyInvalid(ErrHierarchyInUse, "task has live children and cannot be deleted", map[string]any{"parent_id": child.ID}, ErrConflict)
	default:
		return err
	}
}

func (s *Store) setTaskParent(ctx context.Context, childReference, parentReference string, expectedVersion int64, actorID string, allowClaimOverride bool) error {
	return s.withImmediateDependencyTx(ctx, func(q dependencySQL) error {
		child, err := resolveHierarchyTask(ctx, q, childReference)
		if err != nil {
			return err
		}
		if !allowClaimOverride {
			if err := dependencyClaimConflict(ctx, q, child.ID, actorID); err != nil {
				return err
			}
		}
		parent, err := resolveHierarchyTask(ctx, q, parentReference)
		if err != nil {
			return err
		}
		if child.ID == parent.ID {
			return hierarchyInvalid(ErrHierarchySelfReference, "a task cannot be its own parent", map[string]any{"child_id": child.ID}, ErrInvalid)
		}
		if child.ProjectID != parent.ProjectID {
			return hierarchyInvalid(ErrHierarchyCrossProject, "parent and child must belong to the same project", map[string]any{
				"child_project_id":  child.ProjectID,
				"parent_project_id": parent.ProjectID,
			}, ErrInvalid)
		}
		if child.Version != expectedVersion {
			return conflict("task has changed", map[string]any{
				"current_version":  child.Version,
				"expected_version": expectedVersion,
				"current":          map[string]any{"id": child.ID, "key": child.Key, "version": child.Version},
			})
		}
		if child.ParentTaskID.Valid && child.ParentTaskID.String == parent.ID {
			return hierarchyInvalid(ErrHierarchyAlreadyExists, "task already has this parent", map[string]any{"child_id": child.ID, "parent_id": parent.ID}, ErrAlreadyExists)
		}
		var children int
		if err := q.QueryRowContext(ctx, `SELECT COUNT(1) FROM tasks WHERE parent_task_id=? AND project_id=? AND deleted_at IS NULL AND id<>?`, parent.ID, child.ProjectID, child.ID).Scan(&children); err != nil {
			return err
		}
		if children >= MaxTaskHierarchyChildren {
			return hierarchyInvalid(errors.Join(ErrHierarchyFanoutExceeded, ErrHierarchyLimitExceeded), "parent has reached its direct child limit", map[string]any{
				"limit":     MaxTaskHierarchyChildren,
				"count":     children,
				"parent_id": parent.ID,
			}, ErrInvalid)
		}
		if err := s.checkHierarchyDepth(ctx, q, child.ID, parent.ID); err != nil {
			return err
		}
		at := now()
		result, err := q.ExecContext(ctx, `UPDATE tasks SET parent_task_id=?, version=version+1, updated_at=? WHERE id=? AND version=? AND deleted_at IS NULL`, parent.ID, at, child.ID, expectedVersion)
		if err != nil {
			return mapHierarchyMutationError(err, child, parent)
		}
		changed, err := result.RowsAffected()
		if err != nil {
			return err
		}
		if changed != 1 {
			return conflict("task has changed", map[string]any{"current_version": child.Version, "expected_version": expectedVersion})
		}
		return insertHierarchyEvent(ctx, q, "task.parent_linked", actorID, child, &parent, child.Version+1)
	})
}

func (s *Store) clearTaskParent(ctx context.Context, childReference, expectedParentReference string, expectedVersion int64, actorID string, allowClaimOverride bool) error {
	return s.withImmediateDependencyTx(ctx, func(q dependencySQL) error {
		child, err := resolveHierarchyTask(ctx, q, childReference)
		if err != nil {
			return err
		}
		if !allowClaimOverride {
			if err := dependencyClaimConflict(ctx, q, child.ID, actorID); err != nil {
				return err
			}
		}
		if child.Version != expectedVersion {
			return conflict("task has changed", map[string]any{"current_version": child.Version, "expected_version": expectedVersion, "current": map[string]any{"id": child.ID, "key": child.Key, "version": child.Version}})
		}
		if !child.ParentTaskID.Valid {
			return hierarchyNotFound("task has no parent", map[string]any{"child_id": child.ID})
		}
		parent := hierarchyTask{ID: child.ParentTaskID.String, ProjectID: child.ProjectID}
		var parentProjectKey string
		if err := q.QueryRowContext(ctx, `SELECT p.key, parent.number
			FROM tasks parent
			JOIN projects p ON p.id=parent.project_id
			WHERE parent.id=?`, child.ParentTaskID.String).Scan(&parentProjectKey, &parent.Number); err != nil && !errors.Is(err, sql.ErrNoRows) {
			return err
		} else if parentProjectKey != "" {
			parent.ProjectKey = parentProjectKey
			parent.Key = fmt.Sprintf("%s-%d", parentProjectKey, parent.Number)
		}
		if expectedParentReference != "" {
			expected, expectedErr := resolveHierarchyTask(ctx, q, expectedParentReference)
			if expectedErr != nil {
				return expectedErr
			}
			if expected.ID != parent.ID {
				return hierarchyNotFound("task is not linked to that parent", map[string]any{"child_id": child.ID, "parent_id": expected.ID})
			}
			parent = expected
		}
		at := now()
		result, err := q.ExecContext(ctx, `UPDATE tasks SET parent_task_id=NULL, version=version+1, updated_at=? WHERE id=? AND version=? AND deleted_at IS NULL`, at, child.ID, expectedVersion)
		if err != nil {
			return mapHierarchyMutationError(err, child, parent)
		}
		changed, err := result.RowsAffected()
		if err != nil {
			return err
		}
		if changed != 1 {
			return conflict("task has changed", map[string]any{"current_version": child.Version, "expected_version": expectedVersion})
		}
		return insertHierarchyEvent(ctx, q, "task.parent_unlinked", actorID, child, &parent, child.Version+1)
	})
}

func insertHierarchyEvent(ctx context.Context, q dependencySQL, eventType, actorID string, child hierarchyTask, parent *hierarchyTask, version int64) error {
	payload := map[string]any{
		"child_id":  child.ID,
		"child_key": child.Key,
		"version":   version,
	}
	if parent != nil {
		payload["parent_id"] = parent.ID
		payload["parent_key"] = parent.Key
		// A replacement invalidates both the previous and new parent's
		// server-derived rollups. The unlink form already uses parent_id for
		// the old parent; a relink needs this explicit second edge.
		if child.ParentTaskID.Valid && child.ParentTaskID.String != parent.ID {
			payload["previous_parent_id"] = child.ParentTaskID.String
		}
	}
	_, err := q.ExecContext(ctx, `INSERT INTO events(id, type, actor_id, project_id, task_id, payload, created_at) VALUES (?, ?, NULLIF(?, ''), ?, ?, ?, ?)`, newID(), eventType, actorID, child.ProjectID, child.ID, eventPayload(payload), now())
	return err
}

func (s *Store) SetTaskParent(ctx context.Context, childReference, parentReference string, expectedVersion int64, actorID string) (Task, error) {
	return s.SetTaskParentWithClaimOverride(ctx, childReference, parentReference, expectedVersion, actorID, false)
}

func (s *Store) SetTaskParentWithClaimOverride(ctx context.Context, childReference, parentReference string, expectedVersion int64, actorID string, allowClaimOverride bool) (Task, error) {
	if expectedVersion <= 0 {
		return Task{}, ErrPrecondition
	}
	if err := s.setTaskParent(ctx, childReference, parentReference, expectedVersion, actorID, allowClaimOverride); err != nil {
		return Task{}, err
	}
	return s.ResolveTaskReference(ctx, childReference)
}

func (s *Store) ClearTaskParent(ctx context.Context, childReference string, expectedVersion int64, actorID string) (Task, error) {
	return s.ClearTaskParentWithClaimOverride(ctx, childReference, expectedVersion, actorID, false)
}

func (s *Store) ClearTaskParentWithClaimOverride(ctx context.Context, childReference string, expectedVersion int64, actorID string, allowClaimOverride bool) (Task, error) {
	if expectedVersion <= 0 {
		return Task{}, ErrPrecondition
	}
	if err := s.clearTaskParent(ctx, childReference, "", expectedVersion, actorID, allowClaimOverride); err != nil {
		return Task{}, err
	}
	return s.ResolveTaskReference(ctx, childReference)
}

func (s *Store) RemoveTaskChild(ctx context.Context, parentReference, childReference string, expectedVersion int64, actorID string) (Task, error) {
	return s.RemoveTaskChildWithClaimOverride(ctx, parentReference, childReference, expectedVersion, actorID, false)
}

func (s *Store) RemoveTaskChildWithClaimOverride(ctx context.Context, parentReference, childReference string, expectedVersion int64, actorID string, allowClaimOverride bool) (Task, error) {
	if expectedVersion <= 0 {
		return Task{}, ErrPrecondition
	}
	if err := s.clearTaskParent(ctx, childReference, parentReference, expectedVersion, actorID, allowClaimOverride); err != nil {
		return Task{}, err
	}
	return s.ResolveTaskReference(ctx, childReference)
}

// Compatibility aliases make the relation naming explicit to callers that
// think in terms of linking/unlinking rather than setting a nullable parent.
func (s *Store) LinkTaskParent(ctx context.Context, childReference, parentReference string, expectedVersion int64, actorID string) (Task, error) {
	return s.SetTaskParent(ctx, childReference, parentReference, expectedVersion, actorID)
}

func (s *Store) UnlinkTaskParent(ctx context.Context, childReference string, expectedVersion int64, actorID string) (Task, error) {
	return s.ClearTaskParent(ctx, childReference, expectedVersion, actorID)
}
