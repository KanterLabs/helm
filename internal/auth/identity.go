package auth

import (
	"errors"
	"net/http"

	"github.com/KanterLabs/helm/internal/store"
)

type Identity struct {
	Actor   store.Actor
	IsToken bool
	Token   store.AuthToken
	// SessionID is populated for local cookie identities and is never a secret.
	SessionID string
	// DevelopmentBypass is true only for the explicitly configured disabled
	// authentication mode. It keeps existing local development fixtures usable
	// without making the bypass available to Cloudflare or bearer callers.
	DevelopmentBypass bool
}

func (i Identity) HasScope(scope string) bool {
	if i.Actor.DisabledAt != nil {
		return false
	}
	if i.IsToken {
		return i.Token.Scopes[scope]
	}
	return i.DevelopmentBypass || i.IsWorkspaceMember()
}

func (i Identity) CanProject(projectID string) bool {
	if i.Actor.DisabledAt != nil {
		return false
	}
	if i.DevelopmentBypass {
		return true
	}
	if i.IsToken {
		if !i.Token.ProjectsScoped {
			return true
		}
		return i.Token.Projects[projectID]
	}
	if i.IsAdmin() {
		return true
	}
	for _, allowed := range i.Actor.ProjectIDs {
		if allowed == projectID {
			return true
		}
	}
	return false
}

func (i Identity) IsWorkspaceMember() bool {
	return i.Actor.DisabledAt == nil && (i.IsToken || i.DevelopmentBypass || (i.Actor.Kind == "human" && i.Actor.WorkspaceRole != ""))
}

func (i Identity) IsAdmin() bool {
	return i.Actor.DisabledAt == nil && !i.IsToken && i.Actor.Kind == "human" && (i.DevelopmentBypass || store.IsWorkspaceAdminRole(i.Actor.WorkspaceRole))
}

// ForWrite reloads local grants under a writer lock. External assertions have
// already been verified on request admission and never do network I/O here.
func (i Identity) ForWrite(st *store.Store, r *http.Request) (Identity, error) {
	var err error
	switch {
	case i.IsToken:
		i.Token, err = st.RecheckToken(r.Context(), i.Token.Token.ID, i.Actor.ID)
		i.Actor = i.Token.Actor
	case i.SessionID != "":
		cookie, e := r.Cookie(sessionCookie)
		if e != nil {
			return Identity{}, store.ErrForbidden
		}
		var session store.Session
		i.Actor, session, err = st.SessionForToken(r.Context(), cookie.Value)
		i.SessionID = session.ID
	default:
		i.Actor, err = st.GetActor(r.Context(), i.Actor.ID)
	}
	if errors.Is(err, store.ErrNotFound) {
		return Identity{}, store.ErrForbidden
	}
	if err != nil {
		return Identity{}, err
	}
	if !i.IsWorkspaceMember() {
		return Identity{}, store.ErrForbidden
	}
	return i, nil
}
