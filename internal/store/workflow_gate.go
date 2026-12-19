package store

import (
	"context"
	"os"
	"strings"
)

// AgentWorkflowEnabled gates creation of new requests. Guards, reads, replay
// and resolution must continue to work if the operator disables submission.
func AgentWorkflowEnabled(_ context.Context) bool {
	return strings.EqualFold(strings.TrimSpace(os.Getenv("HELM_AGENT_WORKFLOW_V2")), "true")
}
