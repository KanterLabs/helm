package store

import (
	"context"
	"database/sql"
	"errors"
	"regexp"
	"strings"
	"unicode/utf8"
)

var (
	projectKeyPattern  = regexp.MustCompile(`^[A-Z][A-Z0-9_-]{0,15}$`)
	projectSlugPattern = regexp.MustCompile(`^[a-z0-9][a-z0-9-]{0,63}$`)
	colorPattern       = regexp.MustCompile(`^#[0-9A-Fa-f]{6}$`)
)

type ProjectInput struct {
	Key                       *string
	Slug                      *string
	Name                      *string
	Description               *string
	Color                     *string
	Favorite                  *bool
	Archived                  *bool
	ChecklistCompletionPolicy *string
	ActiveTaskLimit           *int
	CapacityReason            *string
}

type ColumnInput struct {
	Name          *string
	SemanticState *string
	Position      *int
	Archived      *bool
}

const projectFields = `id, key, slug, name, description, color, favorite, archived_at, checklist_completion_policy, created_at, updated_at, version, COALESCE(system_kind, '')`
const projectSelect = `SELECT ` + projectFields + ` FROM projects`
const projectSelectWithCounts = `SELECT ` + projectFields + `,
	(SELECT COUNT(*) FROM tasks WHERE project_id = projects.id AND deleted_at IS NULL),
	(SELECT COUNT(*) FROM tasks t JOIN columns c ON c.id = t.column_id
	 WHERE t.project_id = projects.id AND t.deleted_at IS NULL AND c.semantic_state = 'completed'),
	(SELECT COUNT(*) FROM columns WHERE project_id = projects.id AND archived_at IS NULL),
	(SELECT COUNT(*) FROM tasks WHERE project_id = projects.id AND deleted_at IS NULL AND due_at < ? AND completed_at IS NULL),
	` + projectActiveCountSQL + `, active_task_limit
	FROM projects`
const columnSelect = `SELECT id, project_id, name, semantic_state, position, archived_at, ordering_version, created_at, updated_at, version FROM columns`

func validateProjectInput(input ProjectInput, creating bool) (ProjectInput, error) {
	if input.ActiveTaskLimit != nil || input.CapacityReason != nil {
		if creating || input.ActiveTaskLimit == nil || *input.ActiveTaskLimit < 1 {
			return ProjectInput{}, invalid("active_task_limit must be a positive integer on an existing project", nil)
		}
		if input.CapacityReason == nil || strings.TrimSpace(*input.CapacityReason) == "" || utf8.RuneCountInString(strings.TrimSpace(*input.CapacityReason)) > 1000 {
			return ProjectInput{}, invalid("capacity_reason must contain 1 to 1000 characters", nil)
		}
	}
	if creating && input.Name == nil {
		return ProjectInput{}, invalid("name is required", nil)
	}
	if creating && input.Key == nil {
		return ProjectInput{}, invalid("key is required", nil)
	}
	if input.Key != nil {
		value := strings.ToUpper(strings.TrimSpace(*input.Key))
		if !projectKeyPattern.MatchString(value) {
			return ProjectInput{}, invalid("key must be 1-16 uppercase letters, numbers, _ or - and start with a letter", nil)
		}
		input.Key = &value
	}
	if input.Slug != nil {
		value := strings.ToLower(strings.TrimSpace(*input.Slug))
		if !projectSlugPattern.MatchString(value) {
			return ProjectInput{}, invalid("slug must contain lowercase letters, numbers, and hyphens", nil)
		}
		input.Slug = &value
	}
	if input.Name != nil {
		value := strings.TrimSpace(*input.Name)
		if value == "" || len(value) > 200 {
			return ProjectInput{}, invalid("name must be between 1 and 200 characters", nil)
		}
		input.Name = &value
	}
	if input.Description != nil {
		value := strings.TrimSpace(*input.Description)
		if len(value) > 20000 {
			return ProjectInput{}, invalid("description is too long", nil)
		}
		input.Description = &value
	}
	if input.Color != nil {
		value := strings.TrimSpace(*input.Color)
		if !colorPattern.MatchString(value) {
			return ProjectInput{}, invalid("color must be a six-digit hexadecimal value", nil)
		}
		input.Color = &value
	}
	if input.ChecklistCompletionPolicy != nil {
		value := strings.ToLower(strings.TrimSpace(*input.ChecklistCompletionPolicy))
		if value != "warn" && value != "require" {
			return ProjectInput{}, invalid("checklist_completion_policy must be warn or require", nil)
		}
		input.ChecklistCompletionPolicy = &value
	}
	return input, nil
}

func slugify(value string) string {
	value = strings.ToLower(strings.TrimSpace(value))
	var b strings.Builder
	lastDash := false
	for _, r := range value {
		if (r >= 'a' && r <= 'z') || (r >= '0' && r <= '9') {
			b.WriteRune(r)
			lastDash = false
		} else if !lastDash && b.Len() > 0 {
			b.WriteByte('-')
			lastDash = true
		}
	}
	return strings.Trim(b.String(), "-")
}

func (s *Store) CreateProject(ctx context.Context, input ProjectInput, actorID string) (Project, error) {
	validated, err := validateProjectInput(input, true)
	if err != nil {
		return Project{}, err
	}
	key := strings.ToUpper(strings.TrimSpace(*validated.Key))
	if !projectKeyPattern.MatchString(key) {
		return Project{}, invalid("key is required and must match the documented format", nil)
	}
	slug := ""
	if validated.Slug != nil {
		slug = *validated.Slug
	}
	if slug == "" {
		slug = slugify(*validated.Name)
	}
	if slug == "" {
		slug = strings.ToLower(key)
	}
	if !projectSlugPattern.MatchString(slug) {
		return Project{}, invalid("slug must match the documented format", nil)
	}
	description, color := "", "#64748b"
	if validated.Description != nil {
		description = *validated.Description
	}
	if validated.Color != nil && *validated.Color != "" {
		color = *validated.Color
	}
	favorite := false
	if validated.Favorite != nil {
		favorite = *validated.Favorite
	}
	id, created := newID(), now()
	checklistPolicy := "warn"
	if validated.ChecklistCompletionPolicy != nil {
		checklistPolicy = *validated.ChecklistCompletionPolicy
	}
	err = s.withTx(ctx, func(tx *sql.Tx) error {
		if _, err := tx.ExecContext(ctx, `INSERT INTO projects(id, key, slug, name, description, color, favorite, checklist_completion_policy, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`, id, key, slug, *validated.Name, description, color, boolInt(favorite), checklistPolicy, created, created); err != nil {
			if strings.Contains(strings.ToLower(err.Error()), "unique") {
				return &Error{Kind: ErrAlreadyExists, Message: "project key or slug already exists"}
			}
			return err
		}
		defaults := []struct{ name, state string }{
			{"Backlog", "backlog"}, {"Bugs", "backlog"}, {"Ready", "ready"}, {"In progress", "active"}, {"Blocked", "blocked"}, {"Done", "completed"},
		}
		for position, column := range defaults {
			if _, err := tx.ExecContext(ctx, `INSERT INTO columns(id, project_id, name, semantic_state, position, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)`, newID(), id, column.name, column.state, position, created, created); err != nil {
				return err
			}
		}
		if _, err := tx.ExecContext(ctx, `INSERT INTO project_counters(project_id, next_number) VALUES (?, 1)`, id); err != nil {
			return err
		}
		_, err := insertEvent(ctx, tx, "project.created", actorID, id, "", map[string]any{"key": key, "name": *validated.Name, "checklist_completion_policy": checklistPolicy})
		return err
	})
	if err != nil {
		return Project{}, err
	}
	return s.GetProject(ctx, id)
}

func deriveKey(name string) string {
	parts := strings.Fields(strings.ToUpper(name))
	var b strings.Builder
	for _, part := range parts {
		for _, r := range part {
			if (r >= 'A' && r <= 'Z') || (r >= '0' && r <= '9') {
				b.WriteRune(r)
			}
			if b.Len() >= 8 {
				break
			}
		}
		if b.Len() >= 8 {
			break
		}
	}
	if b.Len() == 0 {
		return "PROJECT"
	}
	return b.String()
}

const projectByReference = ` WHERE id = ? OR slug = ? OR key = ? LIMIT 1`

// ResolveProjectReference uses the same id, slug and key lookup as GetProject.
// Scope checks and admission need the id without counting the entire board.
func (s *Store) ResolveProjectReference(ctx context.Context, reference string) (string, error) {
	reference = strings.TrimSpace(reference)
	var id string
	err := s.sql().QueryRowContext(ctx, `SELECT id FROM projects`+projectByReference,
		reference, strings.ToLower(reference), strings.ToUpper(reference)).Scan(&id)
	if errors.Is(err, sql.ErrNoRows) {
		return "", notFound("project not found")
	}
	return id, err
}

func (s *Store) GetProject(ctx context.Context, reference string) (Project, error) {
	reference = strings.TrimSpace(reference)
	row := s.sql().QueryRowContext(ctx, projectSelectWithCounts+projectByReference, now(), reference, strings.ToLower(reference), strings.ToUpper(reference))
	p, err := scanProject(row, true)
	p.CapacityConfigurable = ConfigurableCapacityEnabled(ctx)
	if errors.Is(err, sql.ErrNoRows) {
		return Project{}, notFound("project not found")
	}
	return p, err
}

func (s *Store) ListProjects(ctx context.Context, limit, offset int) ([]Project, error) {
	return s.ListProjectsFiltered(ctx, limit, offset, ProjectFilter{})
}

func (s *Store) ListProjectsFiltered(ctx context.Context, limit, offset int, filter ProjectFilter) ([]Project, error) {
	return s.listProjectsFiltered(ctx, limit, offset, filter, false)
}

// ListProjectsFilteredWithExtra is used by cursor endpoints that need one
// sentinel row to determine whether a page has more results. The public page
// size remains capped at 200; this internal variant permits at most 201 rows.
func (s *Store) ListProjectsFilteredWithExtra(ctx context.Context, limit, offset int, filter ProjectFilter) ([]Project, error) {
	return s.listProjectsFiltered(ctx, limit, offset, filter, true)
}

func (s *Store) listProjectsFiltered(ctx context.Context, limit, offset int, filter ProjectFilter, allowExtra bool) ([]Project, error) {
	if limit <= 0 {
		limit = 50
	}
	maxLimit := 200
	if allowExtra {
		maxLimit++
	}
	if limit > maxLimit {
		limit = maxLimit
	}
	query := projectSelectWithCounts + ` WHERE 1=1`
	args := []any{now()}
	if !filter.IncludeArchived {
		query += ` AND archived_at IS NULL`
	}
	if filter.FavoriteOnly {
		query += ` AND favorite = 1`
	}
	if filter.ProjectIDs != nil && len(filter.ProjectIDs) == 0 {
		query += ` AND 1=0`
	}
	if len(filter.ProjectIDs) > 0 {
		placeholders := make([]string, len(filter.ProjectIDs))
		for i, projectID := range filter.ProjectIDs {
			placeholders[i] = "?"
			args = append(args, projectID)
		}
		query += ` AND id IN (` + strings.Join(placeholders, ",") + `)`
	}
	query += ` ORDER BY favorite DESC, lower(name), id LIMIT ? OFFSET ?`
	args = append(args, limit, offset)
	rows, err := s.sql().QueryContext(ctx, query, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	result := make([]Project, 0)
	for rows.Next() {
		p, err := scanProject(rows, true)
		if err != nil {
			return nil, err
		}
		p.CapacityConfigurable = ConfigurableCapacityEnabled(ctx)
		result = append(result, p)
	}
	return result, rows.Err()
}

func (s *Store) UpdateProject(ctx context.Context, id string, input ProjectInput, actorID string) (Project, error) {
	return s.UpdateProjectWithVersion(ctx, id, input, actorID, nil)
}

// UpdateProjectWithVersion updates project metadata and, when expected is
// supplied, guards the mutation with the project's optimistic version. The
// legacy UpdateProject entry point intentionally remains unguarded for older
// internal callers; HTTP clients can opt into the stronger contract by
// sending If-Match.
func (s *Store) UpdateProjectWithVersion(ctx context.Context, id string, input ProjectInput, actorID string, expected *int64) (Project, error) {
	validated, err := validateProjectInput(input, false)
	if err != nil {
		return Project{}, err
	}
	if validated.ActiveTaskLimit != nil {
		if !ConfigurableCapacityEnabled(ctx) {
			return Project{}, forbidden("project limit changes are disabled")
		}
		if expected == nil {
			return Project{}, ErrPrecondition
		}
	}
	if expected != nil && *expected <= 0 {
		return Project{}, ErrPrecondition
	}
	current, err := s.GetProject(ctx, id)
	if err != nil {
		return Project{}, err
	}
	if current.SystemKind != "" && validated.Archived != nil && *validated.Archived {
		return Project{}, invalid("the ticket queue cannot be archived", map[string]any{"field": "archived"})
	}
	key, slug, name := current.Key, current.Slug, current.Name
	description, color := current.Description, current.Color
	favorite := current.Favorite
	if validated.Key != nil {
		key = *validated.Key
	}
	if validated.Slug != nil {
		slug = *validated.Slug
	}
	if validated.Name != nil {
		name = *validated.Name
	}
	if validated.Description != nil {
		description = *validated.Description
	}
	if validated.Color != nil {
		color = *validated.Color
	}
	if validated.Favorite != nil {
		favorite = *validated.Favorite
	}
	if !projectKeyPattern.MatchString(key) || !projectSlugPattern.MatchString(slug) {
		return Project{}, invalid("project key or slug is invalid", nil)
	}
	updated := now()
	err = s.withImmediateTx(ctx, func(tx dependencySQL) error {
		var wasArchived bool
		var previousLimit int
		if err := tx.QueryRowContext(ctx, `SELECT archived_at IS NOT NULL, active_task_limit FROM projects WHERE id=?`, current.ID).Scan(&wasArchived, &previousLimit); err != nil {
			if errors.Is(err, sql.ErrNoRows) {
				return ErrNotFound
			}
			return err
		}
		if validated.ActiveTaskLimit != nil {
			var admin bool
			if err := tx.QueryRowContext(ctx, `SELECT EXISTS(SELECT 1 FROM actors a
                JOIN workspace_memberships m ON m.actor_id=a.id
                WHERE a.id=? AND a.kind='human' AND a.disabled_at IS NULL AND m.role IN ('owner','admin'))`, actorID).Scan(&admin); err != nil {
				return err
			}
			if !admin {
				return forbidden("changing capacity requires a workspace administrator")
			}
		}
		archived := wasArchived
		if validated.Archived != nil {
			archived = *validated.Archived
		}
		var archivedValue any
		if archived {
			archivedValue = updated
		}
		checklistPolicy := current.ChecklistCompletionPolicy
		if checklistPolicy == "" {
			checklistPolicy = "warn"
		}
		if validated.ChecklistCompletionPolicy != nil {
			checklistPolicy = *validated.ChecklistCompletionPolicy
		}
		query := `UPDATE projects SET key=?, slug=?, name=?, description=?, color=?, favorite=?, archived_at=?, checklist_completion_policy=?, active_task_limit=coalesce(?,active_task_limit), version=version+1, updated_at=? WHERE id=?`
		args := []any{key, slug, name, description, color, boolInt(favorite), archivedValue, checklistPolicy, validated.ActiveTaskLimit, updated, current.ID}
		if expected != nil {
			query += ` AND version=?`
			args = append(args, *expected)
		}
		result, err := tx.ExecContext(ctx, query, args...)
		if err != nil {
			if strings.Contains(strings.ToLower(err.Error()), "unique") {
				return &Error{Kind: ErrAlreadyExists, Message: "project key or slug already exists"}
			}
			return err
		}
		count, _ := result.RowsAffected()
		if count == 0 {
			if expected != nil {
				var currentVersion int64
				if versionErr := tx.QueryRowContext(ctx, `SELECT version FROM projects WHERE id=?`, current.ID).Scan(&currentVersion); errors.Is(versionErr, sql.ErrNoRows) {
					return ErrNotFound
				} else if versionErr != nil {
					return versionErr
				}
				return conflict("project has changed", map[string]any{"project_id": current.ID, "expected_version": *expected, "current_version": currentVersion})
			}
			return ErrNotFound
		}
		if wasArchived && !archived {
			if err := checkUnarchivedProjectAgentClaimsTx(ctx, tx, current.ID); err != nil {
				return err
			}
		}
		returnEvent := map[string]any{"key": key, "slug": slug, "name": name, "archived": archived, "checklist_completion_policy": checklistPolicy, "version": current.Version + 1}
		if validated.ActiveTaskLimit != nil {
			returnEvent["previous_active_task_limit"] = previousLimit
			returnEvent["active_task_limit"] = *validated.ActiveTaskLimit
			returnEvent["capacity_reason"] = strings.TrimSpace(*validated.CapacityReason)
		}
		_, err = insertEvent(ctx, tx, "project.updated", actorID, current.ID, "", returnEvent)
		return err
	})
	if err != nil {
		return Project{}, err
	}
	return s.GetProject(ctx, current.ID)
}
