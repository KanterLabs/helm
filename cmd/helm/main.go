package main

import (
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"syscall"
	"time"

	"github.com/KanterLabs/helm/internal/auth"
	"github.com/KanterLabs/helm/internal/betaswitch"
	"github.com/KanterLabs/helm/internal/codexruntime"
	"github.com/KanterLabs/helm/internal/config"
	"github.com/KanterLabs/helm/internal/db"
	"github.com/KanterLabs/helm/internal/deployadmission"
	"github.com/KanterLabs/helm/internal/httpapi"
	"github.com/KanterLabs/helm/internal/publicendpoint"
	"github.com/KanterLabs/helm/internal/store"
)

const (
	healthcheckURL     = "http://127.0.0.1:8080/healthz"
	readinesscheckURL  = "http://127.0.0.1:8080/readyz"
	healthcheckTimeout = 2 * time.Second
	healthcheckMaxBody = 64 * 1024
)

func main() {
	log.SetFlags(0)
	// The reserved private mount always requires admission, including when an
	// older Compose profile invokes this binary through its default entrypoint.
	// Check before configuration, CLI database handling, or embedded migrations.
	// These two commands never open application data or acquire a writer lease.
	readOnlyCommand := len(os.Args) > 1 && (os.Args[1] == "healthcheck" || os.Args[1] == "migration-info")
	if !readOnlyCommand {
		lease, err := deployadmission.Acquire()
		if err != nil {
			fatalLog("private runtime admission failed", "admission_denied")
		}
		defer lease.Close()
	}
	if len(os.Args) > 1 {
		switch os.Args[1] {
		case "healthcheck":
			if len(os.Args) != 2 {
				fatalLog("healthcheck does not accept arguments", "invalid_arguments")
			}
			if err := runHealthcheck(); err != nil {
				errorLog("healthcheck failed", err)
				os.Exit(1)
			}
			return
		case "migration-info":
			if len(os.Args) != 2 {
				fatalLog("migration-info does not accept arguments", "invalid_arguments")
			}
			if err := runMigrationInfo(os.Stdout); err != nil {
				errorLog("migration info failed", err)
				os.Exit(1)
			}
			return
		case "schema-preflight", "migration-preflight":
			if len(os.Args) != 3 {
				fatalLog("schema preflight requires exactly one database path", "invalid_arguments")
			}
			if err := runSchemaPreflight(context.Background(), os.Args[2], os.Stdout); err != nil {
				errorLog("schema preflight failed", err)
				os.Exit(1)
			}
			return
		case "migration-apply":
			if len(os.Args) != 3 {
				fatalLog("migration apply requires exactly one staged database path", "invalid_arguments")
			}
			if err := runMigrationApply(context.Background(), os.Args[2], os.Stdout); err != nil {
				errorLog("migration apply failed", err)
				os.Exit(1)
			}
			return
		default:
			fatalLog("unknown command", "invalid_command")
		}
	}
	cfg, err := config.FromEnv()
	if err != nil {
		fatalLog("configuration failed", classifyMainError(err))
	}
	ctx := context.Background()
	database, err := db.Open(ctx, cfg.DB)
	if err != nil {
		fatalLog("database open failed", classifyMainError(err))
	}
	defer database.Close()
	data := store.New(database)
	if cfg.DemoSeed {
		// Demo data must not create a passwordless human in local-auth mode;
		// doing so would make first-run setup appear complete with no usable
		// login. Disabled mode already has an explicit development actor.
		seedActorID := ""
		if cfg.AuthMode == "disabled" {
			actor, seedErr := data.EnsureDisabledActor(ctx)
			if seedErr != nil {
				fatalLog("demo actor seed failed", classifyMainError(seedErr))
			}
			seedActorID = actor.ID
		}
		if seedErr := data.SeedDemo(ctx, seedActorID); seedErr != nil {
			fatalLog("demo data seed failed", classifyMainError(seedErr))
		}
	}
	if cfg.CoolifyIntake.Project != "" {
		log.Printf(`{"level":"warn","msg":"HELM_COOLIFY_PROJECT is deprecated and ignored: Coolify tickets land in the ticket queue"}`)
	}
	manager := auth.NewManager(data, cfg)
	codexManager := codexruntime.NewManager(codexruntime.Options{
		Binary:     cfg.CodexBinary,
		HomeRoot:   cfg.CodexHomeRoot,
		WorkingDir: ".",
	})
	var betaSwitchClient betaswitch.Client
	if cfg.BetaSwitchEnabled {
		client, clientErr := betaswitch.NewClient(cfg.BetaSwitchSocket)
		if clientErr != nil {
			fatalLog("beta switch broker configuration failed", classifyMainError(clientErr))
		}
		betaSwitchClient = client
	}
	api := httpapi.NewWithBetaSwitch(data, manager, cfg, betaSwitchClient, codexManager)
	var hooksServer *http.Server
	if cfg.PublicEndpoints.HooksAddr != "" {
		api.PublicEndpoints = publicendpoint.NewManager(publicendpoint.Config{
			APIBase:       cfg.PublicEndpoints.CloudflareAPIBase,
			Binary:        cfg.PublicEndpoints.CloudflaredBinary,
			HookService:   "http://" + cfg.PublicEndpoints.HooksAddr,
			TokenDir:      filepath.Join(filepath.Dir(cfg.DB), "public-endpoints"),
			ProbeOrigin:   cfg.PublicEndpoints.ProbeOrigin,
			OAuthClientID: cfg.PublicEndpoints.OAuth.ClientID,
			OAuthRelayURL: cfg.PublicEndpoints.OAuth.RelayURL,
			DashboardURL:  cfg.PublicEndpoints.OAuth.DashboardURL,
			PublicOrigin:  cfg.PublicOrigin,
		}, data)
		hooksServer = &http.Server{Addr: cfg.PublicEndpoints.HooksAddr, Handler: httpapi.NewPublicHooksHandler(api), ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 15 * time.Second, WriteTimeout: time.Minute, IdleTimeout: 60 * time.Second, MaxHeaderBytes: 64 * 1024}
		go func() {
			log.Printf(`{"level":"info","msg":"helm public hooks listener started","addr":%q}`, cfg.PublicEndpoints.HooksAddr)
			// Public endpoints are optional: a busy port must not stop Helm.
			if serveErr := hooksServer.ListenAndServe(); serveErr != nil && !errors.Is(serveErr, http.ErrServerClosed) {
				errorLog("public hooks listener stopped", serveErr)
			}
		}()
		if resumeErr := api.PublicEndpoints.Resume(ctx); resumeErr != nil {
			errorLog("public endpoint resume failed", resumeErr)
		}
	}
	server := &http.Server{Addr: cfg.Addr, Handler: api, ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 15 * time.Second, WriteTimeout: 2 * time.Minute, IdleTimeout: 60 * time.Second, MaxHeaderBytes: 64 * 1024}
	var privateServer *http.Server
	var privateListener net.Listener
	if cfg.AuthMode == "tailnet" {
		privateHandler, handlerErr := httpapi.NewTailnetPrivateHandler(api, cfg.TailnetAllowedPeerIPs)
		if handlerErr != nil {
			fatalLog("tailnet private listener configuration failed", classifyMainError(handlerErr))
		}
		certificate, certErr := tls.LoadX509KeyPair(cfg.TailnetTLSCertFile, cfg.TailnetTLSKeyFile)
		if certErr != nil {
			fatalLog("tailnet private TLS configuration failed", classifyMainError(certErr))
		}
		privateListener, err = net.Listen("tcp", cfg.TailnetTLSAddr)
		if err != nil {
			fatalLog("tailnet private listener failed", classifyMainError(err))
		}
		privateListener = tls.NewListener(privateListener, &tls.Config{MinVersion: tls.VersionTLS12, Certificates: []tls.Certificate{certificate}})
		privateServer = &http.Server{Handler: privateHandler, ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 15 * time.Second, WriteTimeout: 2 * time.Minute, IdleTimeout: 60 * time.Second, MaxHeaderBytes: 64 * 1024}
	}
	go func() {
		log.Printf(`{"level":"info","msg":"helm listening","addr":%q}`, cfg.Addr)
		if err := server.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
			errorLog("server stopped unexpectedly", err)
			os.Exit(1)
		}
	}()
	if privateServer != nil {
		go func() {
			log.Printf(`{"level":"info","msg":"helm tailnet private listener started","addr":%q}`, cfg.TailnetTLSAddr)
			if serveErr := privateServer.Serve(privateListener); serveErr != nil && !errors.Is(serveErr, http.ErrServerClosed) {
				errorLog("tailnet private listener stopped unexpectedly", serveErr)
				os.Exit(1)
			}
		}()
	}
	signalCtx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	go api.RunRequestActivityFlusher(signalCtx)
	remindersDone := make(chan struct{})
	go func() {
		defer close(remindersDone)
		if store.AgentWorkflowEnabled(signalCtx) {
			data.RunWorkReminders(signalCtx, func(err error) { errorLog("work reminder pass failed", err) })
		}
	}()
	// The neglect-signal projector seeds and tails in the background; the
	// listeners above are already serving and /readyz never waits for it.
	if err := api.StartTaskActivitySignalProjector(signalCtx); err != nil {
		errorLog("task activity signal projector start failed", err)
	}
	// Optional outbound alerts start only when the operator enabled them.
	api.StartExternalAlerts(signalCtx)
	<-signalCtx.Done()
	shutdownCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if api.PublicEndpoints != nil {
		api.PublicEndpoints.Shutdown()
	}
	if hooksServer != nil {
		if err := hooksServer.Shutdown(shutdownCtx); err != nil {
			errorLog("public hooks listener shutdown failed", err)
		}
	}
	if err := server.Shutdown(shutdownCtx); err != nil {
		errorLog("server shutdown failed", err)
	}
	if privateServer != nil {
		if err := privateServer.Shutdown(shutdownCtx); err != nil {
			errorLog("tailnet private listener shutdown failed", err)
		}
	}
	select {
	case <-remindersDone:
	case <-shutdownCtx.Done():
		errorLog("work reminders shutdown failed", shutdownCtx.Err())
	}
	// Requests are drained; stop the projector before the database closes.
	// An interrupted pass commits nothing and the next start resumes.
	if err := api.StopTaskActivitySignalProjector(shutdownCtx); err != nil {
		errorLog("task activity signal projector shutdown failed", err)
	}
	if err := codexManager.Close(shutdownCtx); err != nil {
		errorLog("Codex shutdown failed", err)
	}
	// Record requests handled since the last periodic flush, including those
	// drained by Shutdown above, so a deploy or restart does not lose counts.
	if err := api.FlushRequestActivity(shutdownCtx); err != nil {
		errorLog("request activity flush failed", err)
	}
	// The signal already stopped polling. Drain any provider response with
	// its own call and storage budget before deferred database closure.
	if err := api.StopExternalAlerts(); err != nil {
		errorLog("external alert worker shutdown failed", err)
	}
}

func fatalLog(message, class string) {
	errorLogClass(message, class)
	os.Exit(1)
}

func errorLog(message string, err error) {
	errorLogClass(message, classifyMainError(err))
}

func errorLogClass(message, class string) {
	if class == "" {
		class = "internal"
	}
	log.Printf(`{"level":"error","msg":%q,"error_class":%q}`, message, class)
}

func classifyMainError(err error) string {
	if err == nil {
		return "unknown"
	}
	switch {
	case errors.Is(err, context.Canceled):
		return "canceled"
	case errors.Is(err, context.DeadlineExceeded):
		return "deadline"
	case errors.Is(err, os.ErrNotExist):
		return "not_found"
	case errors.Is(err, os.ErrPermission):
		return "permission"
	default:
		return "internal"
	}
}

func runMigrationInfo(output io.Writer) error {
	version, digest, err := db.EmbeddedSchema()
	if err != nil {
		return err
	}
	// Recovery must guard existing data even when new submissions and
	// outbound delivery are disabled. Announce writer support independently
	// of the active feature flags and the migration number.
	const writers = "work-requests-v1,project-capacity-v1,external-alerts-v1"
	_, err = fmt.Fprintf(output, "latest_schema_version=%d\nmigration_digest=%s\nwriter_capabilities=%s\n", version, digest, writers)
	return err
}

func runSchemaPreflight(ctx context.Context, sourcePath string, output io.Writer) error {
	inspection, err := db.Preflight(ctx, sourcePath)
	if err != nil {
		return err
	}
	if _, err := fmt.Fprintf(output, "schema_version=%d\nlatest_schema_version=%d\nmigration_digest=%s\nintegrity_check=ok\nforeign_key_check=ok\nstatus=ok\n", inspection.SchemaVersion, inspection.EmbeddedSchemaVersion, inspection.MigrationDigest); err != nil {
		return err
	}
	return nil
}

func runMigrationApply(ctx context.Context, candidatePath string, output io.Writer) error {
	inspection, err := db.MigrateCandidate(ctx, candidatePath)
	if err != nil {
		return err
	}
	if _, err := fmt.Fprintf(output, "schema_version=%d\nlatest_schema_version=%d\nmigration_digest=%s\nintegrity_check=ok\nforeign_key_check=ok\nstatus=ok\n", inspection.SchemaVersion, inspection.EmbeddedSchemaVersion, inspection.MigrationDigest); err != nil {
		return err
	}
	return nil
}

func runHealthcheck() error {
	transport, ok := http.DefaultTransport.(*http.Transport)
	if !ok {
		return fmt.Errorf("unexpected default HTTP transport")
	}
	transport = transport.Clone()
	// The endpoints are intentionally fixed to loopback. Do not allow proxy
	// environment variables to turn a local liveness/readiness check into an
	// outbound request.
	transport.Proxy = nil
	client := &http.Client{
		Transport: transport,
		Timeout:   healthcheckTimeout,
		CheckRedirect: func(*http.Request, []*http.Request) error {
			return http.ErrUseLastResponse
		},
	}
	defer transport.CloseIdleConnections()

	ctx, cancel := context.WithTimeout(context.Background(), healthcheckTimeout)
	defer cancel()
	if err := checkHealth(ctx, client, healthcheckURL); err != nil {
		return err
	}
	return checkHealth(ctx, client, readinesscheckURL)
}

func checkHealth(ctx context.Context, client *http.Client, endpoint string) error {
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint, nil)
	if err != nil {
		return fmt.Errorf("create request: %w", err)
	}
	response, err := client.Do(request)
	if err != nil {
		return fmt.Errorf("request failed: %w", err)
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		return fmt.Errorf("endpoint returned %s", response.Status)
	}
	body, err := io.ReadAll(io.LimitReader(response.Body, healthcheckMaxBody+1))
	if err != nil {
		return fmt.Errorf("read response: %w", err)
	}
	if len(body) > healthcheckMaxBody {
		return fmt.Errorf("response exceeds %d bytes", healthcheckMaxBody)
	}
	var payload struct {
		Status string `json:"status"`
	}
	if err := json.Unmarshal(body, &payload); err != nil {
		return fmt.Errorf("invalid health JSON: %w", err)
	}
	if payload.Status != "ok" {
		return fmt.Errorf("health status is %q", payload.Status)
	}
	return nil
}
