package store

import (
	"context"
	"time"
)

const expiryBatchSize = 32

// A lease expires whether or not this process runs. This worker only records
// the transition and sends one reminder per generation. It never moves cards.
func (s *Store) RunWorkReminders(ctx context.Context, report func(error)) {
	timer := time.NewTimer(0)
	defer timer.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-timer.C:
			count, err := s.reconcileWorkDeadlines(ctx)
			if err != nil && ctx.Err() == nil {
				report(err)
			}
			next := 15 * time.Second
			if count == expiryBatchSize && err == nil {
				next = 100 * time.Millisecond
			}
			timer.Reset(next)
		}
	}
}

func (s *Store) reconcileWorkDeadlines(ctx context.Context) (int, error) {
	// No writer reservation on idle ticks.
	var due bool
	err := s.sql().QueryRowContext(ctx, `SELECT EXISTS(SELECT 1 FROM work_claim_deadlines WHERE reminded_at IS NULL AND julianday(deadline)<=julianday('now'))`).Scan(&due)
	if err != nil || !due {
		return 0, err
	}
	type expiry struct {
		task, project, actor, generation string
		active                           bool
	}
	var batch []expiry
	err = s.withImmediateTx(ctx, func(tx dependencySQL) error {
		rows, err := tx.QueryContext(ctx, `SELECT d.task_id,t.project_id,coalesce(t.claimed_by,''),d.generation,
    t.completed_at IS NULL AND t.deleted_at IS NULL AND p.archived_at IS NULL AND c.archived_at IS NULL
    AND c.semantic_state='active' AND t.claimed_by IS NOT NULL AND t.claim_expires_at IS d.deadline
    FROM work_claim_deadlines d JOIN tasks t ON t.id=d.task_id JOIN projects p ON p.id=t.project_id JOIN columns c ON c.id=t.column_id
    WHERE d.reminded_at IS NULL AND julianday(d.deadline)<=julianday('now')
    ORDER BY julianday(d.deadline),d.task_id LIMIT ?`, expiryBatchSize)
		if err != nil {
			return err
		}
		for rows.Next() {
			var item expiry
			if err = rows.Scan(&item.task, &item.project, &item.actor, &item.generation, &item.active); err != nil {
				rows.Close()
				return err
			}
			batch = append(batch, item)
		}
		rows.Close()
		if err = rows.Err(); err != nil {
			return err
		}
		for _, item := range batch {
			if _, err = tx.ExecContext(ctx, `UPDATE work_claim_deadlines SET reminded_at=? WHERE task_id=? AND generation=?`, now(), item.task, item.generation); err != nil {
				return err
			}
			if !item.active {
				continue
			}
			if _, err = insertEvent(ctx, tx, "work.expired", "", item.project, item.task, map[string]any{"claim_generation": item.generation}); err != nil {
				return err
			}
			if _, _, err = notifyWorkTx(ctx, tx, item.project, item.task, "", item.actor, "work.expired", item.generation, "expired"); err != nil {
				return err
			}
		}
		return nil
	})
	return len(batch), err
}
