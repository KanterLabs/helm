// Package externalalerts delivers optional, opt-in work alerts to a single
// operator-configured webhook. It is off unless the operator enables it, and a
// bad setting leaves it off without affecting the rest of Helm.
package externalalerts

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"net"
	"net/url"
	"os"
	"strconv"
	"strings"
	"time"
)

// ConsentVersion identifies the consent wording and payload a person agreed
// to. Raise it when either changes so earlier consent stops authorizing sends.
const ConsentVersion = 1

// PayloadFields is the complete provider payload. Nothing about the task,
// project or person is included.
var PayloadFields = []string{"version", "event", "delivery_id", "occurrence_id", "subscription_id", "link", "sent_at"}

type Config struct {
	// Requested reports that the operator turned the feature on. Enabled also
	// requires every other setting to be valid.
	Requested bool
	Enabled   bool
	// Problem is a fixed, non-secret description of the first invalid setting.
	Problem            string
	Destination        *url.URL
	DestinationID      string
	DestinationHost    string
	Synthetic          bool
	ProviderIdempotent bool
	SigningKey         []byte
	PublicOrigin       string
	PollInterval       time.Duration
	RetryBase          time.Duration
	Lease              time.Duration
	CallTimeout        time.Duration
}

// State is the operator-facing channel state before the runtime pause switch.
func (c Config) State() string {
	switch {
	case c.Enabled:
		return "active"
	case c.Requested:
		return "misconfigured"
	default:
		return "disabled"
	}
}

// FromEnv reads HELM_EXTERNAL_ALERTS_* settings. With the feature off no other
// setting is read, so an unused or mistyped value cannot change behavior.
func FromEnv(publicOrigin string) Config {
	config := Config{PollInterval: 15 * time.Second, RetryBase: 30 * time.Second, Lease: 2 * time.Minute, CallTimeout: 10 * time.Second}
	enabled, err := strconv.ParseBool(valueOr("HELM_EXTERNAL_ALERTS_ENABLED", "false"))
	if err != nil {
		config.Requested, config.Problem = true, "HELM_EXTERNAL_ALERTS_ENABLED must be true or false"
		return config
	}
	if !enabled {
		return config
	}
	config.Requested = true
	if err := config.load(publicOrigin); err != nil {
		config.Problem = err.Error()
		return config
	}
	config.Enabled = true
	return config
}

func valueOr(name, fallback string) string {
	if value := strings.TrimSpace(os.Getenv(name)); value != "" {
		return value
	}
	return fallback
}

func (c *Config) load(publicOrigin string) error {
	var err error
	if c.Synthetic, err = strconv.ParseBool(valueOr("HELM_EXTERNAL_ALERTS_SYNTHETIC", "false")); err != nil {
		return errors.New("HELM_EXTERNAL_ALERTS_SYNTHETIC must be true or false")
	}
	if c.ProviderIdempotent, err = strconv.ParseBool(valueOr("HELM_EXTERNAL_ALERTS_PROVIDER_IDEMPOTENT", "false")); err != nil {
		return errors.New("HELM_EXTERNAL_ALERTS_PROVIDER_IDEMPOTENT must be true or false")
	}
	origin, err := url.Parse(strings.TrimRight(publicOrigin, "/"))
	if err != nil || origin.Host == "" || (origin.Scheme != "https" && origin.Scheme != "http") {
		return errors.New("HELM_PUBLIC_ORIGIN is required for alert links")
	}
	c.PublicOrigin = origin.Scheme + "://" + origin.Host
	destination, err := url.Parse(valueOr("HELM_EXTERNAL_ALERTS_WEBHOOK_URL", ""))
	if err != nil || destination.Host == "" {
		return errors.New("HELM_EXTERNAL_ALERTS_WEBHOOK_URL must be an absolute URL")
	}
	if destination.User != nil || destination.Fragment != "" {
		return errors.New("HELM_EXTERNAL_ALERTS_WEBHOOK_URL must not contain credentials or a fragment")
	}
	// The only non-HTTPS destination is a loopback synthetic provider, and a
	// synthetic channel can reach nothing except loopback.
	loopback := false
	if ip := net.ParseIP(destination.Hostname()); ip != nil {
		loopback = ip.IsLoopback()
	}
	switch {
	case c.Synthetic && !(destination.Scheme == "http" && loopback):
		return errors.New("a synthetic channel requires an http loopback destination")
	case !c.Synthetic && destination.Scheme != "https":
		return errors.New("HELM_EXTERNAL_ALERTS_WEBHOOK_URL must use https")
	}
	c.Destination, c.DestinationHost = destination, destination.Hostname()
	digest := sha256.Sum256([]byte(destination.String()))
	c.DestinationID = hex.EncodeToString(digest[:16])
	if path := valueOr("HELM_EXTERNAL_ALERTS_SIGNING_KEY_FILE", ""); path != "" {
		if c.SigningKey, err = readSigningKey(path); err != nil {
			return err
		}
	}
	for _, setting := range []struct {
		name   string
		target *time.Duration
		floor  time.Duration
	}{
		{"HELM_EXTERNAL_ALERTS_POLL_INTERVAL", &c.PollInterval, 50 * time.Millisecond},
		{"HELM_EXTERNAL_ALERTS_RETRY_BASE", &c.RetryBase, 50 * time.Millisecond},
		{"HELM_EXTERNAL_ALERTS_LEASE", &c.Lease, time.Second},
		{"HELM_EXTERNAL_ALERTS_CALL_TIMEOUT", &c.CallTimeout, 100 * time.Millisecond},
	} {
		raw := valueOr(setting.name, "")
		if raw == "" {
			continue
		}
		value, err := time.ParseDuration(raw)
		if err != nil || value < setting.floor || value > time.Hour {
			return fmt.Errorf("%s must be a duration from %s to 1h", setting.name, setting.floor)
		}
		*setting.target = value
	}
	// A call must end, and its result be recorded, inside the lease.
	if c.CallTimeout*2 > c.Lease {
		return errors.New("HELM_EXTERNAL_ALERTS_LEASE must be at least twice the call timeout")
	}
	return nil
}

// readSigningKey loads the provider signing key from an owner-only regular
// file. The key is never logged, exported or returned by the API.
func readSigningKey(path string) ([]byte, error) {
	problem := errors.New("HELM_EXTERNAL_ALERTS_SIGNING_KEY_FILE must be an owner-only regular file of 16 to 4096 bytes")
	info, err := os.Lstat(path)
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0o077 != 0 || info.Size() < 16 || info.Size() > 4096 {
		return nil, problem
	}
	key, err := os.ReadFile(path)
	if err != nil {
		return nil, problem
	}
	return key, nil
}

// RetryDelay is the wait after the given failed attempt: the base delay
// quadrupled each time and capped at one hour.
func (c Config) RetryDelay(attempt int) time.Duration {
	delay := c.RetryBase
	for step := 1; step < attempt && delay < time.Hour; step++ {
		delay *= 4
	}
	return min(delay, time.Hour)
}
