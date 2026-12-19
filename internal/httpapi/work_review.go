package httpapi

import (
	"net/http"
	"strings"

	"github.com/KanterLabs/helm/internal/auth"
	"github.com/KanterLabs/helm/internal/store"
)

func (s *Server) reviewTask(w http.ResponseWriter, r *http.Request, identity auth.Identity, ref string) {
	if r.Method != http.MethodPost {
		s.writeError(w, 405, "method_not_allowed", "method not allowed", nil)
		return
	}
	if identity.IsToken || identity.Actor.Kind != "human" || !identity.HasScope("tasks:write") {
		s.writeError(w, 403, "forbidden", "A human project member must make this decision.", nil)
		return
	}
	version, err := parseVersion(r)
	if err != nil {
		s.writeStoreError(w, err)
		return
	}
	if strings.TrimSpace(r.Header.Get("Idempotency-Key")) == "" {
		s.writeError(w, 400, "idempotency_key_required", "Idempotency-Key is required", nil)
		return
	}
	if s.idempotencyReplay(w, r, identity) {
		return
	}
	var input store.WorkReviewInput
	fields, err := decodeJSONObject(r, &input)
	if err != nil {
		s.writeError(w, 400, "invalid_json", "Invalid review decision.", nil)
		return
	}
	for field := range fields {
		switch field {
		case "request_id", "action", "reason", "claim_generation", "resolution", "resolution_notes", "duplicate_of":
			if err = rejectJSONNull(fields, field); err != nil {
				s.writeStoreError(w, err)
				return
			}
		default:
			s.writeError(w, 400, "invalid_request", "Unknown review field.", nil)
			return
		}
	}
	s.mutation(w, r, identity, func(st *store.Store) (int, []byte, string, error) {
		t, err := st.ResolveTaskReference(r.Context(), ref)
		if err != nil {
			return 0, nil, "", err
		}
		if !identity.CanProject(t.ProjectID) {
			return 0, nil, "", store.ErrForbidden
		}
		updated, err := st.DecideWork(r.Context(), t.ID, identity.Actor.ID, version, input)
		if err != nil {
			return 0, nil, "", err
		}
		body, err := marshalTaskForIdentity(identity, updated)
		return http.StatusOK, body, taskETag(updated), err
	})
}
