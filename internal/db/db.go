// Package db owns SQLite connection setup and schema migrations.
package db

import (
	"context"
	"database/sql"
	"fmt"
	_ "modernc.org/sqlite"
	"os"
	"path/filepath"
	"strings"
)

// Keep the database materially below the 16 GiB root volume. The page cap is
// derived from the actual page size so an existing database created with a
// non-default page size receives the same byte ceiling. The WAL limit and
// autocheckpoint leave additional headroom for transient write-ahead frames.
const (
	sqliteTargetPageSize         int64 = 4096
	sqliteMaxDatabaseBytes       int64 = 512 << 20 // 512 MiB
	sqliteMaxWALBytes            int64 = 64 << 20  // 64 MiB
	sqliteWALAutocheckpointPages       = 1000
)

// Open opens a SQLite database with the pragmas required by the application.
// SQLite serializes writes, while WAL permits readers to continue during a
// write. The busy timeout is also present in the DSN so it applies to every
// pooled connection, not just the first one.
func Open(ctx context.Context, path string) (*sql.DB, error) {
	if strings.TrimSpace(path) == "" {
		path = "roadmap.db"
	}
	if path != ":memory:" && !strings.HasPrefix(path, "file:") {
		if err := ensureParent(path); err != nil {
			return nil, err
		}
		path = "file:" + path
	}
	if path == ":memory:" {
		// A named shared in-memory database survives across pooled connections.
		path = "file:helm-memory?mode=memory&cache=shared"
	}
	if !strings.Contains(path, "?") {
		path += "?"
	} else {
		path += "&"
	}
	path += fmt.Sprintf("_pragma=busy_timeout(5000)&_pragma=page_size(%d)&_pragma=foreign_keys(1)&_pragma=journal_mode(WAL)&_pragma=synchronous(NORMAL)&_pragma=journal_size_limit(%d)&_pragma=wal_autocheckpoint(%d)", sqliteTargetPageSize, sqliteMaxWALBytes, sqliteWALAutocheckpointPages)

	// max_page_count belongs to a physical SQLite connection. Probe the
	// retained database's page size once, then install the limit in the DSN
	// for every pooled handle, including connections opened after a failure.
	maxPages, err := sqlitePageBudget(ctx, path)
	if err != nil {
		return nil, err
	}
	path += fmt.Sprintf("&_pragma=max_page_count(%d)", maxPages)
	database, err := sql.Open("sqlite", path)
	if err != nil {
		return nil, fmt.Errorf("open sqlite: %w", err)
	}
	// A small pool is enough for this single-process service and avoids a
	// thundering herd of writers. WAL still allows independent read queries.
	database.SetMaxOpenConns(8)
	database.SetMaxIdleConns(8)
	database.SetConnMaxLifetime(0)

	if err := database.PingContext(ctx); err != nil {
		database.Close()
		return nil, fmt.Errorf("ping sqlite: %w", err)
	}
	// Keep these explicit as well as in the DSN. Some SQLite-compatible
	// drivers only apply URI pragmas when a connection is first created.
	for _, pragma := range []string{
		"PRAGMA busy_timeout = 5000",
		"PRAGMA foreign_keys = ON",
		fmt.Sprintf("PRAGMA page_size = %d", sqliteTargetPageSize),
		"PRAGMA journal_mode = WAL",
		"PRAGMA synchronous = NORMAL",
		fmt.Sprintf("PRAGMA journal_size_limit = %d", sqliteMaxWALBytes),
		fmt.Sprintf("PRAGMA wal_autocheckpoint = %d", sqliteWALAutocheckpointPages),
	} {
		if _, err := database.ExecContext(ctx, pragma); err != nil {
			database.Close()
			return nil, fmt.Errorf("sqlite %s: %w", pragma, err)
		}
	}
	if err := Migrate(ctx, database); err != nil {
		database.Close()
		return nil, err
	}
	return database, nil
}

func sqlitePageBudget(ctx context.Context, dsn string) (int64, error) {
	probe, err := sql.Open("sqlite", dsn)
	if err != nil {
		return 0, fmt.Errorf("open sqlite page probe: %w", err)
	}
	defer probe.Close()
	var pageSize int64
	if err = probe.QueryRowContext(ctx, "PRAGMA page_size").Scan(&pageSize); err != nil {
		return 0, fmt.Errorf("sqlite page size: %w", err)
	}
	if pageSize <= 0 {
		return 0, fmt.Errorf("sqlite page size is invalid: %d", pageSize)
	}
	// Existing files above the target remain readable. SQLite cannot set the
	// cap below their current page count. Readiness reports the effective cap.
	return max(1, sqliteMaxDatabaseBytes/pageSize), nil
}

func ensureParent(path string) error {
	parent := filepath.Dir(path)
	if parent == "." || parent == "" {
		return nil
	}
	// MkdirAll is limited to the explicitly configured database parent.
	return os.MkdirAll(parent, 0o755)
}
