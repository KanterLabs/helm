package httpapi

// Request logging, bounded route labels and the loopback metrics endpoint.

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"errors"
	"log"
	"net"
	"net/http"
	"path"
	"strings"
	"time"

	"github.com/KanterLabs/helm/internal/auth"
	"github.com/KanterLabs/helm/internal/store"
)

const (
	metricsContentType        = "text/plain; version=0.0.4; charset=utf-8"
	maxMetricRouteLength      = 96
	maxLoggedErrorClassLength = 48
)

// metricRouteTemplates is intentionally finite.  A route label is useful for
// operations only when it describes a real handler; arbitrary combinations of
// otherwise-known path segments would let an attacker grow the process-local
// registry without bound.
var metricRouteTemplates = map[string]struct{}{
	"/api/v1":                     {},
	"/api/v1/tasks/:task/handoff": {}, "/api/v1/tasks/:task/review": {},
	"/api/v1/external-alerts/subscription": {}, "/api/v1/external-alerts/links/:delivery": {},
	"/api/v1/admin/external-alerts": {}, "/api/v1/admin/external-alerts/channel": {},
	"/api/v1/admin/external-alerts/deliveries": {}, "/api/v1/admin/external-alerts/deliveries/:delivery/retry": {},

	"/api/v1/work-stream": {}, "/api/v1/work-insights": {}, "/api/v1/work-context": {}, "/api/v1/projects/:project/assignees": {},
	"/api/v1/search": {}, "/api/v1/search/tasks": {}, "/api/v1/search/projects": {}, "/api/v1/search/views": {},
	"/api/v1/views": {}, "/api/v1/views/:view": {}, "/api/v1/views/:view/search": {}, "/api/v1/views/:view/tasks": {},
	"/api/v1/saved-views": {}, "/api/v1/saved-views/:view": {}, "/api/v1/saved-views/:view/search": {}, "/api/v1/saved-views/:view/tasks": {},
	"/api/v1/export": {}, "/api/v1/import": {}, "/api/v1/import/trello": {},
	"/api/v1/auth/status": {}, "/api/v1/auth/setup": {}, "/api/v1/auth/login": {}, "/api/v1/auth/logout": {}, "/api/v1/auth/me": {},
	"/api/v1/codex/account": {}, "/api/v1/codex/login": {}, "/api/v1/codex/login/cancel": {}, "/api/v1/codex/logout": {},
	"/api/v1/project-intelligence": {}, "/api/v1/project-intelligence/analyze": {}, "/api/v1/intake/coolify/:secret": {}, "/api/v1/tickets": {}, "/api/v1/projects/:project/tickets": {}, "/api/v1/hooks/tickets/:secret": {}, "/api/v1/ticket-webhooks": {}, "/api/v1/ticket-webhooks/:webhook": {}, "/api/v1/ticket-webhooks/:webhook/rotate": {}, "/api/v1/public-endpoints": {}, "/api/v1/public-endpoints/:endpoint": {}, "/api/v1/public-endpoints/:endpoint/test": {}, "/api/v1/hooks/tickets/email/:secret": {}, "/api/v1/email-intake": {}, "/api/v1/email-intake/:intake": {}, "/api/v1/ticket-webhooks/:webhook/test": {}, "/api/v1/cloudflare": {}, "/api/v1/cloudflare/session": {}, "/api/v1/cloudflare/oauth/start": {}, "/api/v1/cloudflare/oauth/callback": {}, "/api/v1/cloudflare/zones": {}, "/api/v1/cloudflare/setup": {}, "/api/v1/cloudflare/setup/:run": {}, "/api/v1/docs/:doc": {}, "/api/v1/email-inboxes": {}, "/api/v1/email-inboxes/:inbox": {}, "/api/v1/email-inboxes/:inbox/address": {}, "/api/v1/tickets/:ticket/file": {},
	"/api/v1/projects": {}, "/api/v1/projects/:project": {},
	"/api/v1/projects/:project/export": {}, "/api/v1/projects/:project/import": {}, "/api/v1/projects/:project/boards": {},
	"/api/v1/projects/:project/columns": {}, "/api/v1/projects/:project/tasks": {}, "/api/v1/projects/:project/task-context": {},
	"/api/v1/projects/:project/task-draft": {}, "/api/v1/projects/:project/timeline": {}, "/api/v1/projects/:project/audits": {},
	"/api/v1/projects/:project/labels": {}, "/api/v1/projects/:project/roadmap": {},
	"/api/v1/columns/:column": {}, "/api/v1/issues": {}, "/api/v1/issues/metrics": {}, "/api/v1/audit-findings/:finding": {},
	"/api/v1/audits/:audit": {}, "/api/v1/audits/:audit/findings": {}, "/api/v1/audits/:audit/finalize": {},
	"/api/v1/tasks/:task": {}, "/api/v1/tasks/:task/restore": {}, "/api/v1/tasks/:task/move": {}, "/api/v1/tasks/:task/reorder": {},
	"/api/v1/tasks/:task/checklist": {}, "/api/v1/tasks/:task/checklists": {}, "/api/v1/tasks/:task/checklist/:item": {}, "/api/v1/tasks/:task/checklists/:item": {},
	"/api/v1/tasks/:task/checklist/reorder": {}, "/api/v1/tasks/:task/checklists/reorder": {},
	"/api/v1/tasks/:task/hierarchy": {}, "/api/v1/tasks/:task/children": {}, "/api/v1/tasks/:task/children/:child": {},
	"/api/v1/tasks/:task/ancestors": {}, "/api/v1/tasks/:task/descendants": {}, "/api/v1/tasks/:task/parent": {},
	"/api/v1/tasks/:task/dependencies": {}, "/api/v1/tasks/:task/dependencies/:prerequisite": {},
	"/api/v1/tasks/:task/comments": {}, "/api/v1/tasks/:task/comments/:comment": {}, "/api/v1/tasks/:task/agent-notes": {}, "/api/v1/tasks/:task/agent-notes/:note": {}, "/api/v1/tasks/:task/timeline": {},
	"/api/v1/tasks/:task/progress": {}, "/api/v1/tasks/:task/heartbeat": {}, "/api/v1/tasks/:task/claim": {}, "/api/v1/tasks/:task/renew": {},
	"/api/v1/tasks/:task/release": {}, "/api/v1/tasks/:task/complete": {}, "/api/v1/tasks/:task/block": {},
	"/api/v1/tasks/:task/triage": {}, "/api/v1/tasks/:task/resolve": {}, "/api/v1/tasks/:task/reopen": {},
	"/api/v1/labels/:label": {}, "/api/v1/sidebar-counts": {}, "/api/v1/my-work": {}, "/api/v1/roadmap": {}, "/api/v1/events": {}, "/api/v1/agents": {},
	"/api/v1/agents/:agent/tokens": {}, "/api/v1/tokens/:token": {},
}

var metricDynamicSegments = map[string]string{
	"deliveries":     ":delivery",
	"links":          ":delivery",
	"projects":       ":project",
	"coolify":        ":secret",
	"tasks":          ":task",
	"columns":        ":column",
	"labels":         ":label",
	"tokens":         ":token",
	"audits":         ":audit",
	"audit-findings": ":finding",
	"agents":         ":agent",
	"views":          ":view",
	"saved-views":    ":view",
	"checklist":      ":item",
	"checklists":     ":item",
	"children":       ":child",
	"dependencies":   ":prerequisite",
	"comments":       ":comment",
	"agent-notes":    ":note",

	// Ticket webhook management IDs and public hook secrets.
	"ticket-webhooks":  ":webhook",
	"tickets":          ":secret",
	"public-endpoints": ":endpoint",
	"email-intake":     ":intake",
	"docs":             ":doc",
	"setup":            ":run",
	"email-inboxes":    ":inbox",
}

var proxyIdentityHeaders = [...]string{
	"Forwarded",
	"X-Forwarded-For",
	"X-Forwarded-Host",
	"X-Forwarded-Proto",
	"X-Real-IP",
	"True-Client-IP",
	"CF-Connecting-IP",
	"Cf-Access-Jwt-Assertion",
	"Cf-Access-Authenticated-User-Email",
}

func safeMetricMethod(method string) string {
	method = strings.ToUpper(strings.TrimSpace(method))
	switch method {
	case http.MethodGet, http.MethodHead, http.MethodPost, http.MethodPut,
		http.MethodPatch, http.MethodDelete, http.MethodOptions, http.MethodConnect,
		http.MethodTrace:
		return method
	default:
		// Do not accept arbitrary extension method names as labels. A caller can
		// otherwise create an unbounded number of process-local time series.
		return "OTHER"
	}
}

func safeMetricLabel(value, fallback string) string {
	value = strings.TrimSpace(value)
	if value == "" || len(value) > 48 {
		return fallback
	}
	for _, character := range value {
		if !(character >= 'a' && character <= 'z' || character >= 'A' && character <= 'Z' || character >= '0' && character <= '9' || character == '_' || character == '-') {
			return fallback
		}
	}
	return value
}

func metricRoute(rawPath string) string {
	clean := path.Clean("/" + strings.TrimSpace(strings.SplitN(rawPath, "?", 2)[0]))
	if clean == "." || clean == "" {
		return "/"
	}
	if clean == "/healthz" || clean == "/health" || clean == "/readyz" || clean == "/ready" || clean == "/metrics" || clean == "/openapi.json" {
		return clean
	}
	if clean == "/api/v1" {
		return clean
	}
	if !strings.HasPrefix(clean, "/api/v1/") {
		return "/static"
	}
	parts := strings.Split(strings.TrimPrefix(clean, "/"), "/")
	if len(parts) < 3 {
		return "/api/v1/other"
	}
	for index := 3; index < len(parts); index++ {
		// Reorder is a literal action under both checklist aliases, not an item
		// identifier. Keep it literal before applying the generic segment map.
		if parts[index] == "reorder" && (parts[index-1] == "checklist" || parts[index-1] == "checklists") {
			continue
		}
		// The email hook keeps "email" literal and templates the secret after it.
		if parts[index-1] == "tickets" && parts[index] == "email" && parts[index-2] == "hooks" && index+1 < len(parts) {
			parts[index+1] = ":secret"
			index++
			continue
		}
		// /api/v1/tickets/{ticket}/file names a ticket, not a hook secret.
		if parts[index-1] == "tickets" && parts[index-2] == "v1" {
			parts[index] = ":ticket"
			continue
		}
		if replacement, ok := metricDynamicSegments[parts[index-1]]; ok {
			parts[index] = replacement
		}
	}
	result := "/" + strings.Join(parts, "/")
	if len(result) > maxMetricRouteLength {
		return "/api/v1/other"
	}
	if _, ok := metricRouteTemplates[result]; !ok {
		return "/api/v1/other"
	}
	return result
}

func (s *Server) metricsEndpoint(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet && r.Method != http.MethodHead {
		s.writeError(w, http.StatusMethodNotAllowed, "method_not_allowed", "method not allowed", nil)
		return
	}
	identity, authenticated := requestIdentity(r)
	if !isLoopbackRequest(r) && !authenticated {
		var err error
		var admitted bool
		identity, err, admitted = s.authenticateRequest(w, r)
		if !admitted {
			return
		}
		if err != nil {
			s.writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required", nil)
			return
		}
		authenticated = true
	}
	_ = identity
	_ = authenticated
	database := s.collectDatabaseMetrics(r.Context())
	s.collectPressure(r.Context(), &database)
	body := s.metricsValue().render(database, s.Cfg.ReleaseSHA)
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("Content-Type", metricsContentType)
	w.WriteHeader(http.StatusOK)
	if r.Method != http.MethodHead {
		_, _ = ioWriteString(w, body)
	}
}

// ioWriteString is kept as a tiny adapter so metrics writing remains easy to
// exercise with ResponseRecorder and never needs to buffer user data.
func ioWriteString(w http.ResponseWriter, value string) (int, error) {
	return w.Write([]byte(value))
}

func isLoopbackRequest(r *http.Request) bool {
	if r == nil {
		return false
	}
	host := strings.TrimSpace(r.RemoteAddr)
	if host == "" {
		return false
	}
	// A reverse proxy commonly connects over loopback while forwarding an
	// external caller. Treat forwarding and Access identity headers as proof
	// that the peer is a proxy, not as a reason to grant the unauthenticated
	// local-monitoring exception. The headers are never trusted for identity.
	for _, header := range proxyIdentityHeaders {
		if len(r.Header.Values(header)) > 0 {
			return false
		}
	}
	if parsedHost, _, err := net.SplitHostPort(host); err == nil {
		host = parsedHost
	} else {
		host = strings.Trim(host, "[]")
	}
	ip := net.ParseIP(host)
	return ip != nil && ip.IsLoopback()
}

func (s *Server) observeAuthFailure(err error, r *http.Request) {
	reason := "authentication_error"
	if err == nil {
		return
	}
	message := strings.ToLower(err.Error())
	switch {
	case strings.Contains(message, "required"):
		reason = "missing_credentials"
	case strings.Contains(message, "invalid bearer") || strings.Contains(message, "invalid token"):
		reason = "invalid_token"
	case strings.Contains(message, "disabled"):
		reason = "disabled_actor"
	case strings.Contains(message, "cloudflare"):
		reason = "cloudflare_identity"
	case strings.Contains(message, "unavailable"):
		reason = "auth_unavailable"
	}
	if r != nil && strings.TrimSpace(r.Header.Get("Authorization")) != "" && reason == "missing_credentials" {
		reason = "invalid_token"
	}
	s.metricsValue().recordAuthFailure(reason)
}

func (s *Server) logRequest(requestID, method, rawPath string, status int, duration time.Duration, identity auth.Identity, authenticated bool) {
	fields := map[string]any{
		"level":       "info",
		"msg":         "http request",
		"method":      safeMetricMethod(method),
		"route":       metricRoute(rawPath),
		"status":      status,
		"duration_ms": boundedMilliseconds(duration),
		"request_id":  safeLogToken(requestID),
		"actor_kind":  "anonymous",
		"auth":        "none",
	}
	if authenticated {
		fields["actor_kind"] = safeMetricLabel(identity.Actor.Kind, "unknown")
		fields["auth"] = "session"
		if identity.IsToken {
			fields["auth"] = "bearer"
		}
		if identity.Actor.ID != "" {
			sum := sha256.Sum256([]byte(identity.Actor.ID))
			fields["actor_hash"] = hex.EncodeToString(sum[:6])
		}
	}
	s.logJSON(fields)
	s.metricsValue().recordRequest(method, rawPath, status, duration)
	s.adminActivityValue().record(identity, authenticated, status, duration, time.Now())
}

func (s *Server) logInternalError(w http.ResponseWriter, err error) {
	fields := map[string]any{
		"level":       "error",
		"msg":         "internal error",
		"error_class": classifyError(err),
	}
	if w != nil {
		if requestID := w.Header().Get("X-Request-ID"); requestID != "" {
			fields["request_id"] = safeLogToken(requestID)
		}
	}
	s.logJSON(fields)
}

func (s *Server) logJSON(fields map[string]any) {
	encoded, err := json.Marshal(fields)
	if err != nil {
		log.Printf(`{"level":"error","msg":"log serialization failed"}`)
		return
	}
	log.Printf("%s", encoded)
}

func classifyError(err error) string {
	if err == nil {
		return "unknown"
	}
	value := "internal"
	switch {
	case errors.Is(err, context.Canceled):
		value = "canceled"
	case errors.Is(err, context.DeadlineExceeded):
		value = "deadline"
	case errors.Is(err, store.ErrConflict):
		value = "conflict"
	case errors.Is(err, store.ErrNotFound):
		value = "not_found"
	case errors.Is(err, store.ErrInvalid):
		value = "invalid"
	case errors.Is(err, store.ErrForbidden):
		value = "forbidden"
	case errors.Is(err, sql.ErrNoRows):
		value = "not_found"
	}
	if len(value) > maxLoggedErrorClassLength {
		return value[:maxLoggedErrorClassLength]
	}
	return value
}

func safeLogToken(value string) string {
	value = strings.TrimSpace(value)
	if value == "" || len(value) > 128 {
		return "redacted"
	}
	for _, character := range value {
		if character < 0x21 || character > 0x7e {
			return "redacted"
		}
	}
	return value
}
