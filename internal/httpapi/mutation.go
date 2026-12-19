package httpapi

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"github.com/KanterLabs/helm/internal/auth"
	"github.com/KanterLabs/helm/internal/store"
	"net/http"
	"sort"
	"strings"
)

func (s *Server) rejectAuthIdempotencyKey(w http.ResponseWriter, r *http.Request) bool {
	if strings.TrimSpace(r.Header.Get("Idempotency-Key")) == "" {
		return true
	}
	s.writeError(w, http.StatusBadRequest, "idempotency_not_supported", "Idempotency-Key is not supported on authentication routes", nil)
	return false
}

func bodyBytes(r *http.Request) []byte {
	if body, ok := r.Context().Value(requestBodyKey).([]byte); ok {
		return body
	}
	return nil
}

// idempotencyRequestHash includes import query options in the request
// identity. Import behavior is selected by dry_run, conflict, and
// target_project query values, so hashing only the JSON body could replay a
// report for a different operation under the same Idempotency-Key.
func idempotencyRequestHash(r *http.Request, identity auth.Identity) string {
	hash := sha256.New()
	_, _ = hash.Write(bodyBytes(r))
	if isPortableImportRequestPath(r.URL.Path) {
		_, _ = hash.Write([]byte{0})
		_, _ = hash.Write([]byte(r.URL.Query().Encode()))
	}
	// A saved response is private data too. Bind it to effective authority so
	// revoked grants cannot recover it through global mutation replay paths.
	// Keep the same store key: an authority change must conflict, never execute
	// a second mutation in a fresh key namespace.
	authority := struct {
		Version  int
		Admin    bool
		Projects []string
		Scopes   []string
	}{Version: 1, Admin: identity.IsAdmin(), Projects: scopedProjectIDs(identity)}
	if identity.IsToken {
		for scope, allowed := range identity.Token.Scopes {
			if allowed {
				authority.Scopes = append(authority.Scopes, scope)
			}
		}
		sort.Strings(authority.Scopes)
	}
	// A retry for one execution fence cannot replay a different fence's receipt.
	if session := r.Header.Get(agentAdmissionSessionHeader); session != "" {
		_, _ = hash.Write([]byte{0})
		_, _ = hash.Write([]byte(session))
		_, _ = hash.Write([]byte{0})
		_, _ = hash.Write([]byte(r.Header.Get(agentAdmissionFenceHeader)))
	}
	encoded, _ := json.Marshal(authority)
	_, _ = hash.Write([]byte{0})
	_, _ = hash.Write(encoded)
	return hex.EncodeToString(hash.Sum(nil))
}

func isPortableImportRequestPath(path string) bool {
	if path == "/api/v1/import" || path == "/api/v1/import/trello" {
		return true
	}
	parts := splitPath(strings.TrimPrefix(path, "/api/v1"))
	return len(parts) == 3 && parts[0] == "projects" && parts[2] == "import"
}

func isBodyBearingMethod(method string) bool {
	switch method {
	case http.MethodPost, http.MethodPut, http.MethodPatch, http.MethodDelete:
		return true
	default:
		return false
	}
}

func (s *Server) mutation(w http.ResponseWriter, r *http.Request, identity auth.Identity, fn func(*store.Store) (int, []byte, string, error)) {
	s.mutationWithAdmission(w, r, identity, s.admitMutationRate, fn)
}

// mutationRateOnly is retained as an alias for lifecycle metadata callers;
// all agent mutations now share the same short-lived rate admission.
func (s *Server) mutationRateOnly(w http.ResponseWriter, r *http.Request, identity auth.Identity, fn func(*store.Store) (int, []byte, string, error)) {
	s.mutationWithAdmission(w, r, identity, s.admitMutationRate, fn)
}

func (s *Server) mutationWithAdmission(w http.ResponseWriter, r *http.Request, identity auth.Identity, admit func(http.ResponseWriter, *http.Request, auth.Identity) bool, fn func(*store.Store) (int, []byte, string, error)) {
	if mutationIdentityIsLimited(identity) {
		s.metricsValue().recordAgentMutation("attempted")
	}
	parts := mutationPath(r)
	key := strings.TrimSpace(r.Header.Get("Idempotency-Key"))
	if s.idempotencyReplay(w, r, identity) || !admit(w, r, identity) {
		return
	}
	requestHash := idempotencyRequestHash(r, identity)
	storeKey := idempotencyStoreKey(identity, key)
	var record store.IdempotencyRecord
	outcome := "failed"
	err := s.Store.WithMutation(r.Context(), func(st *store.Store) error {
		// An administrator may have changed access while we waited for the
		// writer. Revalidate local authority without any external identity calls.
		current, err := identity.ForWrite(st, r)
		if err != nil {
			return err
		}
		if current.Actor.ID != identity.Actor.ID || current.SessionID != identity.SessionID || idempotencyStoreKey(current, key) != storeKey || idempotencyRequestHash(r, current) != requestHash {
			return store.ErrForbidden
		}
		if key != "" {
			var found bool
			record, found, err = st.GetIdempotency(r.Context(), identity.Actor.ID, storeKey, r.Method, r.URL.Path, requestHash)
			if err != nil {
				if found {
					outcome = "mismatch"
				}
				return err
			}
			if found {
				outcome = "replayed"
				return nil
			}
		}
		if err = verifyTaskWrite(st, r, current, parts); err != nil {
			return err
		}
		record.Status, record.ResponseBody, record.ETag, err = fn(st)
		if err != nil {
			return err
		}
		record.ResponseLocation = w.Header().Get("Location")
		if key == "" {
			return nil
		}
		if err = st.SaveIdempotency(r.Context(), identity.Actor.ID, storeKey, r.Method, r.URL.Path, requestHash, record); err != nil {
			outcome = "receipt_failed"
			return err
		}
		return nil
	})
	if err != nil {
		w.Header().Del("Location")
		w.Header().Del("ETag")
		if mutationIdentityIsLimited(identity) {
			s.metricsValue().recordAgentMutation("failed")
		}
		if key != "" {
			s.metricsValue().recordIdempotency(outcome)
		}
		s.writeStoreErrorForIdentity(w, identity, err)
		return
	}
	if outcome != "replayed" {
		outcome = "committed"
		if mutationIdentityIsLimited(identity) {
			s.metricsValue().recordAgentMutation("succeeded")
		}
	}
	if key != "" {
		s.metricsValue().recordIdempotency(outcome)
	}
	s.writeReceipt(w, record)
}

func (s *Server) writeReceipt(w http.ResponseWriter, record store.IdempotencyRecord) {
	if record.ResponseLocation != "" {
		w.Header().Set("Location", record.ResponseLocation)
	}
	s.writeRaw(w, record.Status, record.ResponseBody, record.ETag)
}

// idempotencyStoreKey keeps retries for one bearer credential isolated from a
// different credential owned by the same agent actor. The database row still
// uses actor_id as its foreign key, while the token ID becomes part of the
// caller-provided key namespace. Human sessions retain actor-wide replay
// semantics because their authenticated principal is the actor itself.
func idempotencyStoreKey(identity auth.Identity, key string) string {
	if identity.IsToken {
		return "token:" + identity.Token.Token.ID + ":" + key
	}
	return key
}

// idempotencyReplay checks an existing record before handlers resolve a
// mutable resource. A missing record is deliberately not an admission: the
// caller continues through normal validation and mutation handling. Scope and
// administrator checks must run before calling this helper.
func (s *Server) idempotencyReplay(w http.ResponseWriter, r *http.Request, identity auth.Identity) bool {
	key := strings.TrimSpace(r.Header.Get("Idempotency-Key"))
	if key == "" {
		return false
	}
	if len(key) > 255 {
		s.writeError(w, http.StatusBadRequest, "invalid_idempotency_key", "Idempotency-Key is too long", nil)
		return true
	}
	requestHash := idempotencyRequestHash(r, identity)
	storeKey := idempotencyStoreKey(identity, key)
	record, found, err := s.Store.GetIdempotency(r.Context(), identity.Actor.ID, storeKey, r.Method, r.URL.Path, requestHash)
	if err != nil {
		if found {
			s.metricsValue().recordIdempotency("mismatch")
		} else {
			s.metricsValue().recordIdempotency("failed")
		}
		s.writeStoreErrorForIdentity(w, identity, err)
		return true
	}
	if !found {
		return false
	}
	s.metricsValue().recordIdempotency("replayed")
	s.writeReceipt(w, record)
	return true
}
