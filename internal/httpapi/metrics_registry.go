package httpapi

// Process-local counters and Prometheus text rendering.

import (
	"fmt"
	"math"
	"net/http"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
)

var metricHistogramBuckets = [...]float64{0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10}

type requestMetricKey struct {
	method string
	route  string
	status int
}

type requestMetricValue struct {
	count   uint64
	sum     float64
	buckets [len(metricHistogramBuckets)]uint64
}

// metricsRegistry is process-local by design.  It has bounded label sets and
// never uses actor IDs, project keys, task titles, request bodies, or query
// strings as labels.  A restart resets counters, while the persistent
// database remains the source of truth for application state.
type metricsRegistry struct {
	mu          sync.Mutex
	tableCache  tableSampleCache
	renewals    map[string]uint64
	claimLosses uint64

	requests                    map[requestMetricKey]*requestMetricValue
	httpErrors                  map[requestMetricKey]uint64
	authFailures                map[string]uint64
	rateLimit                   map[string]uint64
	agentMutations              map[string]uint64
	idempotency                 map[string]uint64
	storageFailures             map[string]uint64
	projectIntelligence         map[string]uint64
	projectIntelligenceDuration map[string]float64
	readiness                   map[readinessMetricKey]uint64

	databaseLockCount uint64
	databaseLockSum   float64
	databaseLockError uint64
}

type readinessMetricKey struct {
	check  string
	status string
}

func newMetricsRegistry() *metricsRegistry {
	return &metricsRegistry{
		requests:                    make(map[requestMetricKey]*requestMetricValue),
		httpErrors:                  make(map[requestMetricKey]uint64),
		authFailures:                make(map[string]uint64),
		rateLimit:                   make(map[string]uint64),
		agentMutations:              make(map[string]uint64),
		idempotency:                 make(map[string]uint64),
		storageFailures:             make(map[string]uint64),
		renewals:                    make(map[string]uint64),
		projectIntelligence:         make(map[string]uint64),
		projectIntelligenceDuration: make(map[string]float64),
		readiness:                   make(map[readinessMetricKey]uint64),
	}
}

func (m *metricsRegistry) recordRequest(method, rawPath string, status int, duration time.Duration) {
	if m == nil {
		return
	}
	if status < 100 || status > 599 {
		status = http.StatusOK
	}
	seconds := duration.Seconds()
	if seconds < 0 || math.IsNaN(seconds) || math.IsInf(seconds, 0) {
		seconds = 0
	}
	key := requestMetricKey{method: safeMetricMethod(method), route: metricRoute(rawPath), status: status}
	m.mu.Lock()
	defer m.mu.Unlock()
	if key.method == http.MethodPost && key.route == "/api/v1/tasks/:task/renew" {
		outcome := "rejected"
		if status >= 500 {
			outcome = "failed"
		} else if status >= 200 && status < 300 {
			outcome = "succeeded"
		}
		m.renewals[outcome]++
	}
	value := m.requests[key]
	if value == nil {
		value = &requestMetricValue{}
		m.requests[key] = value
	}
	value.count++
	value.sum += seconds
	for index, boundary := range metricHistogramBuckets {
		if seconds <= boundary {
			value.buckets[index]++
			break
		}
	}
	if status >= 400 {
		m.httpErrors[key]++
	}
}

func (m *metricsRegistry) recordAuthFailure(reason string) {
	if m == nil {
		return
	}
	reason = safeMetricLabel(reason, "unknown")
	m.mu.Lock()
	m.authFailures[reason]++
	m.mu.Unlock()
}

func (m *metricsRegistry) recordRateLimit(kind string) {
	if m == nil {
		return
	}
	kind = safeMetricLabel(kind, "unknown")
	m.mu.Lock()
	m.rateLimit[kind]++
	m.mu.Unlock()
}

func (m *metricsRegistry) recordAgentMutation(outcome string) {
	if m == nil {
		return
	}
	outcome = safeMetricLabel(outcome, "unknown")
	m.mu.Lock()
	m.agentMutations[outcome]++
	m.mu.Unlock()
}

func (m *metricsRegistry) recordIdempotency(outcome string) {
	if m == nil {
		return
	}
	switch outcome {
	case "committed", "replayed", "mismatch", "failed", "receipt_failed":
	default:
		outcome = "failed"
	}
	m.mu.Lock()
	m.idempotency[outcome]++
	m.mu.Unlock()
}

func (m *metricsRegistry) recordStorageFailure(reason string) {
	if m == nil {
		return
	}
	switch reason {
	case "busy", "full", "unavailable":
	default:
		reason = "unknown"
	}
	m.mu.Lock()
	m.storageFailures[reason]++
	m.mu.Unlock()
}

func (m *metricsRegistry) recordProjectIntelligence(outcome string, duration time.Duration) {
	if m == nil {
		return
	}
	switch outcome {
	case "succeeded", "busy", "limit_reached", "canceled", "timed_out", "incomplete", "invalid_output", "unavailable":
	default:
		outcome = "unavailable"
	}
	seconds := duration.Seconds()
	if seconds < 0 || math.IsNaN(seconds) || math.IsInf(seconds, 0) {
		seconds = 0
	}
	if seconds > projectIntelligenceTimeout.Seconds() {
		seconds = projectIntelligenceTimeout.Seconds()
	}
	m.mu.Lock()
	m.projectIntelligence[outcome]++
	m.projectIntelligenceDuration[outcome] += seconds
	m.mu.Unlock()
}

func (m *metricsRegistry) recordDatabaseLock(duration time.Duration, err error) {
	if m == nil {
		return
	}
	seconds := duration.Seconds()
	if seconds < 0 || math.IsNaN(seconds) || math.IsInf(seconds, 0) {
		seconds = 0
	}
	m.mu.Lock()
	m.databaseLockCount++
	m.databaseLockSum += seconds
	if err != nil {
		m.databaseLockError++
	}
	m.mu.Unlock()
}

func (m *metricsRegistry) recordReadiness(report readinessReport) {
	if m == nil {
		return
	}
	m.mu.Lock()
	for check, value := range report.Checks {
		status := value.Status
		if status == "" {
			status = "unknown"
		}
		m.readiness[readinessMetricKey{check: safeMetricLabel(check, "unknown"), status: safeMetricLabel(status, "unknown")}]++
	}
	m.mu.Unlock()
}

func (m *metricsRegistry) render(database databaseMetricSnapshot, revision string) string {
	if m == nil {
		m = newMetricsRegistry()
	}
	m.mu.Lock()
	defer m.mu.Unlock()

	var output strings.Builder
	output.WriteString("# HELP helm_http_requests_total Total HTTP requests handled by Helm.\n")
	output.WriteString("# TYPE helm_http_requests_total counter\n")
	requestKeys := sortedRequestKeys(m.requests)
	for _, key := range requestKeys {
		value := m.requests[key]
		fmt.Fprintf(&output, "helm_http_requests_total{method=%q,route=%q,status=%q} %d\n", prometheusLabel(key.method), prometheusLabel(key.route), strconv.Itoa(key.status), value.count)
	}

	output.WriteString("# HELP helm_http_errors_total HTTP responses with a client or server error status.\n")
	output.WriteString("# TYPE helm_http_errors_total counter\n")
	for _, key := range sortedUintRequestKeys(m.httpErrors) {
		fmt.Fprintf(&output, "helm_http_errors_total{method=%q,route=%q,status=%q} %d\n", prometheusLabel(key.method), prometheusLabel(key.route), strconv.Itoa(key.status), m.httpErrors[key])
	}

	output.WriteString("# HELP helm_http_request_duration_seconds HTTP request duration.\n")
	output.WriteString("# TYPE helm_http_request_duration_seconds histogram\n")
	for _, key := range requestKeys {
		value := m.requests[key]
		for index, boundary := range metricHistogramBuckets {
			fmt.Fprintf(&output, "helm_http_request_duration_seconds_bucket{method=%q,route=%q,status=%q,le=%q} %d\n", prometheusLabel(key.method), prometheusLabel(key.route), strconv.Itoa(key.status), formatFloat(boundary), histogramCumulative(value.buckets[:], index))
		}
		fmt.Fprintf(&output, "helm_http_request_duration_seconds_bucket{method=%q,route=%q,status=%q,le=\"+Inf\"} %d\n", prometheusLabel(key.method), prometheusLabel(key.route), strconv.Itoa(key.status), value.count)
		fmt.Fprintf(&output, "helm_http_request_duration_seconds_sum{method=%q,route=%q,status=%q} %s\n", prometheusLabel(key.method), prometheusLabel(key.route), strconv.Itoa(key.status), formatFloat(value.sum))
		fmt.Fprintf(&output, "helm_http_request_duration_seconds_count{method=%q,route=%q,status=%q} %d\n", prometheusLabel(key.method), prometheusLabel(key.route), strconv.Itoa(key.status), value.count)
	}

	writeStringCounter(&output, "helm_auth_failures_total", "Authentication failures by bounded reason.", "reason", m.authFailures)
	writeStringCounter(&output, "helm_rate_limit_failures_total", "Rate-limit rejections by bounded scope.", "scope", m.rateLimit)
	writeStringCounter(&output, "helm_idempotency_total", "Keyed write outcomes.", "outcome", m.idempotency)
	writeStringCounter(&output, "helm_claim_renewals_total", "Claim renewal HTTP responses including replays.", "outcome", m.renewals)
	output.WriteString("# HELP helm_claim_losses_total Writes refused for an inactive claim or superseded session.\n# TYPE helm_claim_losses_total counter\n")
	fmt.Fprintf(&output, "helm_claim_losses_total %d\n", m.claimLosses)
	writeStringCounter(&output, "helm_storage_failures_total", "SQLite storage failures.", "reason", m.storageFailures)
	writeStringCounter(&output, "helm_agent_mutations_total", "Agent mutation pressure by bounded outcome.", "outcome", m.agentMutations)
	writeStringCounter(&output, "helm_project_intelligence_runs_total", "Manually requested Luna project-intelligence runs by bounded outcome.", "outcome", m.projectIntelligence)
	output.WriteString("# HELP helm_project_intelligence_duration_seconds Duration of manually requested Luna project-intelligence runs.\n")
	output.WriteString("# TYPE helm_project_intelligence_duration_seconds summary\n")
	projectIntelligenceOutcomes := make([]string, 0, len(m.projectIntelligence))
	for outcome := range m.projectIntelligence {
		projectIntelligenceOutcomes = append(projectIntelligenceOutcomes, outcome)
	}
	sort.Strings(projectIntelligenceOutcomes)
	for _, outcome := range projectIntelligenceOutcomes {
		fmt.Fprintf(&output, "helm_project_intelligence_duration_seconds_sum{outcome=%q} %s\n", prometheusLabel(outcome), formatFloat(m.projectIntelligenceDuration[outcome]))
		fmt.Fprintf(&output, "helm_project_intelligence_duration_seconds_count{outcome=%q} %d\n", prometheusLabel(outcome), m.projectIntelligence[outcome])
	}
	output.WriteString("# HELP helm_agent_mutation_pressure_ratio Fraction of observed agent mutation attempts rejected by a limit.\n")
	output.WriteString("# TYPE helm_agent_mutation_pressure_ratio gauge\n")
	attempts := m.agentMutations["attempted"]
	rejections := m.agentMutations["rejected_rate_limit"]
	pressure := float64(0)
	if attempts > 0 {
		pressure = float64(rejections) / float64(attempts)
	}
	fmt.Fprintf(&output, "helm_agent_mutation_pressure_ratio %s\n", formatFloat(pressure))

	output.WriteString("# HELP helm_database_lock_latency_seconds SQLite writer-lock acquisition latency.\n")
	output.WriteString("# TYPE helm_database_lock_latency_seconds summary\n")
	fmt.Fprintf(&output, "helm_database_lock_latency_seconds_sum %s\n", formatFloat(m.databaseLockSum))
	fmt.Fprintf(&output, "helm_database_lock_latency_seconds_count %d\n", m.databaseLockCount)
	output.WriteString("# HELP helm_database_lock_errors_total SQLite writer-lock acquisition failures.\n")
	output.WriteString("# TYPE helm_database_lock_errors_total counter\n")
	fmt.Fprintf(&output, "helm_database_lock_errors_total %d\n", m.databaseLockError)

	output.WriteString("# HELP helm_readiness_checks_total Readiness checks by name and result.\n")
	output.WriteString("# TYPE helm_readiness_checks_total counter\n")
	readinessKeys := make([]readinessMetricKey, 0, len(m.readiness))
	for key := range m.readiness {
		readinessKeys = append(readinessKeys, key)
	}
	sort.Slice(readinessKeys, func(i, j int) bool {
		if readinessKeys[i].check == readinessKeys[j].check {
			return readinessKeys[i].status < readinessKeys[j].status
		}
		return readinessKeys[i].check < readinessKeys[j].check
	})
	for _, key := range readinessKeys {
		fmt.Fprintf(&output, "helm_readiness_checks_total{check=%q,status=%q} %d\n", prometheusLabel(key.check), prometheusLabel(key.status), m.readiness[key])
	}

	output.WriteString("# HELP helm_database_size_bytes SQLite logical database size from page usage.\n")
	output.WriteString("# TYPE helm_database_size_bytes gauge\n")
	fmt.Fprintf(&output, "helm_database_size_bytes %d\n", database.DatabaseBytes)
	output.WriteString("# HELP helm_database_wal_bytes SQLite WAL sidecar size.\n")
	output.WriteString("# TYPE helm_database_wal_bytes gauge\n")
	fmt.Fprintf(&output, "helm_database_wal_bytes %d\n", database.WALBytes)
	output.WriteString("# HELP helm_database_page_count SQLite page count.\n")
	output.WriteString("# TYPE helm_database_page_count gauge\n")
	fmt.Fprintf(&output, "helm_database_page_count %d\n", database.PageCount)
	output.WriteString("# HELP helm_database_max_page_count SQLite configured page ceiling.\n")
	output.WriteString("# TYPE helm_database_max_page_count gauge\n")
	fmt.Fprintf(&output, "helm_database_max_page_count %d\n", database.MaxPageCount)
	output.WriteString("# HELP helm_database_page_usage_ratio SQLite page usage divided by configured ceiling.\n")
	output.WriteString("# TYPE helm_database_page_usage_ratio gauge\n")
	fmt.Fprintf(&output, "helm_database_page_usage_ratio %s\n", formatFloat(database.PageUsageRatio))
	output.WriteString("# HELP helm_database_pool_open_connections Current database/sql open connections.\n")
	output.WriteString("# TYPE helm_database_pool_open_connections gauge\n")
	fmt.Fprintf(&output, "helm_database_pool_open_connections %d\n", database.OpenConnections)
	output.WriteString("# HELP helm_database_pool_wait_count Database/sql connection wait count.\n")
	output.WriteString("# TYPE helm_database_pool_wait_count counter\n")
	fmt.Fprintf(&output, "helm_database_pool_wait_count %d\n", database.WaitCount)

	renderPressure(&output, database)
	if revision != "" {
		output.WriteString("# HELP helm_build_info Helm build revision.\n")
		output.WriteString("# TYPE helm_build_info gauge\n")
		fmt.Fprintf(&output, "helm_build_info{revision=%q} 1\n", prometheusLabel(revision))
	}
	return output.String()
}

func histogramCumulative(buckets []uint64, index int) uint64 {
	var total uint64
	for position := 0; position <= index && position < len(buckets); position++ {
		total += buckets[position]
	}
	return total
}

func writeStringCounter(output *strings.Builder, name, help, label string, values map[string]uint64) {
	fmt.Fprintf(output, "# HELP %s %s\n# TYPE %s counter\n", name, help, name)
	keys := make([]string, 0, len(values))
	for key := range values {
		keys = append(keys, key)
	}
	sort.Strings(keys)
	for _, key := range keys {
		fmt.Fprintf(output, "%s{%s=%q} %d\n", name, label, prometheusLabel(key), values[key])
	}
}

func sortedRequestKeys(values map[requestMetricKey]*requestMetricValue) []requestMetricKey {
	keys := make([]requestMetricKey, 0, len(values))
	for key := range values {
		keys = append(keys, key)
	}
	sort.Slice(keys, func(i, j int) bool {
		if keys[i].method != keys[j].method {
			return keys[i].method < keys[j].method
		}
		if keys[i].route != keys[j].route {
			return keys[i].route < keys[j].route
		}
		return keys[i].status < keys[j].status
	})
	return keys
}

func sortedUintRequestKeys(values map[requestMetricKey]uint64) []requestMetricKey {
	keys := make([]requestMetricKey, 0, len(values))
	for key := range values {
		keys = append(keys, key)
	}
	sort.Slice(keys, func(i, j int) bool {
		if keys[i].method != keys[j].method {
			return keys[i].method < keys[j].method
		}
		if keys[i].route != keys[j].route {
			return keys[i].route < keys[j].route
		}
		return keys[i].status < keys[j].status
	})
	return keys
}

func prometheusLabel(value string) string {
	value = strings.ReplaceAll(value, `\`, `\\`)
	value = strings.ReplaceAll(value, "\n", `\n`)
	value = strings.ReplaceAll(value, `"`, `\"`)
	return value
}

func formatFloat(value float64) string {
	if value < 0 || math.IsNaN(value) || math.IsInf(value, 0) {
		return "0"
	}
	return strconv.FormatFloat(value, 'g', -1, 64)
}

func (s *Server) metricsValue() *metricsRegistry {
	s.metricsOnce.Do(func() {
		if s.metrics == nil {
			s.metrics = newMetricsRegistry()
		}
	})
	return s.metrics
}
