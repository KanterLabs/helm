package httpapi

import (
	"context"
	"fmt"
	"net/http"
	"strings"
	"testing"
)

// Force real SQLITE_FULL after the domain writes on a single writer. A
// partial response, leaked Location, retry hint, leaked row, tainted pooled
// writer, false-ready report or a duplicate after recovery all fail the test.
func TestStorageFullRollbackAndRecovery(t *testing.T) {
	server, data := testServer(t, "disabled")
	data.DB.SetMaxOpenConns(1)
	ctx := context.Background()
	project := request(t, server, http.MethodPost, "/api/v1/projects", map[string]string{"key": "CAP", "name": "Synthetic capacity"}, bulkHeaders("capacity-project"))
	if project.Code != 201 {
		t.Fatalf("project HTTP %d", project.Code)
	}
	if _, err := data.DB.ExecContext(ctx, `CREATE TABLE pressure(payload BLOB);
 CREATE TRIGGER fill_receipt BEFORE INSERT ON idempotency_keys
 BEGIN INSERT INTO pressure(payload) VALUES (zeroblob(4194304)); END;`); err != nil {
		t.Fatal(err)
	}
	var count, maxPages int
	if err := data.DB.QueryRowContext(ctx, "PRAGMA page_count").Scan(&count); err != nil {
		t.Fatal(err)
	}
	if err := data.DB.QueryRowContext(ctx, "PRAGMA max_page_count").Scan(&maxPages); err != nil {
		t.Fatal(err)
	}
	if _, err := data.DB.ExecContext(ctx, fmt.Sprintf("PRAGMA max_page_count=%d", count)); err != nil {
		t.Fatal(err)
	}
	create := func() (int, bool, bool) {
		result := request(t, server, http.MethodPost, "/api/v1/projects/CAP/tasks", map[string]string{"title": "Synthetic pressure"}, bulkHeaders("full-recovery"))
		return result.Code, strings.Contains(result.Body.String(), `"code":"storage_full"`), result.Header().Get("Retry-After") != "" || result.Header().Get("Location") != ""
	}
	code, full, hint := create()
	var tasks int
	if err := data.DB.QueryRowContext(ctx, "SELECT count(*) FROM tasks").Scan(&tasks); err != nil {
		t.Fatal(err)
	}
	t.Logf("full HTTP %d leaked_effects=%d capacity_error=%v header_leaked=%v", code, tasks, full, hint)
	if code != 507 || !full || hint || tasks != 0 {
		t.Fail()
	}
	if _, err := data.DB.ExecContext(ctx, fmt.Sprintf("PRAGMA max_page_count=%d; DROP TRIGGER fill_receipt", maxPages)); err != nil {
		t.Fatal(err)
	}
	for range 2 {
		if code, _, _ := create(); code != 201 {
			t.Fatalf("recovery HTTP %d", code)
		}
	}
	if err := data.DB.QueryRowContext(ctx, "SELECT count(*) FROM tasks").Scan(&tasks); err != nil || tasks != 1 {
		t.Fatalf("recovered tasks=%d err=%v", tasks, err)
	}
	t.Logf("recovered tasks=%d", tasks)
	if err := data.DB.Close(); err != nil {
		t.Fatal(err)
	}
	report := server.readiness(ctx)
	if report.Ready || report.Checks["storage"].Status != "degraded" {
		t.Error("unavailable storage reported healthy")
	}
}
