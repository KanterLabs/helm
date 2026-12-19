package store

import (
	"context"
	"database/sql"
	"errors"
	"strconv"
	"strings"
)

// Keep project authorization under the same transaction as admission. The
// token and actor project lists independently cap the token's access.
func authorizeAgentAdmission(ctx context.Context, q dependencySQL, projectID, actorID, tokenID string) (bool, error) {
	var canRead bool
	err := q.QueryRowContext(ctx, `SELECT EXISTS (SELECT 1 FROM json_each(k.scopes) WHERE value='tasks:read')
		FROM tokens k JOIN actors a ON a.id=k.actor_id
		JOIN projects p ON p.id=?
		WHERE k.id=? AND a.id=? AND a.kind='agent' AND a.disabled_at IS NULL
		AND (k.expires_at IS NULL OR julianday(k.expires_at)>julianday('now'))
		AND EXISTS (SELECT 1 FROM json_each(k.scopes) WHERE value='tasks:write')
		AND EXISTS (SELECT 1 FROM json_each(k.scopes) WHERE value='tasks:claim')
		AND (json_array_length(k.project_ids)=0 OR EXISTS (SELECT 1 FROM json_each(k.project_ids) WHERE value=p.id))
		AND (NOT EXISTS (SELECT 1 FROM actor_projects ap WHERE ap.actor_id=a.id)
			OR EXISTS (SELECT 1 FROM actor_projects ap WHERE ap.actor_id=a.id AND ap.project_id=p.id))`, projectID, tokenID, actorID).Scan(&canRead)
	if errors.Is(err, sql.ErrNoRows) {
		return false, forbidden("an authorized agent token for this project is required")
	}
	return canRead, err
}

func checkAdmissionProject(ctx context.Context, q dependencySQL, projectID string) error {
	var archived bool
	if err := q.QueryRowContext(ctx, `SELECT archived_at IS NOT NULL FROM projects WHERE id=?`, projectID).Scan(&archived); err != nil {
		return err
	}
	if archived {
		return &Error{Kind: ErrAgentTaskNotEligible, Message: "reopen the project before admitting work", Details: map[string]any{"reason": "archived"}}
	}
	return nil
}

type agentAdmissionCandidate struct {
	ID, Key, ColumnID, ColumnName, State, Assignee, ClaimedBy, Priority, Title string
	Position                                                                   float64
	Completed, Archived, Released, Unmet, ClaimActive, Awaiting, Capture       bool
}

// Pending decisions remain authoritative even if creation is temporarily
// disabled. Continuations are handoffs and may be taken over.
const admissionAwaitingDecision = `EXISTS(SELECT 1 FROM work_requests wr
    WHERE wr.task_id=t.id AND wr.kind IN ('review','waiting') AND wr.resolved_at IS NULL)`

// Explain the effect of finishing the last open prerequisite without
// overriding the prerequisite's own priority.
const admissionUnlocksUrgent = `EXISTS(SELECT 1 FROM task_dependencies edge
    JOIN tasks next ON next.id=edge.task_id AND next.project_id=t.project_id
    JOIN columns nc ON nc.id=next.column_id AND nc.archived_at IS NULL
    LEFT JOIN releases nr ON nr.id=next.release_id
    WHERE edge.prerequisite_task_id=t.id AND next.deleted_at IS NULL AND next.completed_at IS NULL
    AND next.priority='urgent' AND nr.released_at IS NULL AND nc.semantic_state<>'completed'
    AND NOT EXISTS(SELECT 1 FROM task_dependencies other
        JOIN tasks pre ON pre.id=other.prerequisite_task_id AND pre.deleted_at IS NULL
        JOIN columns pc ON pc.id=pre.column_id
        WHERE other.task_id=next.id AND pre.id<>t.id AND (pre.completed_at IS NULL OR pc.semantic_state<>'completed')))`

const admissionUnmetPrerequisites = `EXISTS (SELECT 1 FROM task_dependencies d
	JOIN tasks prerequisite ON prerequisite.id=d.prerequisite_task_id
	JOIN columns prerequisite_column ON prerequisite_column.id=prerequisite.column_id
	WHERE d.task_id=t.id AND prerequisite.project_id=t.project_id AND prerequisite.deleted_at IS NULL
	AND (prerequisite.completed_at IS NULL OR prerequisite_column.semantic_state<>'completed'))`

const admissionActiveClaim = `(t.claimed_by IS NOT NULL AND COALESCE(julianday(t.claim_expires_at)>julianday('now'),0))`

func readAgentAdmissionCandidate(ctx context.Context, q dependencySQL, projectID, reference string) (agentAdmissionCandidate, error) {
	var c agentAdmissionCandidate
	// Use the unique project/number index or primary key. Verify the entire
	// key as well so a number from another project never resolves here.
	var number int64
	if i := strings.LastIndexByte(reference, '-'); i > 0 {
		number, _ = strconv.ParseInt(reference[i+1:], 10, 64)
	}
	err := q.QueryRowContext(ctx, `SELECT t.id, p.key || '-' || t.number, t.column_id, c.name, c.semantic_state,
		COALESCE(t.assignee_id,''), COALESCE(t.claimed_by,''), t.position, t.completed_at IS NOT NULL,
		(c.archived_at IS NOT NULL OR p.archived_at IS NOT NULL), r.released_at IS NOT NULL,
		`+admissionUnmetPrerequisites+`, `+admissionActiveClaim+`, t.priority, t.title, `+admissionAwaitingDecision+`, t.agent_capture_pending
		FROM tasks t JOIN projects p ON p.id=t.project_id JOIN columns c ON c.id=t.column_id
		LEFT JOIN releases r ON r.id=t.release_id
		WHERE p.id=? AND t.deleted_at IS NULL AND (t.id=? OR
		 (t.project_id=? AND t.number=? AND lower(p.key || '-' || t.number)=lower(?)))
		LIMIT 1`, projectID, reference, projectID, number, reference).
		Scan(&c.ID, &c.Key, &c.ColumnID, &c.ColumnName, &c.State, &c.Assignee, &c.ClaimedBy, &c.Position,
			&c.Completed, &c.Archived, &c.Released, &c.Unmet, &c.ClaimActive, &c.Priority, &c.Title, &c.Awaiting, &c.Capture)
	if errors.Is(err, sql.ErrNoRows) {
		return agentAdmissionCandidate{}, notFound("task not found in this project")
	}
	return c, err
}

func candidateBlocker(task agentAdmissionCandidate, actorID string) (string, string) {
	switch {
	case task.Completed:
		return "completed", "reopen the completed task before resuming it"
	case task.Archived:
		return "archived", "restore the project and column before resuming this task"
	case task.Released:
		return "frozen_focus", "reopen the released Focus before resuming this task"
	case task.Assignee != "" && task.Assignee != actorID:
		return "assigned_elsewhere", "this task is assigned to another actor"
	case task.Unmet:
		return "unmet_prerequisite", "finish this task's open prerequisites first"
	case task.Awaiting:
		return "awaiting_decision", "resolve the pending decision before resuming this task"
	case task.State != "active" && task.State != "ready" && task.State != "backlog":
		return "blocked", "move the task out of its blocked state before resuming"
	}
	return "", ""
}

func checkAgentAdmissionCandidate(ctx context.Context, q dependencySQL, task agentAdmissionCandidate, actorID string) error {
	details := map[string]any{"task_keys": []string{task.Key}}
	if reason, message := candidateBlocker(task, actorID); reason != "" {
		details["reason"] = reason
		return &Error{Kind: ErrAgentTaskNotEligible, Message: message, Details: details}
	}
	if !task.ClaimActive {
		return nil
	}
	if task.ClaimedBy != actorID {
		return &Error{Kind: ErrClaimUnavailable, Message: "another actor already owns an active claim on this task", Details: details}
	}
	// A pre-admission claim has no session receipt and can be adopted by its
	// actor. A bound live claim can only be replayed with its original key.
	var bound bool
	if err := q.QueryRowContext(ctx, `SELECT EXISTS(SELECT 1`+agentAdmissionJoin+`
		WHERE t.id=? AND a.actor_id=? AND `+liveAgentAdmission+`)`, task.ID, actorID).Scan(&bound); err != nil {
		return err
	}
	if bound {
		return &Error{Kind: ErrAgentSessionInUse, Message: "the existing admission is still held; use its original receipt or wait for its release", Details: details}
	}
	return nil
}

func findAgentAdmissionDuplicates(ctx context.Context, q dependencySQL, projectID, title, excludeID string) ([]string, error) {
	rows, err := q.QueryContext(ctx, `SELECT p.key || '-' || t.number FROM tasks t
		JOIN projects p ON p.id=t.project_id JOIN columns c ON c.id=t.column_id
		WHERE p.id=? AND p.archived_at IS NULL AND c.archived_at IS NULL AND t.deleted_at IS NULL
		AND t.completed_at IS NULL AND c.semantic_state<>'completed' AND lower(trim(t.title))=lower(trim(?)) AND t.id<>?
		ORDER BY t.number LIMIT 10`, projectID, title, excludeID)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	keys := make([]string, 0)
	for rows.Next() {
		var key string
		if err := rows.Scan(&key); err != nil {
			return nil, err
		}
		keys = append(keys, key)
	}
	return keys, rows.Err()
}

type AgentAdmissionSuggestion struct {
	owned           bool
	Priority        string `json:"priority,omitempty"`
	Recommendation  string `json:"recommendation,omitempty"`
	UnlocksUrgent   bool   `json:"unlocks_urgent,omitempty"`
	ID              string `json:"id"`
	Key             string `json:"key"`
	Title           string `json:"title"`
	NextAction      string `json:"next_action,omitempty"`
	FinishCondition string `json:"finish_condition,omitempty"`
}

type AgentAdmissionEligibility struct {
	Tasks []AgentAdmissionSuggestion `json:"tasks"`
}

func (s *Store) AgentAdmissionEligibility(ctx context.Context, projectID, actorID, tokenID string) (AgentAdmissionEligibility, error) {
	tx, release, err := s.readSnapshot(ctx)
	if err != nil {
		return AgentAdmissionEligibility{}, err
	}
	defer release()
	canRead, err := authorizeAgentAdmission(ctx, tx, projectID, actorID, tokenID)
	if err != nil {
		return AgentAdmissionEligibility{}, err
	}
	if !canRead {
		return AgentAdmissionEligibility{}, forbidden("reading eligible tasks requires tasks:read")
	}
	if err := checkAdmissionProject(ctx, tx, projectID); err != nil {
		return AgentAdmissionEligibility{}, err
	}
	items, err := agentAdmissionSuggestions(ctx, tx, projectID, actorID, true, "")
	return AgentAdmissionEligibility{Tasks: items}, err
}

func agentEntryAvailability(ctx context.Context, q dependencySQL, projectID string) error {
	if err := checkProjectActiveCapacityTx(ctx, q, projectID, 1); err != nil {
		return err
	}
	_, err := agentAdmissionActiveColumn(ctx, q, projectID)
	return err
}

// Recovery of an already Active card does not consume a new board slot.
// Exclude live admissions even for the same agent. The POST checks the session under
// the writer lock before it grants a claim.
func agentAdmissionSuggestions(ctx context.Context, q dependencySQL, projectID, actorID string, reportCapacity bool, excludeTaskID string) ([]AgentAdmissionSuggestion, error) {
	projectCapacityErr := agentEntryAvailability(ctx, q, projectID)
	if projectCapacityErr != nil && !errors.Is(projectCapacityErr, ErrProjectCapacityReached) && !errors.Is(projectCapacityErr, ErrAgentTaskNotEligible) {
		return nil, projectCapacityErr
	}
	priorityPolicy := AgentPriorityEnabled(ctx)
	unlocksUrgent := "0"
	if priorityPolicy && reportCapacity {
		// This explanation is needed only for the public recommendation.
		unlocksUrgent = admissionUnlocksUrgent
	}
	order := `(t.assignee_id=?) DESC, (t.claimed_by=?) DESC, c.semantic_state='active' DESC,
        CASE t.priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END, t.number`
	if priorityPolicy {
		order = `COALESCE(t.assignee_id=? OR t.claimed_by=?,0) DESC,
            CASE t.priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END,
            c.semantic_state='active' DESC, t.number`
	}
	rows, err := q.QueryContext(ctx, `SELECT t.id, p.key || '-' || t.number, t.title,
		COALESCE(NULLIF(admission.next_action,''), work.next_action, ''), COALESCE(admission.finish_condition, ''),
		COALESCE(t.assignee_id=? OR t.claimed_by=?,0), t.priority, c.semantic_state, `+unlocksUrgent+`
        FROM tasks t JOIN projects p ON p.id=t.project_id JOIN columns c ON c.id=t.column_id
		LEFT JOIN releases r ON r.id=t.release_id
		LEFT JOIN task_agent_admissions admission ON admission.task_id=t.id
		LEFT JOIN task_agent_work work ON work.task_id=t.id
		WHERE p.id=? AND p.archived_at IS NULL AND c.archived_at IS NULL AND t.deleted_at IS NULL AND t.completed_at IS NULL
		AND t.id<>? AND (c.semantic_state='active' OR (? AND c.semantic_state='ready' AND (NOT ? OR t.agent_capture_pending=0)))
		AND r.released_at IS NULL AND (t.assignee_id IS NULL OR t.assignee_id=?)
		AND (NOT `+admissionActiveClaim+` OR (t.claimed_by=? AND (admission.task_id IS NULL OR admission.ended_at IS NOT NULL)))
		AND NOT `+admissionUnmetPrerequisites+` AND NOT `+admissionAwaitingDecision+`
        ORDER BY `+order+` LIMIT 10`, actorID, actorID, projectID, excludeTaskID, projectCapacityErr == nil, priorityPolicy, actorID, actorID, actorID, actorID)
	if err != nil {
		return nil, err
	}
	items := make([]AgentAdmissionSuggestion, 0)
	for rows.Next() {
		var candidate AgentAdmissionSuggestion
		var state string
		if err := rows.Scan(&candidate.ID, &candidate.Key, &candidate.Title, &candidate.NextAction, &candidate.FinishCondition, &candidate.owned, &candidate.Priority, &state, &candidate.UnlocksUrgent); err != nil {
			rows.Close()
			return nil, err
		}
		if priorityPolicy {
			// An explicit unowned resume would fail until actionable owned
			// work is resolved. Never recommend a choice the writer rejects.
			if len(items) > 0 && items[0].owned && !candidate.owned {
				continue
			}
			candidate.Recommendation = "ready"
			if state == "active" {
				candidate.Recommendation = "recover_active"
			}
			if candidate.owned {
				candidate.Recommendation = "owned"
			}
		} else {
			candidate.Priority = ""
			candidate.UnlocksUrgent = false
		}
		items = append(items, candidate)
	}
	if err := rows.Close(); err != nil {
		return nil, err
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	if len(items) == 0 && reportCapacity && projectCapacityErr != nil {
		return nil, projectCapacityErr
	}
	return items, nil
}

func findAgentAdmissionOwnedCandidates(ctx context.Context, q dependencySQL, projectID, actorID, targetID string) ([]string, error) {
	candidates, err := agentAdmissionSuggestions(ctx, q, projectID, actorID, false, targetID)
	if err != nil {
		return nil, err
	}
	keys := make([]string, 0)
	for _, candidate := range candidates {
		if candidate.owned {
			keys = append(keys, candidate.Key)
		}
	}
	return keys, nil
}

func addProjectAdmissionConflictKeys(ctx context.Context, q dependencySQL, projectID, actorID string, err error) error {
	var typed *Error
	if !errors.Is(err, ErrProjectCapacityReached) || !errors.As(err, &typed) {
		return err
	}
	details, ok := typed.Details.(map[string]any)
	if !ok {
		return err
	}
	// At capacity only Active recovery is possible. Reuse the caller's
	// eligibility list so the refusal never suggests a held or blocked card.
	choices, readErr := agentAdmissionSuggestions(ctx, q, projectID, actorID, false, "")
	if readErr != nil {
		return readErr
	}
	keys := make([]string, 0, len(choices))
	for _, choice := range choices {
		keys = append(keys, choice.Key)
	}
	details["task_keys"] = keys
	return err
}
