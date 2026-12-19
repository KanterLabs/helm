package store

import (
	"context"
	"database/sql"
	"database/sql/driver"
	"errors"
)

// Shared write-transaction entrypoints. Every store mutation that writes an
// event runs through withTx, withImmediateTx or withImmediateDependencyTx;
// after a successful commit each one wakes the neglect-signal projector
// (docs/FOCUS_NEGLECT_SIGNAL_PLAN.md D4). The wake is a non-blocking signal
// sent only after COMMIT returns, so the projector always sees the write and a
// writer is never delayed or failed by it. Writes from another process are
// found by the projector's ticker instead.

// dependencySQL is implemented by *sql.DB, *sql.Tx, and *sql.Conn. Dependency
// mutations use a dedicated *sql.Conn so they can explicitly issue
// BEGIN IMMEDIATE before any graph validation read.
type dependencySQL interface {
	ExecContext(context.Context, string, ...any) (sql.Result, error)
	QueryContext(context.Context, string, ...any) (*sql.Rows, error)
	QueryRowContext(context.Context, string, ...any) *sql.Row
}

// A scoped Store routes validation, writes and response hydration through one
// writer. Nested domain operations use savepoints so a partial bulk operation
// can discard only a failed item. A lost savepoint invalidates the whole
// request, even when an item error would normally be included in a 200 reply.
type mutationWriter struct {
	tx      *sql.Tx
	failed  error
	onAbort []func()
}

func (s *Store) sql() dependencySQL {
	if s.writer != nil {
		return s.writer.tx
	}
	return s.DB
}

// readSnapshot borrows the request's writer when available, so page and
// admission projections observe uncommitted rows without leasing a second
// connection. Only an independently opened transaction needs closing.
func (s *Store) readSnapshot(ctx context.Context) (dependencySQL, func(), error) {
	if s.writer != nil {
		return s.writer.tx, func() {}, nil
	}
	tx, err := s.DB.BeginTx(ctx, &sql.TxOptions{ReadOnly: true})
	if err != nil {
		return nil, nil, err
	}
	return tx, func() { _ = tx.Rollback() }, nil
}

// WithMutation serializes the authoritative replay check with all domain
// effects and the receipt. The callback must use only the supplied Store and
// must not retain it. Read transactions on other connections stay deferred.
func (s *Store) WithMutation(ctx context.Context, fn func(*Store) error) error {
	if s.writer != nil {
		return s.writer.savepoint(ctx, func(*sql.Tx) error { return fn(s) })
	}
	conn, err := s.DB.Conn(ctx)
	if err != nil {
		return err
	}
	defer conn.Close()
	tx, err := conn.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	// SQLite's default BEGIN is deferred. A zero-row UPDATE takes the writer
	// lock without reading a prior snapshot, allocating pages or firing triggers.
	if _, err = tx.ExecContext(ctx, `UPDATE idempotency_keys SET key=key WHERE 0`); err != nil {
		return err
	}
	scoped := &Store{DB: s.DB, writer: &mutationWriter{tx: tx}, evaluationClock: s.evaluationClock, observeQuery: s.observeQuery}
	// Unpublished files are owned by this request until COMMIT starts.
	// Leave ambiguous COMMIT results for the existing attachment reconciler.
	defer scoped.writer.abortFrom(0)
	if err = fn(scoped); err != nil {
		return err
	}
	if scoped.writer.failed != nil {
		return scoped.writer.failed
	}
	scoped.writer.onAbort = nil
	if err = tx.Commit(); err != nil {
		// SQLite can leave the physical transaction open on COMMIT failure.
		// A sql.Tx is already closed here, so discard its leased connection.
		_ = conn.Raw(func(any) error { return driver.ErrBadConn })
		return err
	}
	s.afterCommit()
	return nil
}

func (w *mutationWriter) abortFrom(start int) {
	for i := len(w.onAbort) - 1; i >= start; i-- {
		w.onAbort[i]()
	}
	w.onAbort = w.onAbort[:start]
}

func (w *mutationWriter) savepoint(ctx context.Context, fn func(*sql.Tx) error) error {
	if w.failed != nil {
		return w.failed
	}
	if _, err := w.tx.ExecContext(ctx, `SAVEPOINT helm_operation`); err != nil {
		w.failed = err
		return err
	}
	start := len(w.onAbort)
	opErr := fn(w.tx)
	if opErr != nil {
		w.abortFrom(start)
		if _, err := w.tx.ExecContext(ctx, `ROLLBACK TO helm_operation`); err != nil {
			w.failed = errors.Join(opErr, err)
			return w.failed
		}
	}
	if _, err := w.tx.ExecContext(ctx, `RELEASE helm_operation`); err != nil {
		w.failed = errors.Join(opErr, err)
		return w.failed
	}
	return opErr
}

func (s *Store) withTx(ctx context.Context, fn func(*sql.Tx) error) error {
	if s.writer != nil {
		return s.writer.savepoint(ctx, fn)
	}
	tx, err := s.DB.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	if err := fn(tx); err != nil {
		_ = tx.Rollback()
		return err
	}
	if err := tx.Commit(); err != nil {
		return err
	}
	s.afterCommit()
	return nil
}

// withImmediateDependencyTx is the dependency-specific transaction entrypoint.
// database/sql's ordinary BeginTx starts a deferred transaction, which would
// let opposing cycle checks both read the same pre-write graph and then race
// at insertion. A dedicated connection and BEGIN IMMEDIATE establish the
// serialization point before the first validation read.
func (s *Store) withImmediateDependencyTx(ctx context.Context, fn func(dependencySQL) error) error {
	if s.writer != nil {
		return s.writer.savepoint(ctx, func(tx *sql.Tx) error { return fn(tx) })
	}
	if err := s.immediateTx(ctx, fn); err != nil {
		return err
	}
	s.afterCommit()
	return nil
}

// withImmediateTx is the shared immediate-writer transaction entrypoint for
// bounded mutations that must validate task state before their first write.
// It uses the same dedicated-connection implementation as dependency graph
// mutations while keeping the dependency-specific helper name available to
// its existing callers.
func (s *Store) withImmediateTx(ctx context.Context, fn func(dependencySQL) error) error {
	return s.withImmediateDependencyTx(ctx, fn)
}

// immediateTx runs fn in a BEGIN IMMEDIATE transaction on a dedicated
// connection without waking the projector. The projector writes its own rows
// through it so its commits do not wake itself.
func (s *Store) immediateTx(ctx context.Context, fn func(dependencySQL) error) (retErr error) {
	conn, err := s.DB.Conn(ctx)
	if err != nil {
		return err
	}
	defer conn.Close()
	if _, err := conn.ExecContext(ctx, `BEGIN IMMEDIATE`); err != nil {
		return err
	}
	committed := false
	defer func() {
		if committed {
			return
		}
		// Preserve the original function/commit error. Rollback is best effort;
		// the connection is closed immediately afterwards and returned to the
		// pool only once SQLite has had a chance to unwind the transaction.
		_, _ = conn.ExecContext(context.Background(), `ROLLBACK`)
	}()
	if err := fn(conn); err != nil {
		return err
	}
	if _, err := conn.ExecContext(ctx, `COMMIT`); err != nil {
		return err
	}
	committed = true
	return nil
}

// afterCommit wakes the attached projector, if any. It never blocks.
func (s *Store) afterCommit() {
	if projector := s.activitySignal.Load(); projector != nil {
		projector.Wake()
	}
}
