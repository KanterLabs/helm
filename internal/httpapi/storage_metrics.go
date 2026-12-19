package httpapi

import (
	"context"
	"fmt"
	"strings"
	"sync"
	"time"
)

// Physical table scans are for private metrics only, never readiness. Keep
// the database work off the request-counter mutex, coalesce concurrent
// scrapes and bound both the scan frequency and the query duration.
const tableSampleInterval = 5 * time.Minute

type databaseTableSnapshot struct {
	Sampled time.Time
	Bytes   map[string]int64
}

type tableSampleCache struct {
	mu     sync.Mutex
	sample databaseTableSnapshot
}

type workQueueSnapshot struct {
	Known                           bool
	Reviews, Waiting, Continuations int64
	Reminded, Overdue               int64
	OldestDueSeconds                int64
	Deliveries                      map[string]int
	OldestDeliverySeconds           int64
}

func (s *Server) collectPressure(ctx context.Context, snapshot *databaseMetricSnapshot) {
	if s.Store == nil || s.Store.DB == nil || !snapshot.CapacityKnown {
		return
	}
	ctx, cancel := context.WithTimeout(ctx, time.Second)
	defer cancel()
	work := &snapshot.Work
	work.Known = s.Store.DB.QueryRowContext(ctx, `SELECT
 (SELECT count(*) FROM work_requests WHERE resolved_at IS NULL AND kind='review'),
 (SELECT count(*) FROM work_requests WHERE resolved_at IS NULL AND kind='waiting'),
 (SELECT count(*) FROM work_requests WHERE resolved_at IS NULL AND kind='continuation'),
 (SELECT count(*) FROM work_claim_deadlines WHERE reminded_at IS NOT NULL),
 (SELECT count(*) FROM work_claim_deadlines WHERE reminded_at IS NULL AND julianday(deadline)<=julianday('now')),
 (SELECT coalesce(max(0,unixepoch('now')-unixepoch(min(deadline))),0) FROM work_claim_deadlines WHERE reminded_at IS NULL AND julianday(deadline)<=julianday('now'))`).Scan(
		&work.Reviews, &work.Waiting, &work.Continuations, &work.Reminded, &work.Overdue, &work.OldestDueSeconds) == nil
	if s.externalAlertConfig().Requested {
		if summary, err := s.Store.ExternalAlertSummary(ctx); err == nil {
			work.Deliveries = summary.Counts
			work.OldestDeliverySeconds = summary.OldestWaitingSeconds
		}
	}
	cache := &s.metricsValue().tableCache
	cache.mu.Lock()
	defer cache.mu.Unlock()
	if time.Since(cache.sample.Sampled) >= tableSampleInterval {
		cache.sample = databaseTableSnapshot{Sampled: time.Now()}
		rows, err := s.Store.DB.QueryContext(ctx, `SELECT name,pgsize FROM dbstat WHERE aggregate=1
 AND name IN ('idempotency_keys','events','notifications','task_agent_work_history')`)
		if err == nil {
			defer rows.Close()
			measured := make(map[string]int64, 4)
			for rows.Next() {
				var table string
				var size int64
				if err = rows.Scan(&table, &size); err != nil {
					break
				}
				measured[table] = size
			}
			if err == nil && rows.Err() == nil {
				cache.sample.Bytes = measured
			}
		}
	}
	snapshot.Tables = cache.sample
}

func renderPressure(output *strings.Builder, database databaseMetricSnapshot) {
	gauge := func(name, help string, value int64) {
		fmt.Fprintf(output, "# HELP %s %s\n# TYPE %s gauge\n%s %d\n", name, help, name, name, value)
	}
	known := func(condition bool) int64 {
		if condition {
			return 1
		}
		return 0
	}
	gauge("helm_database_capacity_known", "Whether SQLite page and WAL measurements are available.", known(database.CapacityKnown))
	if database.CapacityKnown {
		gauge("helm_database_reusable_pages", "Allocated pages available for reuse.", database.ReusablePages)
		gauge("helm_database_available_pages", "Unallocated and reusable pages below the effective cap.", max(0, database.MaxPageCount-database.PageCount)+database.ReusablePages)
	}
	if fs := database.Filesystem; fs.Applicable && fs.Err == nil {
		gauge("helm_database_disk_available_bytes", "Bytes available on the database filesystem.", fs.AvailableBytes)
	}
	if len(database.Tables.Bytes) > 0 {
		gauge("helm_database_table_sample_timestamp_seconds", "Last successful table size sample.", database.Tables.Sampled.Unix())
		output.WriteString("# HELP helm_database_table_bytes SQLite table allocation excluding secondary indexes.\n# TYPE helm_database_table_bytes gauge\n")
		for _, name := range []string{"idempotency_keys", "events", "notifications", "task_agent_work_history"} {
			if size, ok := database.Tables.Bytes[name]; ok {
				fmt.Fprintf(output, "helm_database_table_bytes{table=%q} %d\n", name, size)
			}
		}
	}
	if work := database.Work; work.Known {
		output.WriteString("# HELP helm_work_requests_open Open requests by kind.\n# TYPE helm_work_requests_open gauge\n")
		fmt.Fprintf(output, "helm_work_requests_open{kind=\"review\"} %d\nhelm_work_requests_open{kind=\"waiting\"} %d\nhelm_work_requests_open{kind=\"continuation\"} %d\n", work.Reviews, work.Waiting, work.Continuations)
		gauge("helm_work_claim_deadlines_reminded", "Current deadlines marked as reminded.", work.Reminded)
		gauge("helm_work_claim_deadlines_overdue", "Expired deadlines awaiting a reminder.", work.Overdue)
		gauge("helm_work_claim_reminder_lag_seconds", "Age of the oldest due reminder.", work.OldestDueSeconds)
	}
	if work := database.Work; work.Deliveries != nil {
		output.WriteString("# HELP helm_external_alert_deliveries Current delivery records by outcome.\n# TYPE helm_external_alert_deliveries gauge\n")
		for _, outcome := range []string{"pending", "delayed", "sending", "delivered", "suppressed", "uncertain", "exhausted"} {
			fmt.Fprintf(output, "helm_external_alert_deliveries{outcome=%q} %d\n", outcome, work.Deliveries[outcome])
		}
		gauge("helm_external_alert_oldest_waiting_seconds", "Age of the oldest unsent or in-flight alert.", work.OldestDeliverySeconds)
	}
}
