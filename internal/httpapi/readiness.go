package httpapi

// Database and filesystem checks shared by readiness and metrics.

import (
	"context"
	"database/sql"
	"database/sql/driver"
	"errors"
	"fmt"
	"math"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"github.com/KanterLabs/helm/internal/db"
)

const (
	readinessTimeout       = 2 * time.Second
	readinessMinFreeBytes  = int64(64 << 20)
	readinessLockWarn      = 250 * time.Millisecond
	readinessListLimit     = 16
	readinessStorageWALCap = int64(64 << 20)
)

type databaseMetricSnapshot struct {
	DatabaseBytes    int64
	WALBytes         int64
	WALCapacityBytes int64
	PageCount        int64
	ReusablePages    int64
	CapacityKnown    bool
	Filesystem       filesystemCapacity
	Tables           databaseTableSnapshot
	Work             workQueueSnapshot
	MaxPageCount     int64
	PageUsageRatio   float64
	OpenConnections  int
	WaitCount        int64
}

func (s *Server) collectDatabaseMetrics(ctx context.Context) databaseMetricSnapshot {
	snapshot := databaseMetricSnapshot{}
	if s == nil || s.Store == nil || s.Store.DB == nil {
		return snapshot
	}
	databasePath := databaseFilesystemPath(s.Cfg.DB)
	snapshot.Filesystem = inspectFilesystemCapacity(databasePath)
	// Pin all PRAGMAs to the same handle. In particular, max_page_count is
	// connection-local and should be sampled alongside that handle's page size.
	conn, err := s.Store.DB.Conn(ctx)
	if err != nil {
		return snapshot
	}
	defer conn.Close()
	var pageSize int64
	err = conn.QueryRowContext(ctx, `SELECT page_size,page_count,max_page_count,freelist_count,journal_size_limit
 FROM pragma_page_size,pragma_page_count,pragma_max_page_count,pragma_freelist_count,pragma_journal_size_limit`).Scan(
		&pageSize, &snapshot.PageCount, &snapshot.MaxPageCount, &snapshot.ReusablePages, &snapshot.WALCapacityBytes)
	if err == nil && pageSize > 0 && snapshot.PageCount > 0 && snapshot.PageCount <= math.MaxInt64/pageSize &&
		snapshot.MaxPageCount > 0 && snapshot.ReusablePages >= 0 && snapshot.ReusablePages <= snapshot.PageCount {
		snapshot.CapacityKnown = true
		snapshot.DatabaseBytes = snapshot.PageCount * pageSize
		snapshot.PageUsageRatio = boundedRatio(float64(snapshot.PageCount) / float64(snapshot.MaxPageCount))
	}
	if databasePath != "" {
		if info, statErr := os.Stat(databasePath + "-wal"); statErr == nil && info.Mode().IsRegular() {
			snapshot.WALBytes = info.Size()
		} else if !errors.Is(statErr, os.ErrNotExist) {
			snapshot.CapacityKnown = false
		}
		if actualSize := fileSize(databasePath); actualSize > snapshot.DatabaseBytes {
			snapshot.DatabaseBytes = actualSize
		}
	}
	stats := s.Store.DB.Stats()
	snapshot.OpenConnections = stats.OpenConnections
	snapshot.WaitCount = stats.WaitCount
	return snapshot
}

func nonNegativeInt64(value int64) int64 {
	if value < 0 {
		return 0
	}
	return value
}

func fileSize(name string) int64 {
	info, err := os.Stat(name)
	if err != nil || !info.Mode().IsRegular() || info.Size() < 0 {
		return 0
	}
	return info.Size()
}

func databaseFilesystemPath(value string) string {
	value = strings.TrimSpace(value)
	if value == "" || value == ":memory:" {
		return ""
	}
	if strings.HasPrefix(value, "file:") {
		value = strings.TrimPrefix(value, "file:")
		if index := strings.IndexByte(value, '?'); index >= 0 {
			value = value[:index]
		}
		if decoded, err := url.PathUnescape(value); err == nil {
			value = decoded
		}
	}
	if value == "" || value == ":memory:" || strings.Contains(value, "mode=memory") {
		return ""
	}
	return value
}

type readinessCheck struct {
	Status                string  `json:"status"`
	Message               string  `json:"message,omitempty"`
	LatencyMS             int64   `json:"latency_ms,omitempty"`
	LockLatencyMS         int64   `json:"lock_latency_ms,omitempty"`
	SchemaVersion         *int    `json:"schema_version,omitempty"`
	ExpectedSchemaVersion *int    `json:"expected_schema_version,omitempty"`
	MigrationState        string  `json:"migration_state,omitempty"`
	PendingCount          int     `json:"pending_count,omitempty"`
	UnknownCount          int     `json:"unknown_count,omitempty"`
	PendingVersions       []int   `json:"pending_versions,omitempty"`
	UnknownVersions       []int   `json:"unknown_versions,omitempty"`
	AvailableBytes        int64   `json:"available_bytes,omitempty"`
	RequiredFreeBytes     int64   `json:"required_free_bytes,omitempty"`
	Writable              *bool   `json:"writable,omitempty"`
	DatabaseBytes         int64   `json:"database_bytes,omitempty"`
	WALBytes              int64   `json:"wal_bytes,omitempty"`
	PageCount             int64   `json:"page_count,omitempty"`
	ReusablePages         *int64  `json:"reusable_pages,omitempty"`
	CapacityKnown         *bool   `json:"capacity_known,omitempty"`
	Warning               string  `json:"warning,omitempty"`
	MaxPageCount          int64   `json:"max_page_count,omitempty"`
	PageUsageRatio        float64 `json:"page_usage_ratio,omitempty"`
	JournalMode           string  `json:"journal_mode,omitempty"`
}

type readinessReport struct {
	Status   string                    `json:"status"`
	Service  string                    `json:"service"`
	Revision string                    `json:"revision,omitempty"`
	Ready    bool                      `json:"ready"`
	Checks   map[string]readinessCheck `json:"checks"`
}

func (s *Server) readiness(ctx context.Context) readinessReport {
	report := readinessReport{Status: "ok", Service: "helm", Ready: true, Checks: make(map[string]readinessCheck)}
	if s.Cfg.ReleaseSHA != "" {
		report.Revision = s.Cfg.ReleaseSHA
	}
	fail := func(name string, check readinessCheck) {
		report.Checks[name] = check
		if check.Status != "ok" {
			report.Status = "degraded"
			report.Ready = false
		}
	}

	databaseCheck := readinessCheck{Status: "ok"}
	if s.Store == nil || s.Store.DB == nil {
		databaseCheck.Status = "degraded"
		databaseCheck.Message = "database is unavailable"
		fail("database", databaseCheck)
	} else {
		started := time.Now()
		if err := s.Store.DB.PingContext(ctx); err != nil {
			databaseCheck.Status = "degraded"
			databaseCheck.Message = "database ping failed"
		} else {
			databaseCheck.LatencyMS = boundedMilliseconds(time.Since(started))
			lockStarted := time.Now()
			lockErr := acquireWriterLock(ctx, s.Store.DB)
			lockLatency := time.Since(lockStarted)
			databaseCheck.LockLatencyMS = boundedMilliseconds(lockLatency)
			s.metricsValue().recordDatabaseLock(lockLatency, lockErr)
			if lockErr != nil {
				databaseCheck.Status = "degraded"
				databaseCheck.Message = "database writer lock unavailable"
			} else if lockLatency >= readinessLockWarn {
				databaseCheck.Status = "degraded"
				databaseCheck.Message = "database writer lock is slow"
			}
		}
		fail("database", databaseCheck)
	}

	schemaCheck := readinessCheck{Status: "ok", MigrationState: "current"}
	var inspection db.SchemaInspection
	var inspectionErr error
	if s.Store == nil || s.Store.DB == nil {
		inspectionErr = errors.New("database unavailable")
	} else {
		inspection, inspectionErr = db.InspectSchema(ctx, s.Store.DB)
	}
	if inspectionErr != nil {
		schemaCheck.Status = "degraded"
		schemaCheck.Message = "schema inspection failed"
		schemaCheck.MigrationState = "unreadable"
	} else {
		schemaVersion := inspection.SchemaVersion
		expectedVersion := inspection.EmbeddedSchemaVersion
		schemaCheck.SchemaVersion = &schemaVersion
		schemaCheck.ExpectedSchemaVersion = &expectedVersion
		schemaCheck.PendingCount = len(inspection.PendingVersions)
		schemaCheck.UnknownCount = len(inspection.UnknownVersions)
		schemaCheck.PendingVersions = boundedVersions(inspection.PendingVersions)
		schemaCheck.UnknownVersions = boundedVersions(inspection.UnknownVersions)
		if len(inspection.UnknownVersions) > 0 {
			// InspectSchema and the migration layer explicitly preserve the
			// retained-binary rollback path for newer additive migrations. Keep
			// this as a visible compatibility warning without taking a usable
			// instance out of readiness; pending embedded migrations remain a
			// hard failure below.
			schemaCheck.Message = "database includes newer additive migrations"
			schemaCheck.MigrationState = "unknown"
		}
		if len(inspection.PendingVersions) > 0 || inspection.SchemaVersion < inspection.EmbeddedSchemaVersion {
			schemaCheck.Status = "degraded"
			schemaCheck.Message = "database schema is not current"
			schemaCheck.MigrationState = "pending"
		}
	}
	fail("schema_compatibility", schemaCheck)
	// Keep the short check name available for simple probes while retaining the
	// explicit name used by the operator contract.
	fail("schema", schemaCheck)

	migrationCheck := schemaCheck
	if migrationCheck.Status == "ok" && len(inspection.UnknownVersions) == 0 {
		migrationCheck.Message = "embedded migrations are current"
	}
	fail("migration", migrationCheck)

	storage := s.collectDatabaseMetrics(ctx)
	fail("writable_capacity", writableCapacityReadinessCheck(storage.Filesystem))
	fail("storage", storageReadinessCheck(storage))

	if report.Ready {
		report.Status = "ok"
	}
	s.metricsValue().recordReadiness(report)
	return report
}

func boundedVersions(values []int) []int {
	if len(values) <= readinessListLimit {
		return append([]int(nil), values...)
	}
	return append([]int(nil), values[:readinessListLimit]...)
}

func boundedMilliseconds(duration time.Duration) int64 {
	if duration < 0 {
		return 0
	}
	value := duration.Milliseconds()
	if value > 120_000 {
		return 120_000
	}
	return value
}

func acquireWriterLock(ctx context.Context, database *sql.DB) error {
	if database == nil {
		return errors.New("database unavailable")
	}
	connection, err := database.Conn(ctx)
	if err != nil {
		return err
	}
	defer connection.Close()
	var previousBusyTimeout int
	if err := connection.QueryRowContext(ctx, "PRAGMA busy_timeout").Scan(&previousBusyTimeout); err != nil {
		return err
	}
	// The probe deliberately uses a short timeout, but the pooled connection
	// must be restored before it is returned to application traffic. Otherwise
	// each readiness request would silently make one writer connection more
	// likely to fail under normal contention. Mark the connection as tainted if
	// either cleanup operation fails; returning it to database/sql would leak a
	// transaction or the probe's short timeout into application traffic.
	if _, err := connection.ExecContext(ctx, "PRAGMA busy_timeout = 250"); err != nil {
		return discardWriterConnection(connection, err)
	}
	var beginErr error
	if _, err := connection.ExecContext(ctx, "BEGIN IMMEDIATE"); err != nil {
		beginErr = err
	}
	cleanupContext, cancel := context.WithTimeout(context.Background(), readinessLockWarn)
	defer cancel()
	_, rollbackErr := connection.ExecContext(cleanupContext, "ROLLBACK")
	_, resetErr := connection.ExecContext(cleanupContext, fmt.Sprintf("PRAGMA busy_timeout = %d", previousBusyTimeout))
	if beginErr != nil || rollbackErr != nil || resetErr != nil {
		probeErr := errors.Join(beginErr, rollbackErr, resetErr)
		if rollbackErr != nil || resetErr != nil {
			return discardWriterConnection(connection, probeErr)
		}
		return probeErr
	}
	return nil
}

// discardWriterConnection marks the physical driver connection as bad before
// its sql.Conn wrapper is returned to the pool. database/sql then closes that
// driver connection instead of reusing it. The caller retains the original
// cleanup error so readiness reports the probe as degraded without exposing
// driver details to clients.
func discardWriterConnection(connection *sql.Conn, cause error) error {
	if connection == nil {
		return cause
	}
	rawErr := connection.Raw(func(any) error {
		return driver.ErrBadConn
	})
	if rawErr != nil && !errors.Is(rawErr, driver.ErrBadConn) {
		return errors.Join(cause, rawErr)
	}
	return cause
}

type filesystemCapacity struct {
	Applicable     bool
	Writable       bool
	AvailableBytes int64
	Err            error
}

// filesystemWritable is a cheap readiness preflight, not proof that the
// effective service user can write. ACLs, id-mapped mounts, privilege, and a
// race after this check can still change the result. The actual database open
// and write path remains authoritative.
func filesystemWritable(isDirectory bool, mode os.FileMode, readOnlyMount bool) bool {
	return isDirectory && !readOnlyMount && mode.Perm()&0222 != 0
}

func writableCapacityReadinessCheck(capacity filesystemCapacity) readinessCheck {
	check := readinessCheck{Status: "ok", RequiredFreeBytes: readinessMinFreeBytes}
	if capacity.Applicable {
		check.AvailableBytes = nonNegativeInt64(capacity.AvailableBytes)
		writable := capacity.Writable
		check.Writable = &writable
		if capacity.Err != nil {
			check.Status = "degraded"
			check.Message = "database filesystem capacity is unavailable"
		} else if !capacity.Writable {
			check.Status = "degraded"
			check.Message = "database directory is not writable"
		} else if check.AvailableBytes < readinessMinFreeBytes {
			check.Status = "degraded"
			check.Message = "database filesystem capacity is low"
		}
	} else if capacity.Err != nil {
		check.Status = "degraded"
		check.Message = "database filesystem path is unavailable"
	}
	return check
}

func storageReadinessCheck(storage databaseMetricSnapshot) readinessCheck {
	check := readinessCheck{
		Status:         "ok",
		DatabaseBytes:  nonNegativeInt64(storage.DatabaseBytes),
		WALBytes:       nonNegativeInt64(storage.WALBytes),
		PageCount:      nonNegativeInt64(storage.PageCount),
		MaxPageCount:   nonNegativeInt64(storage.MaxPageCount),
		PageUsageRatio: boundedRatio(storage.PageUsageRatio),
	}
	check.CapacityKnown = &storage.CapacityKnown
	if storage.CapacityKnown {
		check.ReusablePages = &storage.ReusablePages
	}
	if check.PageUsageRatio >= 1 && storage.ReusablePages == 0 {
		check.Status = "degraded"
		check.Message = "database page capacity is exhausted"
	} else {
		walCapacity := storage.WALCapacityBytes
		if walCapacity <= 0 {
			// Keep a conservative fallback for drivers that do not expose the
			// journal_size_limit pragma; db.Open configures this same limit.
			walCapacity = readinessStorageWALCap
		}
		if check.WALBytes >= walCapacity {
			check.Status = "degraded"
			check.Message = "database WAL capacity is exhausted"
		}
	}
	if check.Status == "ok" {
		switch {
		case !storage.CapacityKnown:
			check.Status = "degraded"
			check.Message = "database capacity is unavailable"
		case check.PageUsageRatio >= 0.8:
			check.Warning = "database page use is at least 80%"
		case check.WALBytes >= 48<<20:
			check.Warning = "database WAL is at least 48 MiB"
		}
	}
	return check
}

func boundedRatio(value float64) float64 {
	if value < 0 || math.IsNaN(value) || math.IsInf(value, 0) {
		return 0
	}
	if value > 1e9 {
		return 1e9
	}
	return value
}

func inspectFilesystemCapacity(databasePath string) filesystemCapacity {
	if databasePath == "" {
		return filesystemCapacity{}
	}
	result := filesystemCapacity{Applicable: true}
	directory := filepath.Dir(databasePath)
	info, err := os.Stat(directory)
	if err != nil {
		result.Err = err
		return result
	}
	var stats syscall.Statfs_t
	if err := syscall.Statfs(directory, &stats); err != nil {
		result.Err = err
		return result
	}
	result.Writable = filesystemWritable(info.IsDir(), info.Mode(), stats.Flags&syscall.MS_RDONLY != 0)
	if stats.Bsize > 0 && stats.Bavail > 0 {
		blocks := uint64(stats.Bavail)
		blockSize := uint64(stats.Bsize)
		if blocks > math.MaxInt64/blockSize {
			result.AvailableBytes = math.MaxInt64
		} else {
			result.AvailableBytes = int64(blocks * blockSize)
		}
	}
	return result
}
