package httpapi

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"sync"

	"github.com/KanterLabs/helm/internal/auth"
	"github.com/KanterLabs/helm/internal/externalalerts"
	"github.com/KanterLabs/helm/internal/store"
)

// Optional external alerts (overhaul track F). The channel is off unless the
// operator enables it. These routes are separate from the in-app notification
// routes, which keep working whatever happens here.

type externalAlertsRuntime struct {
	once   sync.Once
	config externalalerts.Config
	mu     sync.Mutex
	worker *externalalerts.Worker
	cancel context.CancelFunc
}

func (s *Server) externalAlertConfig() externalalerts.Config {
	s.externalAlerts.once.Do(func() { s.externalAlerts.config = externalalerts.FromEnv(s.Cfg.PublicOrigin) })
	return s.externalAlerts.config
}

// StartExternalAlerts runs the provider worker when the operator enabled the
// channel. With the channel off it starts nothing and makes no outbound call.
func (s *Server) StartExternalAlerts(ctx context.Context) {
	config := s.externalAlertConfig()
	if config.Requested && !config.Enabled {
		// The problem text is fixed wording and never contains a setting value.
		s.logJSON(map[string]any{"level": "error", "msg": "external alerts are off: invalid configuration", "problem": config.Problem})
	}
	if !config.Enabled {
		return
	}
	runtime := &s.externalAlerts
	runtime.mu.Lock()
	defer runtime.mu.Unlock()
	if runtime.worker != nil {
		return
	}
	workerCtx, cancel := context.WithCancel(ctx)
	runtime.worker, runtime.cancel = externalalerts.NewWorker(s.Store, config, s.logJSON), cancel
	s.logJSON(map[string]any{"level": "info", "msg": "external alerts worker started", "synthetic": config.Synthetic})
	go runtime.worker.Run(workerCtx)
}

// StopExternalAlerts stops polling and waits on the worker's own drain budget.
func (s *Server) StopExternalAlerts() error {
	runtime := &s.externalAlerts
	runtime.mu.Lock()
	worker, cancel := runtime.worker, runtime.cancel
	runtime.worker, runtime.cancel = nil, nil
	runtime.mu.Unlock()
	if worker == nil {
		return nil
	}
	cancel()
	return worker.Wait()
}

func (s *Server) dispatchExternalAlerts(w http.ResponseWriter, r *http.Request, identity auth.Identity, parts []string) bool {
	switch {
	case len(parts) == 2 && parts[0] == "external-alerts" && parts[1] == "subscription":
		s.externalAlertSubscription(w, r, identity)
	case len(parts) == 3 && parts[0] == "external-alerts" && parts[1] == "links":
		s.externalAlertLink(w, r, identity, parts[2])
	case len(parts) >= 2 && parts[0] == "admin" && parts[1] == "external-alerts":
		s.externalAlertOperations(w, r, identity, parts[2:])
	default:
		return false
	}
	return true
}

// requireExternalAlertHuman keeps consent and links personal: an agent bearer
// token can neither subscribe nor open a link on someone's behalf.
func requireExternalAlertHuman(w http.ResponseWriter, identity auth.Identity) bool {
	if !identity.IsToken && identity.Actor.Kind == "human" && identity.Actor.DisabledAt == nil {
		return true
	}
	sDummyWriteError(w, http.StatusForbidden, "forbidden", "a signed-in person is required", nil)
	return false
}

type externalAlertChannelView struct {
	State              string   `json:"state"`
	Destination        string   `json:"destination"`
	ConsentVersion     int      `json:"consent_version"`
	PayloadFields      []string `json:"payload_fields"`
	Synthetic          bool     `json:"synthetic"`
	ProviderIdempotent *bool    `json:"provider_idempotent,omitempty"`
	MaxAttempts        *int     `json:"max_attempts,omitempty"`
	Problem            string   `json:"problem,omitempty"`
}

func (s *Server) externalAlertChannel(ctx context.Context, data *store.Store) (externalAlertChannelView, error) {
	config := s.externalAlertConfig()
	view := externalAlertChannelView{State: config.State(), Destination: config.DestinationHost,
		ConsentVersion: externalalerts.ConsentVersion, PayloadFields: externalalerts.PayloadFields, Synthetic: config.Synthetic}
	if config.Enabled {
		paused, err := data.ExternalAlertChannelPaused(ctx)
		if err != nil {
			return view, err
		}
		if paused {
			view.State = "paused"
		}
	}
	return view, nil
}

type externalAlertSubscriptionView struct {
	store.ExternalAlertSubscription
	DestinationCurrent bool `json:"destination_current"`
}

func (s *Server) externalAlertSubscriptionBody(ctx context.Context, data *store.Store, actorID string) ([]byte, error) {
	channel, err := s.externalAlertChannel(ctx, data)
	if err != nil {
		return nil, err
	}
	sub, found, err := data.GetExternalAlertSubscription(ctx, actorID)
	if err != nil {
		return nil, err
	}
	config := s.externalAlertConfig()
	var view *externalAlertSubscriptionView
	if found {
		current := config.Enabled && sub.DestinationID == config.DestinationID && sub.ConsentVersion == externalalerts.ConsentVersion
		view = &externalAlertSubscriptionView{ExternalAlertSubscription: sub, DestinationCurrent: current}
	}
	return json.Marshal(map[string]any{"available": config.Enabled, "channel": channel, "subscription": view})
}

func (s *Server) externalAlertSubscription(w http.ResponseWriter, r *http.Request, identity auth.Identity) {
	if !requireExternalAlertHuman(w, identity) {
		return
	}
	actorID := identity.Actor.ID
	switch r.Method {
	case http.MethodGet:
		body, err := s.externalAlertSubscriptionBody(r.Context(), s.Store, actorID)
		if err != nil {
			s.writeStoreError(w, err)
			return
		}
		s.writeRaw(w, http.StatusOK, body, "")
	case http.MethodPut:
		var payload struct {
			Consent        *bool `json:"consent"`
			ConsentVersion *int  `json:"consent_version"`
			Paused         *bool `json:"paused"`
		}
		fields, err := decodeJSONObject(r, &payload)
		if err != nil {
			s.writeError(w, http.StatusBadRequest, "invalid_json", "request body is invalid", nil)
			return
		}
		for name := range fields {
			if name != "consent" && name != "consent_version" && name != "paused" {
				s.writeError(w, http.StatusBadRequest, "invalid_request", "unknown subscription field: "+name, nil)
				return
			}
		}
		if err := rejectJSONNull(fields, "paused"); err != nil {
			s.writeStoreError(w, err)
			return
		}
		// Pausing never grants consent. A resume still requires a current
		// subscription and a configured destination.
		pauseOnly := len(fields) == 1 && payload.Paused != nil
		if !pauseOnly && (payload.Consent == nil || !*payload.Consent || payload.ConsentVersion == nil) {
			s.writeError(w, http.StatusBadRequest, "consent_required", "explicit consent to the current terms is required", map[string]any{"consent_version": externalalerts.ConsentVersion})
			return
		}
		config := s.externalAlertConfig()
		if !config.Enabled && !(pauseOnly && *payload.Paused) {
			s.writeError(w, http.StatusConflict, "external_alerts_disabled", "external alerts are not enabled on this installation", nil)
			return
		}
		if !pauseOnly && *payload.ConsentVersion != externalalerts.ConsentVersion {
			s.writeError(w, http.StatusConflict, "consent_outdated", "review the current terms before subscribing", map[string]any{"consent_version": externalalerts.ConsentVersion})
			return
		}
		s.mutation(w, r, identity, func(st *store.Store) (int, []byte, string, error) {
			if err := st.SaveExternalAlertSubscription(r.Context(), actorID, config.DestinationID, externalalerts.ConsentVersion, payload.Paused, !pauseOnly); err != nil {
				return 0, nil, "", err
			}
			body, err := s.externalAlertSubscriptionBody(r.Context(), st, actorID)
			return http.StatusOK, body, "", err
		})
	case http.MethodDelete:
		// Opting out works even while the channel is off or misconfigured.
		s.mutation(w, r, identity, func(st *store.Store) (int, []byte, string, error) {
			if err := st.DeleteExternalAlertSubscription(r.Context(), actorID); err != nil {
				return 0, nil, "", err
			}
			body, err := s.externalAlertSubscriptionBody(r.Context(), st, actorID)
			return http.StatusOK, body, "", err
		})
	default:
		s.writeError(w, http.StatusMethodNotAllowed, "method_not_allowed", "method not allowed", nil)
	}
}

// externalAlertLink re-authorizes an alert link after the normal session
// gate. Possessing a link grants nothing.
func (s *Server) externalAlertLink(w http.ResponseWriter, r *http.Request, identity auth.Identity, id string) {
	if !requireExternalAlertHuman(w, identity) {
		return
	}
	if r.Method != http.MethodGet {
		s.writeError(w, http.StatusMethodNotAllowed, "method_not_allowed", "method not allowed", nil)
		return
	}
	link, err := s.Store.ResolveExternalAlertLink(r.Context(), identity.Actor.ID, id)
	if err != nil {
		s.writeStoreError(w, err)
		return
	}
	w.Header().Set("Cache-Control", "no-store")
	s.writeJSON(w, http.StatusOK, link)
}

func (s *Server) externalAlertOperations(w http.ResponseWriter, r *http.Request, identity auth.Identity, parts []string) {
	if !requireAdmin(w, identity) {
		return
	}
	switch {
	case len(parts) == 0 && r.Method == http.MethodGet:
		s.externalAlertOverview(w, r)
	case len(parts) == 1 && parts[0] == "channel" && r.Method == http.MethodPut:
		s.externalAlertSwitch(w, r, identity)
	case len(parts) == 1 && parts[0] == "deliveries" && r.Method == http.MethodGet:
		s.externalAlertDeliveries(w, r)
	case len(parts) == 3 && parts[0] == "deliveries" && parts[2] == "retry" && r.Method == http.MethodPost:
		s.externalAlertRetry(w, r, identity, parts[1])
	case len(parts) <= 1 || (len(parts) == 3 && parts[0] == "deliveries" && parts[2] == "retry"):
		s.writeError(w, http.StatusMethodNotAllowed, "method_not_allowed", "method not allowed", nil)
	default:
		s.writeError(w, http.StatusNotFound, "not_found", "route not found", nil)
	}
}

func (s *Server) externalAlertOverviewBody(ctx context.Context, data *store.Store) ([]byte, error) {
	channel, err := s.externalAlertChannel(ctx, data)
	if err != nil {
		return nil, err
	}
	config := s.externalAlertConfig()
	idempotent, attempts := config.ProviderIdempotent, store.ExternalAlertMaxAttempts
	channel.ProviderIdempotent, channel.MaxAttempts, channel.Problem = &idempotent, &attempts, config.Problem
	summary, err := data.ExternalAlertSummary(ctx)
	if err != nil {
		return nil, err
	}
	audit, err := data.ListExternalAlertAudit(ctx, 20)
	if err != nil {
		return nil, err
	}
	return json.Marshal(map[string]any{"channel": channel, "counts": summary.Counts, "subscriptions": summary.Subscriptions,
		"oldest_waiting_seconds": summary.OldestWaitingSeconds, "audit": audit})
}

func (s *Server) externalAlertOverview(w http.ResponseWriter, r *http.Request) {
	body, err := s.externalAlertOverviewBody(r.Context(), s.Store)
	if err != nil {
		s.writeStoreError(w, err)
		return
	}
	s.writeRaw(w, http.StatusOK, body, "")
}

func (s *Server) externalAlertSwitch(w http.ResponseWriter, r *http.Request, identity auth.Identity) {
	var payload struct {
		Paused *bool   `json:"paused"`
		Reason *string `json:"reason"`
	}
	fields, err := decodeJSONObject(r, &payload)
	if err != nil {
		s.writeError(w, http.StatusBadRequest, "invalid_json", "request body is invalid", nil)
		return
	}
	for name := range fields {
		if name != "paused" && name != "reason" {
			s.writeError(w, http.StatusBadRequest, "invalid_request", "unknown channel field: "+name, nil)
			return
		}
	}
	if payload.Paused == nil || payload.Reason == nil {
		s.writeError(w, http.StatusBadRequest, "invalid_request", "paused and reason are required", nil)
		return
	}
	s.mutation(w, r, identity, func(st *store.Store) (int, []byte, string, error) {
		if err := st.SetExternalAlertChannelPaused(r.Context(), identity.Actor.ID, *payload.Paused, *payload.Reason); err != nil {
			return 0, nil, "", err
		}
		body, err := s.externalAlertOverviewBody(r.Context(), st)
		return http.StatusOK, body, "", err
	})
}

func (s *Server) externalAlertDeliveries(w http.ResponseWriter, r *http.Request) {
	limit, offset, err := parsePagination(r, 50)
	if err != nil {
		s.writeError(w, http.StatusBadRequest, "invalid_request", err.Error(), nil)
		return
	}
	outcome := r.URL.Query().Get("outcome")
	if outcome != "" && !store.ValidExternalAlertOutcome(outcome) {
		s.writeError(w, http.StatusBadRequest, "invalid_request", "outcome is not a delivery outcome", nil)
		return
	}
	items, more, err := s.Store.ListExternalAlertDeliveries(r.Context(), outcome, limit, offset)
	if err != nil {
		s.writeStoreError(w, err)
		return
	}
	next := ""
	if more {
		next = encodeCursor(offset + len(items))
	}
	s.writeCollection(w, items, next)
}

func (s *Server) externalAlertRetry(w http.ResponseWriter, r *http.Request, identity auth.Identity, id string) {
	var payload struct {
		Acknowledge *bool `json:"acknowledge_duplicate_risk"`
	}
	fields, err := decodeJSONObject(r, &payload)
	if err != nil {
		s.writeError(w, http.StatusBadRequest, "invalid_json", "request body is invalid", nil)
		return
	}
	for name := range fields {
		if name != "acknowledge_duplicate_risk" {
			s.writeError(w, http.StatusBadRequest, "invalid_request", "unknown retry field: "+name, nil)
			return
		}
	}
	acknowledged := payload.Acknowledge != nil && *payload.Acknowledge
	if s.idempotencyReplay(w, r, identity) {
		return
	}
	// Name the refusal precisely before taking the writer. The store repeats
	// the state check inside the transaction.
	current, err := s.Store.GetExternalAlertDelivery(r.Context(), id)
	switch {
	case errors.Is(err, store.ErrNotFound):
		s.writeError(w, http.StatusNotFound, "not_found", "delivery not found", nil)
		return
	case err != nil:
		s.writeStoreError(w, err)
		return
	case current.Outcome == "uncertain" && !acknowledged:
		s.writeError(w, http.StatusConflict, "duplicate_risk_unacknowledged", "the provider may already have accepted this alert; acknowledge the duplicate risk to send it again", nil)
		return
	case !current.Retryable:
		s.writeError(w, http.StatusConflict, "delivery_not_retryable", "only an exhausted or uncertain delivery can be retried", map[string]any{"outcome": current.Outcome})
		return
	}
	s.mutation(w, r, identity, func(st *store.Store) (int, []byte, string, error) {
		if err := st.RetryExternalAlertDelivery(r.Context(), identity.Actor.ID, id, acknowledged); err != nil {
			return 0, nil, "", err
		}
		view, err := st.GetExternalAlertDelivery(r.Context(), id)
		if err != nil {
			return 0, nil, "", err
		}
		body, err := json.Marshal(view)
		return http.StatusOK, body, "", err
	})
}
