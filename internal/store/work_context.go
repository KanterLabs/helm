package store

import (
	"context"
	"strings"
)

// Return only display details for people and agents eligible in this project.
// No contact data, grant lists or token metadata is part of this directory.
type AssigneeOption struct {
	ID   string `json:"id"`
	Name string `json:"name"`
	Kind string `json:"kind"`
}

const eligibleActorSQL = `a.disabled_at IS NULL AND (
 (a.kind='agent' AND a.id NOT GLOB 'actor-?*-intake' AND (
 NOT EXISTS (SELECT 1 FROM actor_projects ap WHERE ap.actor_id=a.id)
 OR EXISTS (SELECT 1 FROM actor_projects ap WHERE ap.actor_id=a.id AND ap.project_id=?)))
 OR (a.kind='human' AND EXISTS (SELECT 1 FROM workspace_memberships wm WHERE wm.actor_id=a.id
 AND (wm.role IN ('owner','admin') OR EXISTS (SELECT 1 FROM project_memberships pm WHERE pm.actor_id=a.id AND pm.project_id=?)))))`

// Assignment does not grant access. Existing clients may assign by ID across
// project boundaries, while the human directory only discovers local members.
func checkAssignment(ctx context.Context, tx dependencySQL, id string, previous *string) error {
	if id == "" || previous != nil && *previous == id {
		return nil
	}
	var ok bool
	if err := tx.QueryRowContext(ctx, `SELECT EXISTS(SELECT 1 FROM actors WHERE id=? AND disabled_at IS NULL AND id NOT GLOB 'actor-?*-intake')`, id).Scan(&ok); err != nil {
		return err
	}
	if !ok {
		return invalid("choose an enabled assignee", nil)
	}
	return nil
}

func (s *Store) Assignees(ctx context.Context, projectID, q, current string) ([]AssigneeOption, error) {
	rows, err := s.sql().QueryContext(ctx, `SELECT a.id,a.name,a.kind FROM actors a WHERE `+eligibleActorSQL+
		` AND (a.id=? OR instr(lower(a.name),lower(?))>0) ORDER BY a.id=? DESC,a.kind DESC,lower(a.name),a.id LIMIT 51`, projectID, projectID, current, strings.TrimSpace(q), current)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []AssigneeOption{}
	for rows.Next() {
		var a AssigneeOption
		if err := rows.Scan(&a.ID, &a.Name, &a.Kind); err != nil {
			return nil, err
		}
		out = append(out, a)
	}
	return out, rows.Err()
}

type WorkFocus struct {
	Version   int    `json:"version"`
	ID        string `json:"id"`
	ProjectID string `json:"project_id"`
	Name      string `json:"name"`
	Status    string `json:"status"`
}

type WorkContext struct {
	Columns []Column    `json:"columns"`
	Focus   []WorkFocus `json:"focus"`
}

func visibleWorkProjects(ids []string) (string, []any) {
	clause := "SELECT id FROM projects WHERE archived_at IS NULL"
	var args []any
	if ids != nil {
		if len(ids) == 0 {
			return clause + " AND 0", args
		}
		clause += " AND id IN (" + strings.TrimSuffix(strings.Repeat("?,", len(ids)), ",") + ")"
		for _, id := range ids {
			args = append(args, id)
		}
	}
	return clause, args
}

// All project selectors can be populated in two reads, regardless of project count.
func (s *Store) WorkContext(ctx context.Context, ids []string) (WorkContext, error) {
	out := WorkContext{Columns: []Column{}, Focus: []WorkFocus{}}
	scope, args := visibleWorkProjects(ids)
	rows, err := s.sql().QueryContext(ctx, columnSelect+" WHERE archived_at IS NULL AND project_id IN ("+scope+") ORDER BY project_id,position,id", args...)
	if err != nil {
		return out, err
	}
	defer rows.Close()
	for rows.Next() {
		c, err := columnFromRow(rows)
		if err != nil {
			return out, err
		}
		out.Columns = append(out.Columns, c)
	}
	if err = rows.Err(); err != nil {
		return out, err
	}
	releases, err := s.sql().QueryContext(ctx, `SELECT version,id,project_id,name,CASE WHEN released_at IS NULL THEN 'planned' ELSE 'released' END FROM releases WHERE project_id IN (`+scope+`) ORDER BY released_at IS NOT NULL,lower(name),id`, args...)
	if err != nil {
		return out, err
	}
	defer releases.Close()
	for releases.Next() {
		var f WorkFocus
		if err := releases.Scan(&f.Version, &f.ID, &f.ProjectID, &f.Name, &f.Status); err != nil {
			return out, err
		}
		out.Focus = append(out.Focus, f)
	}
	return out, releases.Err()
}
