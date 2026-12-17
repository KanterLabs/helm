<script lang="ts">
  import { api } from '../../../lib/api';
  import type { IntakeCollection, IntakeScope } from '../../../lib/types/intake';
  import { workspace } from '../../state/workspace.svelte';
  import { live } from '../../state/live.svelte';
  import { setView } from '../../routing';
  import { openWorkTask } from '../../drawer/open';
  import { openBugModal } from '../../bugModal';
  import { friendlyError } from '../../feedback';
  import { projectForTask } from '../../taskQueries';

  let { navigationOnly = false }: { navigationOnly?: boolean } = $props();
  let scope = $state<IntakeScope>('needs_triage');
  let query = $state('');
  let project = $state('');
  let page = $state.raw<IntakeCollection>();
  let error = $state('');
  let loading = $state(false);
  let retry = $state(0);
  let controller: AbortController | undefined;
  let depth = 1;

  async function load(append = false) {
    controller?.abort();
    const signal = (controller = new AbortController()).signal;
    const args = { scope, project, q: query.trim(), limit: 50 };
    loading = true;
    error = '';
    try {
      let next = append ? page : undefined;
      for (let i = 0; i < (append ? 1 : depth); i++) {
        const result = await api.listIntake({ ...args, cursor: next?.next_cursor }, signal);
        if (signal.aborted) return;
        const merged = new Map([...(next?.data || []), ...result.data].map((t) => [t.id, t]));
        next = { ...result, data: Array.from(merged.values()) };
        if (!result.next_cursor) break;
      }
      if (append) depth++;
      page = next;
    } catch (e) {
      if (!signal.aborted) error = friendlyError(e, 'Could not load incoming work.');
    } finally {
      if (!signal.aborted) loading = false;
    }
  }
  $effect(() => {
    if (navigationOnly) return;
    void scope;
    void project;
    void query;
    page = undefined;
    depth = 1;
  });
  $effect(() => {
    if (navigationOnly) return;
    void live.eventsCursor;
    void retry;
    void scope;
    void project;
    const timer = setTimeout(() => void load(), query ? 200 : 0);
    return () => {
      clearTimeout(timer);
      controller?.abort();
    };
  });
</script>

{#if !navigationOnly}
  <section class="page-heading">
    <div>
      <h1>Intake</h1>
      <p>Review new tickets and bug reports across projects.</p>
    </div>
    <button class="button primary" type="button" on:click={openBugModal}>Report bug</button>
  </section>
{/if}
<nav class="workspace-tabs intake-tabs" aria-label="Intake views">
  {#if navigationOnly}<button type="button" on:click={() => setView('intake')}>Intake</button>
  {:else}
    <button
      type="button"
      aria-pressed={scope === 'needs_triage'}
      aria-label="Needs triage"
      on:click={() => (scope = 'needs_triage')}>Needs triage {page?.counts.needs_triage ?? ''}</button
    >
    <button type="button" aria-pressed={scope === 'all'} aria-label="All incoming" on:click={() => (scope = 'all')}
      >All incoming {page?.counts.all ?? ''}</button
    >
  {/if}
  <button type="button" aria-pressed={workspace.view === 'issues'} on:click={() => setView('issues')}
    >Issues</button
  >
  <button type="button" aria-pressed={workspace.view === 'tickets'} on:click={() => setView('tickets')}
    >Tickets</button
  >
</nav>
{#if !navigationOnly}
  <section class="workspace-panel" aria-label="Incoming work" aria-busy={loading}>
    <div class="workspace-tools">
      <input
        type="search"
        aria-label="Search intake"
        placeholder="Find a report, ticket or key"
        bind:value={query}
      />
      <select aria-label="Intake project" bind:value={project}>
        <option value="">All projects</option>
        {#each workspace.navProjects as item}<option value={item.id}>{item.name}</option>{/each}
      </select>
    </div>
    {#if error}<p role="alert">{error} <button class="text-button" on:click={() => retry++}>Retry</button></p>{/if}
    {#each page?.data || [] as task (task.id)}
      <article class="workspace-row">
        <button
          type="button"
          class="workspace-item"
          on:click={() => (task.ticket ? setView('tickets', true, task.key) : openWorkTask(task))}
        >
          <small>{task.key} · {projectForTask(task)?.name || 'Tickets queue'}</small>
          <strong>{task.title}</strong>
          <span
            >{task.ticket ? 'Ticket · ' + task.ticket.status : ''}{task.ticket && task.bug ? ' · ' : ''}{task.bug
              ? 'Bug · ' + (task.bug.severity || 'Untriaged')
              : ''}{task.assignee_name ? ' · ' + task.assignee_name : ''}</span
          >
        </button>
        {#if task.ticket && task.bug}<button
            type="button"
            class="button quiet-button"
            on:click={() => openWorkTask(task)}>Review bug</button
          >{/if}
      </article>
    {/each}
    {#if !page?.data.length && !error}<p role="status">
        {loading
          ? 'Loading incoming work…'
          : scope === 'needs_triage'
            ? 'Nothing needs triage.'
            : 'No incoming work matches these filters.'}
      </p>{/if}
    {#if page?.next_cursor}<button class="button quiet-button" disabled={loading} on:click={() => load(true)}
        >Load more</button
      >{/if}
  </section>
{/if}
