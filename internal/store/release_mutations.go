package store

import (
	"context"
	"database/sql"
	"errors"
	"strings"
)

func (s *Store) CreateRelease(ctx context.Context, projectID string, input ReleaseInput, actorID string) (Release, error) {
	validated, err := validateReleaseInput(input, true)
	if err != nil {
		return Release{}, err
	}
	projectID = strings.TrimSpace(projectID)
	if projectID == "" {
		return Release{}, invalid("project_id is required", nil)
	}
	project, err := s.GetProject(ctx, projectID)
	if err != nil {
		return Release{}, err
	}
	projectID = project.ID
	description := ""
	if validated.Description != nil {
		description = *validated.Description
	}
	targetDate := ""
	if validated.TargetDate != nil {
		targetDate = *validated.TargetDate
	}
	id, created := newID(), now()
	err = s.withTx(ctx, func(tx *sql.Tx) error {
		if _, err := tx.ExecContext(ctx, `INSERT INTO releases(id, project_id, name, description, target_date, version, created_at, updated_at) VALUES (?, ?, ?, ?, NULLIF(?, ''), 1, ?, ?)`, id, projectID, *validated.Name, description, targetDate, created, created); err != nil {
			return mapReleaseMutationError(ctx, tx, err, projectID, "")
		}
		var targetDateValue any
		if validated.TargetDate != nil {
			targetDateValue = *validated.TargetDate
		}
		_, err := insertEvent(ctx, tx, "release.created", actorID, projectID, "", map[string]any{
			"release_id":  id,
			"name":        *validated.Name,
			"target_date": targetDateValue,
			"status":      "planned",
			"version":     1,
		})
		return err
	})
	if err != nil {
		return Release{}, err
	}
	return s.GetRelease(ctx, id)
}

func (s *Store) UpdateRelease(ctx context.Context, id string, input ReleaseInput, expected int64, actorID string) (Release, error) {
	validated, err := validateReleaseInput(input, false)
	if err != nil {
		return Release{}, err
	}
	if expected <= 0 {
		return Release{}, ErrPrecondition
	}
	current, err := s.GetRelease(ctx, id)
	if err != nil {
		return Release{}, err
	}
	if current.ReleasedAt != nil {
		return Release{}, releaseError(ErrReleaseFrozen, ErrConflict, "released release is frozen; reopen it first", map[string]any{"release_id": current.ID})
	}
	name, description := current.Name, current.Description
	targetDate := nullableStringValue(current.TargetDate)
	if validated.Name != nil {
		name = *validated.Name
	}
	if validated.DescriptionSet {
		description = ""
		if validated.Description != nil {
			description = *validated.Description
		}
	} else if validated.Description != nil {
		description = *validated.Description
	}
	if validated.TargetDateSet || validated.TargetDate != nil {
		targetDate = ""
		if validated.TargetDate != nil {
			targetDate = *validated.TargetDate
		}
	}
	updated := now()
	err = s.withTx(ctx, func(tx *sql.Tx) error {
		result, updateErr := tx.ExecContext(ctx, `UPDATE releases SET name=?, description=?, target_date=NULLIF(?, ''), version=version+1, updated_at=? WHERE id=? AND version=? AND released_at IS NULL`, name, description, targetDate, updated, current.ID, expected)
		if updateErr != nil {
			return mapReleaseMutationError(ctx, tx, updateErr, current.ProjectID, "")
		}
		changed, rowsErr := result.RowsAffected()
		if rowsErr != nil {
			return rowsErr
		}
		if changed != 1 {
			var version int64
			var releasedAt sql.NullString
			if readErr := tx.QueryRowContext(ctx, `SELECT version, released_at FROM releases WHERE id=?`, current.ID).Scan(&version, &releasedAt); errors.Is(readErr, sql.ErrNoRows) {
				return releaseError(ErrReleaseNotFound, ErrNotFound, "release not found", map[string]any{"release_id": current.ID})
			} else if readErr != nil {
				return readErr
			} else if releasedAt.Valid {
				return releaseError(ErrReleaseFrozen, ErrConflict, "released release is frozen; reopen it first", map[string]any{"release_id": current.ID})
			}
			return conflict("release has changed", map[string]any{"current_version": version, "expected_version": expected})
		}
		var targetDateValue any
		if targetDate != "" {
			targetDateValue = targetDate
		}
		_, eventErr := insertEvent(ctx, tx, "release.updated", actorID, current.ProjectID, "", map[string]any{
			"release_id":  id,
			"name":        name,
			"target_date": targetDateValue,
			"status":      "planned",
			"version":     expected + 1,
		})
		return eventErr
	})
	if err != nil {
		return Release{}, err
	}
	return s.GetRelease(ctx, current.ID)
}

func (s *Store) DeleteRelease(ctx context.Context, id string, expected int64, actorID string) error {
	if expected <= 0 {
		return ErrPrecondition
	}
	current, err := s.GetRelease(ctx, id)
	if err != nil {
		return err
	}
	if current.ReleasedAt != nil {
		return releaseError(ErrReleaseFrozen, ErrConflict, "released release is frozen; reopen it first", map[string]any{"release_id": current.ID})
	}
	err = s.withImmediateTx(ctx, func(tx dependencySQL) error {
		var releasedAt sql.NullString
		if readErr := tx.QueryRowContext(ctx, `SELECT released_at FROM releases WHERE id=?`, current.ID).Scan(&releasedAt); errors.Is(readErr, sql.ErrNoRows) {
			return releaseError(ErrReleaseNotFound, ErrNotFound, "release not found", map[string]any{"release_id": current.ID})
		} else if readErr != nil {
			return readErr
		}
		if releasedAt.Valid {
			return releaseError(ErrReleaseFrozen, ErrConflict, "released release is frozen; reopen it first", map[string]any{"release_id": current.ID})
		}
		// Check the foreign-key membership boundary inside the same immediate
		// writer transaction as the delete. This keeps the public lifecycle
		// error stable even when a task was attached while the caller was
		// preparing the request, and avoids exposing a driver-specific FK error.
		var taskCount int
		if countErr := tx.QueryRowContext(ctx, `SELECT COUNT(1) FROM tasks WHERE release_id=?`, current.ID).Scan(&taskCount); countErr != nil {
			return countErr
		}
		if taskCount > 0 {
			return releaseError(ErrReleaseHasTasks, ErrConflict, "release has task members", map[string]any{"release_id": current.ID, "task_count": taskCount})
		}
		result, deleteErr := tx.ExecContext(ctx, `DELETE FROM releases WHERE id=? AND version=? AND released_at IS NULL`, current.ID, expected)
		if deleteErr != nil {
			return mapReleaseMutationError(ctx, tx, deleteErr, current.ProjectID, "")
		}
		changed, rowsErr := result.RowsAffected()
		if rowsErr != nil {
			return rowsErr
		}
		if changed != 1 {
			var version int64
			var releasedAt sql.NullString
			if readErr := tx.QueryRowContext(ctx, `SELECT version, released_at FROM releases WHERE id=?`, current.ID).Scan(&version, &releasedAt); errors.Is(readErr, sql.ErrNoRows) {
				return releaseError(ErrReleaseNotFound, ErrNotFound, "release not found", map[string]any{"release_id": current.ID})
			} else if readErr != nil {
				return readErr
			} else if releasedAt.Valid {
				return releaseError(ErrReleaseFrozen, ErrConflict, "released release is frozen; reopen it first", map[string]any{"release_id": current.ID})
			}
			return conflict("release has changed", map[string]any{"current_version": version, "expected_version": expected})
		}
		_, eventErr := insertEvent(ctx, tx, "release.deleted", actorID, current.ProjectID, "", map[string]any{
			"release_id": id,
			"name":       current.Name,
			"status":     "planned",
		})
		return eventErr
	})
	return err
}

func (s *Store) CompleteRelease(ctx context.Context, id string, expected int64, actorID string) (Release, error) {
	if expected <= 0 {
		return Release{}, ErrPrecondition
	}
	current, err := s.GetRelease(ctx, id)
	if err != nil {
		return Release{}, err
	}
	if current.ReleasedAt != nil {
		return Release{}, releaseError(ErrReleaseAlreadyCompleted, ErrConflict, "release is already released", map[string]any{"release_id": current.ID})
	}
	releasedAt := now()
	err = s.withImmediateTx(ctx, func(tx dependencySQL) error {
		summary, summaryErr := releaseSummaryTx(ctx, tx, current.ID)
		if summaryErr != nil {
			return summaryErr
		}
		if summary.CrossReleaseConflictCount > 0 {
			return releaseError(ErrReleaseDependencyConflict, ErrConflict, "release has a cross-release dependency conflict", map[string]any{"release_id": current.ID, "summary": summary})
		}
		if summary.TaskCount == 0 || summary.RequiredCompletedCount != summary.RequiredTaskCount {
			return releaseError(ErrReleaseIncomplete, ErrConflict, "release has incomplete required work", map[string]any{"release_id": current.ID, "summary": summary})
		}
		result, updateErr := tx.ExecContext(ctx, `UPDATE releases SET released_at=?, released_by=NULLIF(?, ''), version=version+1, updated_at=? WHERE id=? AND version=? AND released_at IS NULL`, releasedAt, actorID, releasedAt, current.ID, expected)
		if updateErr != nil {
			return mapReleaseMutationError(ctx, tx, updateErr, current.ProjectID, "")
		}
		changed, rowsErr := result.RowsAffected()
		if rowsErr != nil {
			return rowsErr
		}
		if changed != 1 {
			var version int64
			var released sql.NullString
			if readErr := tx.QueryRowContext(ctx, `SELECT version, released_at FROM releases WHERE id=?`, current.ID).Scan(&version, &released); errors.Is(readErr, sql.ErrNoRows) {
				return releaseError(ErrReleaseNotFound, ErrNotFound, "release not found", map[string]any{"release_id": current.ID})
			} else if readErr != nil {
				return readErr
			} else if released.Valid {
				return releaseError(ErrReleaseAlreadyCompleted, ErrConflict, "release is already released", map[string]any{"release_id": current.ID})
			}
			return conflict("release has changed", map[string]any{"current_version": version, "expected_version": expected})
		}
		_, eventErr := insertEvent(ctx, tx, "release.completed", actorID, current.ProjectID, "", map[string]any{
			"release_id":  current.ID,
			"name":        current.Name,
			"status":      "released",
			"released_at": releasedAt,
			"released_by": actorID,
			"version":     expected + 1,
		})
		return eventErr
	})
	if err != nil {
		return Release{}, err
	}
	return s.GetRelease(ctx, current.ID)
}

// ReopenRelease reopens a released release after a required human-readable
// reason. Membership and task lifecycle guards then become writable again.
func (s *Store) ReopenRelease(ctx context.Context, id, reason string, expected int64, actorID string) (Release, error) {
	if expected <= 0 {
		return Release{}, ErrPrecondition
	}
	reason = strings.TrimSpace(reason)
	if reason == "" {
		return Release{}, invalid("reopen reason is required", nil)
	}
	if len(reason) > maxReleaseDescription {
		return Release{}, invalid("reopen reason is too long", nil)
	}
	current, err := s.GetRelease(ctx, id)
	if err != nil {
		return Release{}, err
	}
	if current.ReleasedAt == nil {
		return Release{}, releaseError(ErrReleaseNotCompleted, ErrConflict, "release is not released", map[string]any{"release_id": current.ID})
	}
	updated := now()
	err = s.withTx(ctx, func(tx *sql.Tx) error {
		result, updateErr := tx.ExecContext(ctx, `UPDATE releases SET released_at=NULL, released_by=NULL, version=version+1, updated_at=? WHERE id=? AND version=? AND released_at IS NOT NULL`, updated, current.ID, expected)
		if updateErr != nil {
			return mapReleaseMutationError(ctx, tx, updateErr, current.ProjectID, "")
		}
		changed, rowsErr := result.RowsAffected()
		if rowsErr != nil {
			return rowsErr
		}
		if changed != 1 {
			var version int64
			var released sql.NullString
			if readErr := tx.QueryRowContext(ctx, `SELECT version, released_at FROM releases WHERE id=?`, current.ID).Scan(&version, &released); errors.Is(readErr, sql.ErrNoRows) {
				return releaseError(ErrReleaseNotFound, ErrNotFound, "release not found", map[string]any{"release_id": current.ID})
			} else if readErr != nil {
				return readErr
			} else if !released.Valid {
				return releaseError(ErrReleaseNotCompleted, ErrConflict, "release is not released", map[string]any{"release_id": current.ID})
			}
			return conflict("release has changed", map[string]any{"current_version": version, "expected_version": expected})
		}
		_, eventErr := insertEvent(ctx, tx, "release.reopened", actorID, current.ProjectID, "", map[string]any{
			"release_id": current.ID,
			"name":       current.Name,
			"status":     "planned",
			"reason":     reason,
			"version":    expected + 1,
		})
		return eventErr
	})
	if err != nil {
		return Release{}, err
	}
	return s.GetRelease(ctx, current.ID)
}

func (s *Store) ReopenReleaseWithReason(ctx context.Context, id, reason string, expected int64, actorID string) (Release, error) {
	return s.ReopenRelease(ctx, id, reason, expected, actorID)
}

// SetTaskRelease changes one nullable task membership while retaining the
// normal task version, claim, frozen-release, and activity contracts.
func (s *Store) SetTaskRelease(ctx context.Context, taskID string, releaseID *string, expected int64, actorID string) (Task, error) {
	input := TaskInput{ReleaseID: releaseID, ReleaseSet: true}
	return s.UpdateTask(ctx, taskID, input, expected, actorID)
}

func (s *Store) AssignTaskRelease(ctx context.Context, taskID, releaseID string, expected int64, actorID string) (Task, error) {
	releaseID = strings.TrimSpace(releaseID)
	if releaseID == "" {
		return s.SetTaskRelease(ctx, taskID, nil, expected, actorID)
	}
	return s.SetTaskRelease(ctx, taskID, &releaseID, expected, actorID)
}

func (s *Store) ClearTaskRelease(ctx context.Context, taskID string, expected int64, actorID string) (Task, error) {
	return s.SetTaskRelease(ctx, taskID, nil, expected, actorID)
}
