package db

import (
	"context"
	"database/sql"
	"fmt"
	"path/filepath"
	"testing"
)

// A single successful PRAGMA on Open can conceal an unlimited second handle.
// A retained database can also have a different page size. Exercise every
// physical connection, force replacement and retain only aggregate values.
func TestPageBudgetAcrossWriterPoolAndReconnect(t *testing.T) {
	for _, size := range []int64{4096, 8192} {
		t.Run(fmt.Sprint(size), func(t *testing.T) {
			ctx := context.Background()
			path := filepath.Join(t.TempDir(), "pool.db")
			seed, err := sql.Open("sqlite", path)
			if err != nil {
				t.Fatal(err)
			}
			if _, err = seed.ExecContext(ctx, fmt.Sprintf("PRAGMA page_size=%d; CREATE TABLE fixture(i INTEGER)", size)); err != nil {
				t.Fatal(err)
			}
			if err = seed.Close(); err != nil {
				t.Fatal(err)
			}
			pool, err := Open(ctx, path)
			if err != nil {
				t.Fatal(err)
			}
			defer pool.Close()
			for round := range 2 {
				var leases []*sql.Conn
				for i := range pool.Stats().MaxOpenConnections {
					conn, err := pool.Conn(ctx)
					if err != nil {
						t.Fatal(err)
					}
					leases = append(leases, conn)
					var actual, ceiling int64
					if err := conn.QueryRowContext(ctx, "PRAGMA page_size").Scan(&actual); err != nil {
						t.Fatal(err)
					}
					if err := conn.QueryRowContext(ctx, "PRAGMA max_page_count").Scan(&ceiling); err != nil {
						t.Fatal(err)
					}
					if actual != size || ceiling*actual != sqliteMaxDatabaseBytes {
						t.Errorf("round=%d handle=%d page_bytes=%d ceiling=%d", round, i, actual, ceiling)
					}
				}
				pool.SetMaxIdleConns(0)
				for _, conn := range leases {
					if err := conn.Close(); err != nil {
						t.Fatal(err)
					}
				}
				pool.SetMaxIdleConns(len(leases))
				t.Logf("round=%d handles=%d expected_limit_bytes=%d", round, len(leases), sqliteMaxDatabaseBytes)
			}
		})
	}
}
