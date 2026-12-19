package store

import (
	"context"
	"errors"
	"path/filepath"
	"testing"
	"time"

	"github.com/KanterLabs/helm/internal/db"
)

// A second lease can deadlock a one-connection pool, and a separate snapshot
// misses newly admitted rows. A borrowed reader must never commit the writer.
// Exercise page, eligibility and session responses against real SQLite, then
// force a failure after rendering and verify that no project escaped.
func TestProjectionUsesMutationSnapshot(t *testing.T) {
	database, err := db.Open(context.Background(), filepath.Join(t.TempDir(), "snapshot.db"))
	if err != nil {
		t.Fatal(err)
	}
	defer database.Close()
	database.SetMaxOpenConns(1)
	root := New(database)
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	stop := errors.New("synthetic response interruption")
	err = root.WithMutation(ctx, func(st *Store) error {
		actor, err := st.EnsureDisabledActor(ctx)
		if err != nil {
			return err
		}
		key, title := "SNAP", "Synthetic projection"
		project, err := st.CreateProject(ctx, ProjectInput{Key: &key, Name: &title}, actor.ID)
		if err != nil {
			return err
		}
		task, err := st.CreateTask(ctx, project.ID, TaskInput{Title: &title}, actor.ID)
		if err != nil {
			return err
		}
		page, err := st.ListTaskPage(ctx, project.ID, TaskFilter{Limit: 5})
		if err != nil {
			return err
		}
		if len(page.Tasks) != 1 || page.Tasks[0].ID != task.ID {
			return errors.New("page missed pending task")
		}
		agent, err := st.CreateAgent(ctx, Actor{Kind: "agent", Name: "Synthetic reader", ProjectIDs: []string{project.ID}}, actor.ID, "")
		if err != nil {
			return err
		}
		token, _, err := st.CreateTokenBy(ctx, agent.ID, actor.ID, "Synthetic grant", []string{"tasks:read", "tasks:write", "tasks:claim"}, []string{project.ID}, nil)
		if err != nil {
			return err
		}
		if _, err = st.AgentAdmissionEligibility(ctx, project.ID, agent.ID, token.ID); err != nil {
			return err
		}
		if _, err = st.CurrentAgentAdmission(ctx, project.ID, agent.ID, token.ID, "synthetic-session"); !errors.Is(err, ErrAgentAdmissionNotFound) {
			return errors.New("session query missed pending authority")
		}
		return stop
	})
	if !errors.Is(err, stop) {
		t.Fatalf("snapshot read: %v", err)
	}
	var projects int
	if err = database.QueryRow("SELECT count(*) FROM projects").Scan(&projects); err != nil || projects != 0 {
		t.Fatalf("projects=%d err=%v", projects, err)
	}
	t.Logf("pool_handles=1 projections=3 projects_after_abort=%d", projects)
}
