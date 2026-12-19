package httpapi

import (
	"net/http"
	"strings"

	"github.com/KanterLabs/helm/internal/auth"
	"github.com/KanterLabs/helm/internal/store"
)

// Recheck the current project after acquiring the writer. Filing a ticket can
// change it between the handler's optimistic lookup and the actual write.
// Replays precede the check so a successful transfer is still recoverable.
func verifyTaskWrite(st *store.Store, r *http.Request, id auth.Identity, parts []string) error {
	if len(parts) < 2 || parts[0] != "tasks" {
		return nil
	}
	var binding []store.AgentAdmissionSession
	if id.IsToken {
		supplied := r.Header.Get(agentAdmissionSessionHeader) != "" || r.Header.Get(agentAdmissionFenceHeader) != ""
		// Existing claim acquisition has its own legacy-adoption check and error.
		if supplied || (store.AgentWorkflowEnabled(r.Context()) && (len(parts) != 3 || parts[2] != "claim" && parts[2] != "watch")) {
			binding = agentAdmissionSession(r, id)
		}
	}
	project, err := st.VerifyTaskWrite(r.Context(), parts[1], id.Actor.ID, binding)
	if err != nil {
		return err
	}
	if !id.CanProject(project) {
		return store.ErrForbidden
	}
	return nil
}

func mutationPath(r *http.Request) []string {
	return splitPath(strings.TrimPrefix(r.URL.Path, "/api/v1"))
}
