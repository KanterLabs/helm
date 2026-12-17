package httpapi

import (
	"fmt"
	"net/http"
	"time"

	"github.com/KanterLabs/helm/internal/auth"
)

func (s *Server) workspaceRead(w http.ResponseWriter, r *http.Request, id auth.Identity, route, ref string) {
	if r.Method != http.MethodGet {
		s.writeError(w, 405, "method_not_allowed", "method not allowed", nil)
		return
	}
	if id.IsToken {
		s.writeError(w, 403, "forbidden", "a user session is required", nil)
		return
	}
	if !requireScope(w, id, "tasks:read") {
		return
	}
	ctx := r.Context()
	ids := scopedProjectIDs(id)
	invalid := func(err error) { s.writeError(w, 400, "invalid_request", err.Error(), nil) }
	if ref == "" {
		var err error
		if ref, err = parseOptionalIdentifier(r, "project"); err != nil {
			invalid(err)
			return
		}
	}
	if ref != "" {
		p, err := s.Store.GetProject(ctx, ref)
		if err != nil {
			s.writeStoreError(w, err)
			return
		}
		if !id.CanProject(p.ID) {
			s.writeError(w, 403, "forbidden", "project access required", nil)
			return
		}
		ids = []string{p.ID}
	}
	var payload any
	var err error
	switch route {
	case "assignees":
		q, e := parseOptionalSearch(r)
		if e != nil {
			invalid(e)
			return
		}
		current, e := parseOptionalIdentifier(r, "current")
		if e != nil {
			invalid(e)
			return
		}
		rows, e := s.Store.Assignees(ctx, ids[0], q, current)
		payload, err = limitedRows(rows, 50), e
	case "work-context":
		payload, err = s.Store.WorkContext(ctx, ids)
	case "work-stream", "work-insights":
		after, e := parseAfterCursor(r)
		if e != nil {
			invalid(e)
			return
		}
		if route == "work-stream" {
			s.workStream(w, r, ids, after)
			return
		}
		section, e := parseOptionalEnum(r, "section", map[string]struct{}{"health": {}, "dependencies": {}, "history": {}, "recap": {}})
		if e != nil {
			invalid(e)
			return
		}
		switch section {
		case "", "health":
			rows, e := s.Store.ProjectHealth(ctx, ids)
			payload, err = limitedRows(rows, len(rows)), e
		case "history":
			rows, e := s.Store.WorkHistory(ctx, ids)
			payload, err = limitedRows(rows, 200), e
		case "dependencies":
			rows, e := s.Store.WorkDependencies(ctx, ids)
			payload, err = limitedRows(rows, 500), e
		case "recap":
			rows, e := s.Store.WorkChanges(ctx, ids, after)
			payload, err = limitedRows(rows, 100), e
		}
	}
	if err != nil {
		s.writeStoreError(w, err)
		return
	}
	s.writeJSON(w, 200, payload)
}

func limitedRows[T any](rows []T, n int) map[string]any {
	return map[string]any{"data": rows[:min(len(rows), n)], "partial": len(rows) > n}
}

// Wake all subscribers on a successful write, then check each subscriber's
// authorized scope. Nothing from a mutation is sent over this channel.
func (s *Server) wakeWorkReaders() {
	s.workMu.Lock()
	defer s.workMu.Unlock()
	if s.workWake != nil {
		close(s.workWake)
		s.workWake = nil
	}
}

func (s *Server) nextWorkWrite() <-chan struct{} {
	s.workMu.Lock()
	defer s.workMu.Unlock()
	if s.workWake == nil {
		s.workWake = make(chan struct{})
	}
	return s.workWake
}

// A one-shot notification triggers the ordinary authenticated events read.
// Reconnecting rechecks membership and catches changes during disconnects.
func (s *Server) workStream(w http.ResponseWriter, r *http.Request, ids []string, after int64) {
	w.Header().Set("Content-Type", "text/event-stream")
	w.Header().Set("X-Accel-Buffering", "no")
	rc := http.NewResponseController(w)
	fmt.Fprint(w, ": connected\n\n")
	if rc.Flush() != nil {
		return
	}
	timeout := time.NewTimer(30 * time.Second)
	defer timeout.Stop()
	for {
		wake := s.nextWorkWrite()
		changed, err := s.Store.WorkChanged(r.Context(), ids, after)
		if err != nil {
			return
		}
		if changed {
			fmt.Fprint(w, "data: changed\n\n")
			return
		}
		select {
		case <-r.Context().Done():
			return
		case <-wake:
		case <-timeout.C:
			fmt.Fprint(w, "data: reconnect\n\n")
			return
		}
	}
}
