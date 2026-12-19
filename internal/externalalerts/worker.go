package externalalerts

import (
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/http/httptrace"
	"sync/atomic"
	"time"

	"github.com/KanterLabs/helm/internal/store"
)

const (
	// One pass handles a bounded number of deliveries inside a bounded time,
	// so a long queue or a slow provider cannot monopolize the process.
	passDeliveryBudget = 25
	passTimeBudget     = 2 * time.Minute
	// Leave a separate budget for claim, authorization and final recording.
	storageBudget = 10 * time.Second
	dialBudget    = 5 * time.Second
)

// Worker owns provider calls for one process. Several workers, in one process
// or many, may share a database: the lease decides who sends.
type Worker struct {
	store  *store.Store
	config Config
	client *http.Client
	log    func(map[string]any)
	done   chan struct{}
}

func NewWorker(data *store.Store, config Config, log func(map[string]any)) *Worker {
	transport := &http.Transport{
		// The operator's egress proxy applies to a real destination. The
		// synthetic provider is loopback and must never leave the host.
		Proxy:                  http.ProxyFromEnvironment,
		DialContext:            (&net.Dialer{Timeout: min(dialBudget, config.CallTimeout)}).DialContext,
		TLSHandshakeTimeout:    config.CallTimeout,
		ResponseHeaderTimeout:  config.CallTimeout,
		DisableKeepAlives:      true,
		MaxResponseHeaderBytes: 16 << 10,
	}
	if config.Synthetic {
		transport.Proxy = nil
	}
	client := &http.Client{Transport: transport, Timeout: config.CallTimeout,
		// A redirect would forward the signature to an unapproved destination.
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	return &Worker{store: data, config: config, client: client, log: log, done: make(chan struct{})}
}

// Run polls until ctx ends. A provider call already in flight is allowed to
// finish so its result is recorded instead of becoming uncertain.
func (w *Worker) Run(ctx context.Context) {
	defer close(w.done)
	ticker := time.NewTicker(w.config.PollInterval)
	defer ticker.Stop()
	for {
		w.pass(ctx)
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

// Wait gives the in-flight delivery its own deadline, independent of how
// long HTTP listener shutdown took. The pass stops claiming on cancellation.
func (w *Worker) Wait() error {
	ctx, cancel := context.WithTimeout(context.Background(), w.config.CallTimeout+storageBudget+time.Second)
	defer cancel()
	select {
	case <-w.done:
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}

func (w *Worker) pass(ctx context.Context) {
	deadline := time.Now().Add(passTimeBudget)
	for handled := 0; handled < passDeliveryBudget && ctx.Err() == nil && time.Now().Before(deadline); {
		// Store work uses its own bounded context: shutdown must not abandon a
		// result that the provider has already produced.
		work, cancel := context.WithTimeout(context.WithoutCancel(ctx), min(w.config.Lease, w.config.CallTimeout+storageBudget))
		delivery, claimed, progressed, err := w.store.ClaimExternalAlertDelivery(work, w.config.Lease, w.config.ProviderIdempotent)
		if err == nil && claimed {
			err = w.deliver(work, delivery)
		}
		cancel()
		if err != nil {
			w.log(map[string]any{"level": "error", "msg": "external alert pass failed", "error_class": "storage"})
			return
		}
		if !claimed && !progressed {
			return
		}
		handled++
	}
}

func (w *Worker) deliver(ctx context.Context, delivery store.ExternalAlertDelivery) error {
	started, reason, err := w.store.BeginExternalAlertCall(ctx, delivery, w.config.DestinationID, ConsentVersion)
	if err != nil || (!started && reason == "") {
		return err
	}
	result := store.ExternalAlertResult{Kind: "suppressed", Reason: reason}
	if started {
		result = w.call(ctx, delivery)
	}
	applied, err := w.store.FinishExternalAlertDelivery(ctx, delivery, result)
	if err != nil {
		return err
	}
	w.log(map[string]any{"level": "info", "msg": "external alert delivery", "outcome": result.Kind,
		"reason": result.Reason, "attempt": delivery.Attempts, "recorded": applied})
	return nil
}

// call performs exactly one provider request with no database transaction open.
func (w *Worker) call(ctx context.Context, delivery store.ExternalAlertDelivery) store.ExternalAlertResult {
	body, _ := json.Marshal(map[string]any{
		"version": 1, "event": "work.requested", "delivery_id": delivery.ID, "occurrence_id": delivery.OccurrenceID,
		"subscription_id": delivery.SubscriptionID, "link": w.config.PublicOrigin + "/alerts/" + delivery.ID,
		"sent_at": time.Now().UTC().Format(time.RFC3339),
	})
	retry := store.ExternalAlertResult{Kind: "retry", NextRetry: w.config.RetryDelay(delivery.Attempts)}
	request, err := http.NewRequestWithContext(ctx, http.MethodPost, w.config.Destination.String(), bytes.NewReader(body))
	if err != nil {
		retry.Reason = "provider_unreachable"
		return retry
	}
	request.Header.Set("Content-Type", "application/json")
	request.Header.Set("User-Agent", "helm-external-alerts/1")
	// The same key accompanies every attempt and operator retry of a delivery.
	request.Header.Set("Idempotency-Key", delivery.ProviderKey)
	if len(w.config.SigningKey) > 0 {
		mac := hmac.New(sha256.New, w.config.SigningKey)
		mac.Write(body)
		request.Header.Set("X-Helm-Signature", "sha256="+hex.EncodeToString(mac.Sum(nil)))
	}
	// GotConn runs after DNS, TCP, proxy setup and the TLS handshake, before
	// any application request bytes can be written. A write error may be a
	// partial write, so the absence of WroteRequest would not prove safety.
	// Transport callbacks may outlive Do on a timeout.
	var connected atomic.Bool
	trace := &httptrace.ClientTrace{GotConn: func(httptrace.GotConnInfo) { connected.Store(true) }}
	request = request.WithContext(httptrace.WithClientTrace(request.Context(), trace))
	response, err := w.client.Do(request)
	if err != nil {
		if !connected.Load() {
			retry.Reason = "provider_unreachable"
			return retry
		}
		if w.config.ProviderIdempotent {
			retry.Reason = "provider_no_response"
			return retry
		}
		return store.ExternalAlertResult{Kind: "uncertain", Reason: "ambiguous_response"}
	}
	defer response.Body.Close()
	_, _ = io.Copy(io.Discard, io.LimitReader(response.Body, 64<<10))
	status := response.StatusCode
	switch {
	case status >= 200 && status < 300:
		return store.ExternalAlertResult{Kind: "delivered", Status: status}
	case status == http.StatusRequestTimeout || status == http.StatusTooEarly || status == http.StatusTooManyRequests || status >= 500:
		retry.Reason, retry.Status = "provider_unavailable", status
		return retry
	default:
		// Redirects and other client errors will not succeed on a retry.
		return store.ExternalAlertResult{Kind: "rejected", Reason: "provider_rejected", Status: status}
	}
}
