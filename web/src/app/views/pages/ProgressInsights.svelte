<script lang="ts">
  import { capacitySummary } from '../../../lib/capacity';
  import { api } from '../../../lib/api';
  import type { Health, Edge, History } from '../../../lib/api/workspace';
  import { friendlyError } from '../../feedback';
  import { live } from '../../state/live.svelte';
  import { myWork } from '../../state/myWork.svelte';
  import { workspace } from '../../state/workspace.svelte';
  import { roadmapData } from '../../state/roadmapData.svelte';
  import { openWorkTaskById } from '../../releases/load';
  import { setView } from '../../routing';

  let { section = $bindable('health') }: { section?: 'health' | 'dependencies' | 'history' } = $props();
  let health = $state.raw<Health[]>([]);
  let edges = $state.raw<Edge[]>([]);
  let history = $state.raw<History[]>([]);
  let partial = $state(false);
  let error = $state('');
  let loading = $state(true);
  let more = $state(false);
  let retry = $state(0);
  // Older servers report only the inferred estimate.
  const recorded = $derived(history.some((row) => typeof row.recorded_acceptances === 'number'));
  const groups = $derived.by(() => {
    const bySource = new Map<string, Edge[]>();
    for (const edge of edges) {
      const group = bySource.get(edge.from.id) || [];
      group.push(edge);
      bySource.set(edge.from.id, group);
    }
    return Array.from(bySource.values());
  });
  $effect(() => {
    const tab = section,
      scope = roadmapData.roadmapProjectId;
    void live.eventsCursor;
    void retry;
    const controller = new AbortController();
    loading = true;
    error = '';
    api
      .insights(tab, scope, undefined, controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return;
        partial = result.partial;
        if (tab === 'health') health = result.data as Health[];
        if (tab === 'dependencies') edges = result.data as Edge[];
        if (tab === 'history') history = result.data as History[];
      })
      .catch((e) => {
        if (!controller.signal.aborted) error = friendlyError(e, 'Project data could not be loaded.');
      })
      .finally(() => {
        if (!controller.signal.aborted) loading = false;
      });
    return () => controller.abort();
  });
  function review(project: string) {
    myWork.reviewProject = project;
    myWork.panel = 'review';
    void setView('my-work');
  }
  function duration(seconds: number) {
    const minutes = Math.floor(seconds / 60);
    return minutes >= 60
      ? Math.floor(minutes / 60) + 'h ' + (minutes % 60) + 'm'
      : minutes
        ? minutes + 'm'
        : seconds + 's';
  }
</script>

<div class="workspace-tabs" role="group" aria-label="Progress views">
  <button type="button" aria-pressed={section === 'health'} on:click={() => (section = 'health')}>Overview</button>
  <button type="button" aria-pressed={section === 'dependencies'} on:click={() => (section = 'dependencies')}
    >Dependencies</button
  >
  <button type="button" aria-pressed={section === 'history'} on:click={() => (section = 'history')}
    >Agent history</button
  >
</div>
<section
  class="workspace-panel insights"
  aria-busy={loading}
  aria-label={section === 'health'
    ? 'Project health'
    : section === 'dependencies'
      ? 'Dependency map'
      : 'Agent history'}
>
  {#if error}<p role="alert">
      {error} <button type="button" class="text-button" on:click={() => retry++}>Retry</button>
    </p>
  {:else if section === 'health'}
    <h2>Project health</h2>
    {#each health.slice(0, more ? health.length : 4) as h (h.project_id)}
      {@const project = workspace.projects.find((p) => p.id === h.project_id)}
      <div class="health-row">
        <strong>{project?.name || 'Tickets queue'}</strong>
        <div class="health-meter" class:full={h.active >= h.limit}>
          {h.active} / {h.limit} active
          <meter min="0" max={h.limit} value={h.active} aria-label={'Active tasks for ' + project?.name}></meter>
        </div>
        <div class="health-notes">
          <span>{capacitySummary(h.active, h.limit)}</span>
          {#if h.awaiting_decision !== undefined}<span>{h.awaiting_decision} awaiting a decision</span>{/if}
          {#if h.missing_claims !== undefined}<span>{h.missing_claims} missing claims</span>{/if}
          <span>{h.blocked} blocked</span><span>{h.unowned} active without an owner</span><span
            >{h.expired} expired claims</span
          >
          <span>{h.overdue} overdue</span><span>{h.quiet} quiet for 14+ days</span>
          {#if h.unknown}<span>{h.unknown} with unknown activity</span>{/if}
        </div>
        <button type="button" class="text-button" on:click={() => review(h.project_id)}>Review work</button>
      </div>
    {:else}<p>{loading ? 'Loading project health…' : 'No open work in this scope.'}</p>{/each}
    {#if health.length > 4}<button class="text-button" type="button" on:click={() => (more = !more)}
        >{more ? 'Show fewer' : 'Show all ' + health.length + ' projects'}</button
      >{/if}
  {:else if section === 'dependencies'}
    <h2>Dependency map</h2>
    <p>Tasks that would unlock the most work come first. Each arrow points to work waiting on that task.</p>
    {#each groups as group (group[0].from.id)}
      {@const first = group[0]}
      <div class="edge">
        <button class="workspace-item" type="button" on:click={() => openWorkTaskById(first.from.id)}>
          <small>{first.from.key} · Unlocks {first.unlocks}</small>
          <strong>{first.from.title}</strong>
        </button>
        <span class="arrow" aria-hidden="true">→</span>
        <div class="targets">
          {#each group as edge (edge.to.id)}
            <button class="workspace-item" type="button" on:click={() => openWorkTaskById(edge.to.id)}>
              <small
                >{edge.to.key} · {edge.remaining === 1
                  ? 'Ready after this'
                  : edge.remaining - 1 + ' other prerequisites'}</small
              >
              <strong>{edge.to.title}</strong>
            </button>
          {/each}
        </div>
      </div>
    {:else}<p>{loading ? 'Loading dependencies…' : 'No outstanding dependencies.'}</p>{/each}
  {:else}
    <h2>Agent history</h2>
    <p>
      Last 30 days · Completions are attributed to the actor who closed the task. {#if recorded}Recorded acceptances are
      reviewer decisions. The estimate{:else}Accepted{/if} counts handoffs followed by completion. Rework counts handoffs followed by resumed work, a block, a reopen or a move back to Ready or
      Backlog. Wait time covers closed intervals only.
    </p>
    {#if history.length}
      <div class="history-scroll">
        <table>
          <thead
            ><tr
              ><th>Agent</th><th>Completed</th><th>Handoffs</th>{#if recorded}<th>Accepted (recorded)</th>{/if}<th>{recorded ? 'Accepted (estimated)' : 'Accepted'}</th><th>Rework</th><th>Waiting</th
              ></tr
            ></thead
          >
          <tbody
            >{#each history as row}<tr
                ><th>{row.name}</th><td>{row.finished}</td><td>{row.handoffs}</td>{#if recorded}<td data-recorded-acceptances>{row.recorded_acceptances ?? 0}</td>{/if}<td>{row.accepted}</td><td
                  >{row.rework}</td
                ><td>{duration(row.wait_seconds)}</td></tr
              >{/each}</tbody
          >
        </table>
      </div>
    {:else}<p>{loading ? 'Loading agent history…' : 'No agent activity in the last 30 days.'}</p>{/if}
  {/if}
  {#if partial && !loading && !error}<p>
      Showing the first {section === 'history' ? 200 : 500} results. Choose one project to narrow the view.
    </p>{/if}
</section>

<style>
  .health-row,
  .edge {
    display: grid;
    align-items: center;
    grid-template-columns: minmax(120px, 1fr) 106px minmax(210px, 2fr) auto;
    gap: 16px;
    border-top: 1px solid var(--border);
    padding: 12px 0;
    overflow-wrap: anywhere;
  }
  .health-row:first-of-type {
    margin-top: 14px;
  }
  .health-meter,
  .health-notes {
    color: var(--ink-soft);
    font-size: 12px;
  }
  .health-notes {
    display: flex;
    gap: 5px 14px;
    flex-wrap: wrap;
  }
  meter {
    display: block;
    width: 100%;
    height: 10px;
    accent-color: var(--purple);
  }
  .full {
    color: var(--red);
    font-weight: 600;
  }
  .edge {
    grid-template-columns: minmax(0, 1fr) 36px minmax(0, 1fr);
  }
  .arrow {
    font-size: 26px;
    color: var(--purple);
    text-align: center;
  }
  .targets {
    display: grid;
    gap: 8px;
    min-width: 0;
  }
  .edge button {
    background: var(--surface-muted);
    padding: 14px;
    border-radius: 9px;
    border: 1px solid var(--border);
  }
  .edge button:hover {
    border-color: var(--purple);
  }
  .history-scroll {
    overflow: auto;
  }
  table {
    width: 100%;
    border-collapse: collapse;
  }
  th,
  td {
    text-align: left;
    border-top: 1px solid var(--border);
    padding: 12px;
    white-space: nowrap;
  }
  @media (max-width: 850px) {
    .health-row {
      grid-template-columns: minmax(0, 1fr) 100px;
      gap: 10px;
    }
    .health-notes {
      grid-column: 1/-1;
    }
    .health-row button {
      justify-self: start;
    }
    .edge {
      grid-template-columns: minmax(0, 1fr);
      gap: 4px;
    }
    .arrow {
      transform: rotate(90deg);
    }
  }
</style>
