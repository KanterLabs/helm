<script lang="ts">
  // Work → Needs review. One row per card, with the server's primary reason.
  // Failure inventory: test/e2e/REVIEW_UI_FAILURES.md.
  import { tick } from 'svelte';
  import { api } from '../../../lib/api';
  import type { ReviewAction, Task, Column } from '../../../lib/types';
  import type { Health } from '../../../lib/api/workspace';
  import { isAgentWorkStale } from '../../../lib/state';
  import { dependencyBlocked } from '../../../lib/dependencies';
  import { decisionOutcomes, secondaryFacts, workReasonLabels, workReasonOrder, workStatusFor } from '../../../lib/workStatus';
  import { live } from '../../state/live.svelte';
  import { myWork } from '../../state/myWork.svelte';
  import { workspace } from '../../state/workspace.svelte';
  import { claimIsActive, claimOwnerLabel, projectForTask } from '../../taskQueries';
  import { friendlyError } from '../../feedback';
  import TaskActions from '../TaskActions.svelte';

  let tasks = $state.raw<Task[]>([]);
  let columns = $state.raw<Column[]>([]);
  let health = $state.raw<Health[]>([]);
  let selectedId = $state('');
  /** Version the reviewer last looked at; only used for servers without work_status. */
  let selectedVersion = $state(0);
  /** The expanded card after it left the open queue, so its recorded outcome stays readable. */
  let pinned = $state.raw<Task>();
  let outcome = $state('');
  let unavailable = $state('');
  let error = $state('');
  let loading = $state(true);
  let revision = $state(0);
  let filter = $state('all');
  let panel = $state<HTMLElement>();
  let heading = $state<HTMLElement>();
  const columnMap = $derived(new Map(columns.map((c) => [c.id, c])));
  // Reasons a retained server cannot derive are computed here, as before.
  const legacyLabels: Record<string, string> = { handoff: 'Handoff', stale: 'Stale update', unowned: 'Unowned' };
  const labels: Record<string, string> = { ...workReasonLabels, ...legacyLabels };
  const order = [...workReasonOrder.slice(0, 5), 'handoff', ...workReasonOrder.slice(5, 8), 'stale', 'unowned', ...workReasonOrder.slice(8)];
  function legacyReasons(task: Task, now: number) {
    const kinds: string[] = [];
    const state = task.agent_work?.state;
    const blocked = columnMap.get(task.column_id)?.semantic_state === 'blocked';
    if (blocked || dependencyBlocked(task)) kinds.push('blocked');
    if (state && state !== 'working' && !blocked) kinds.push(state);
    if (task.claimed_by && !claimIsActive(task, now)) kinds.push('expired');
    if (task.agent_work && isAgentWorkStale(task, now)) kinds.push('stale');
    if (!claimIsActive(task, now) && !task.assignee) kinds.push('unowned');
    if (!kinds.length) kinds.push('idle');
    return kinds;
  }
  /** Primary reason first. Additional facts stay filterable but never add a row. */
  function reasons(task: Task, now: number) {
    const status = workStatusFor(task);
    return status ? [status.reason, ...secondaryFacts(status)] : legacyReasons(task, now);
  }
  const rank = (reason: string) => (order.indexOf(reason) + 1 || order.length + 1);
  const all = $derived(pinned && !tasks.some((t) => t.id === pinned?.id) ? [...tasks, pinned] : tasks);
  const rows = $derived(
    all
      .map((t) => ({ task: t, reasons: reasons(t, live.pulseClock) }))
      .filter((row) => filter === 'all' || row.reasons.includes(filter) || row.task.id === selectedId)
      .sort((a, b) => rank(a.reasons[0]) - rank(b.reasons[0]))
  );
  const filters = $derived(
    order.filter((reason) => reason === filter || all.some((t) => reasons(t, live.pulseClock).includes(reason)))
  );
  const full = $derived(health.filter((h) => h.active >= h.limit));
  $effect(() => {
    const project = myWork.reviewProject;
    void live.eventsCursor;
    void revision;
    // Re-evaluate claim expirations even when no one writes a new event.
    void live.pulseClock;
    let current = true;
    loading = true;
    Promise.all([
      api.allMyWork({ view: 'review', project }),
      api.workContext(project),
      api.insights('health', project)
    ])
      .then(([queue, context, stats]) => {
        if (!current) return;
        // The open card may have just left the queue. Keep its last copy in
        // place so the row, its draft and any conflict notice never unmount.
        const open = selectedId || myWork.reviewFocus;
        const known = open ? all.find((t) => t.id === open) : undefined;
        const left = Boolean(open && !queue.data.some((t) => t.id === open || t.key === open));
        if (left && known) pinned = known;
        tasks = queue.data;
        columns = context.columns;
        health = stats.data;
        error = '';
        if (left) void pin(open, () => current);
        else if (pinned && queue.data.some((t) => t.id === pinned?.id)) pinned = undefined;
        void focusRequested();
      })
      .catch((e) => {
        if (current) error = friendlyError(e, 'Review could not be loaded.');
      })
      .finally(() => {
        if (current) loading = false;
      });
    return () => {
      current = false;
    };
  });
  /** Keep a card that left the queue readable, with whatever was recorded. */
  async function pin(reference: string, current: () => boolean) {
    try {
      const latest = await api.getTask(reference);
      if (!current()) return;
      pinned = latest;
      unavailable = '';
      void focusRequested();
    } catch (e) {
      if (!current()) return;
      if (myWork.reviewFocus === reference) {
        // A link never reveals a card the person can no longer read.
        myWork.reviewFocus = '';
        unavailable = friendlyError(e, 'This request is no longer available to you.');
      }
    }
  }
  /** A bell item or deep link names one card: expand it and move focus there. */
  async function focusRequested() {
    const wanted = myWork.reviewFocus;
    if (!wanted) return;
    const match = all.find((t) => t.id === wanted || t.key === wanted);
    if (!match) return;
    myWork.reviewFocus = '';
    filter = 'all';
    select(match);
    await tick();
    const row = panel?.querySelector<HTMLElement>(`[data-review-task="${CSS.escape(match.id)}"]`);
    row?.scrollIntoView({ block: 'nearest' });
    row?.querySelector<HTMLElement>('[data-review-toggle]')?.focus();
  }
  function select(task: Task | undefined) {
    selectedId = task?.id || '';
    selectedVersion = task?.version || 0;
    if (!task || pinned?.id !== task.id) pinned = undefined;
  }
  function refresh() {
    select(undefined);
    revision++;
  }
  /** The server confirmed. Only now does the row leave, and focus moves on. */
  async function changed(updated: Task, action?: ReviewAction) {
    outcome = `${updated.key} ${action ? decisionOutcomes[action] : 'updated'}.`;
    const index = rows.findIndex((row) => row.task.id === updated.id);
    const next = rows[index + 1]?.task.id || rows[index - 1]?.task.id;
    tasks = tasks.filter((t) => t.id !== updated.id);
    pinned = undefined;
    select(undefined);
    revision++;
    await tick();
    const target = next
      ? panel?.querySelector<HTMLElement>(`[data-review-task="${CSS.escape(next)}"] [data-review-toggle]`)
      : undefined;
    (target || heading)?.focus();
  }
  function latest(task: Task) {
    if (tasks.some((t) => t.id === task.id)) tasks = tasks.map((t) => (t.id === task.id ? task : t));
    else pinned = task;
    selectedVersion = task.version;
  }
</script>

<section bind:this={panel} class="workspace-panel" aria-label="Review queue" aria-busy={loading}>
  <div class="workspace-tools">
    <h2 bind:this={heading} tabindex="-1">Needs review · {rows.length}</h2>
    <select
      aria-label="Review project"
      bind:value={myWork.reviewProject}
      onchange={() => {
        select(undefined);
        tasks = [];
        health = [];
      }}
    >
      <option value="">All projects</option>{#each workspace.projects as p}<option value={p.id}>{p.name}</option
        >{/each}
    </select>
    <select aria-label="Review reason" bind:value={filter}
      ><option value="all">All reasons</option>{#each filters as key}<option value={key}>{labels[key] || key}</option
        >{/each}</select
    >
    <button type="button" class="text-button" onclick={() => revision++}>Refresh</button>
  </div>
  {#if outcome}<p role="status" class="outcome-note">{outcome}</p>{/if}
  {#if unavailable}<p role="alert" class="capacity-note">{unavailable}</p>{/if}
  {#each full as row}
    <p class="capacity-note">
      <strong
        >{workspace.projects.find((p) => p.id === row.project_id)?.key} · {row.active} of {row.limit} active</strong
      >
      · {row.expired} expired claims. Complete reviewed work or return it to Ready to free a slot.
    </p>
  {/each}
  {#if error}<p role="alert">{error}</p>{:else if !rows.length}<p role="status">
      {loading ? 'Checking for requests and expired claims…' : 'No tasks need review here.'}
    </p>{/if}
  {#each rows as row (row.task.id)}
    {@const task = row.task}
    {@const expanded = selectedId === task.id}
    {@const status = workStatusFor(task)}
    <article class="review-item" data-review-task={task.id}>
      <div class="workspace-row">
        <div class="workspace-item">
          <small>{task.key} · {projectForTask(task)?.name} · {columnMap.get(task.column_id)?.name}</small>
          <strong>{task.title}</strong>
          <div class="review-tags">
            {#each row.reasons as reason, index}<span class:secondary={index > 0}>{labels[reason] || reason}</span>{/each}
          </div>
          {#if status?.request?.next_action || task.agent_work?.next_action || task.next_action}<span
              >Next · {status?.request?.next_action || task.agent_work?.next_action || task.next_action}</span
            >{/if}
          <span
            >{task.assignee ? 'Assigned to ' + (task.assignee_name || 'a former member') : 'Unassigned'} · {claimIsActive(
              task,
              live.pulseClock
            )
              ? 'Claimed by ' + claimOwnerLabel(task)
              : 'No active claim'}</span
          >
        </div>
        <button
          type="button"
          data-review-toggle
          aria-expanded={expanded}
          aria-label={`${expanded ? 'Close' : 'Review'} ${task.key}`}
          class="button quiet-button"
          onclick={() => select(expanded ? undefined : task)}>{expanded ? 'Close' : 'Review'}</button
        >
      </div>
      {#if expanded}
        <div class="review-detail">
          <div class="evidence">
            <h3>{task.agent_work?.phase || 'Task details'}</h3>
            {#if task.agent_work}
              <small
                >{task.agent_name || 'Last update'} · {new Date(
                  task.agent_work.updated_at
                ).toLocaleString()}</small
              >
              <p>{task.agent_work.summary}</p>
            {/if}
            {#if task.finish_condition}<p>Done when · {task.finish_condition}</p>{/if}
            {#if task.description}<p>{task.description}</p>{/if}
            {#each task.checklist || [] as item}<p>{item.completed ? '✓' : '○'} {item.text}</p>{/each}
            <h3>Evidence</h3>
            {#each task.agent_work?.checkpoint_refs || [] as ref}<code>{ref}</code>{:else}<p>
                No checkpoint references attached.
              </p>{/each}
          </div>
          {#if !status && task.version !== selectedVersion}
            <p role="status">
              This task changed during review. <button class="text-button" onclick={() => (selectedVersion = task.version)}
                >Review latest version</button
              >
            </p>
          {:else}
            {#key task.id}<TaskActions {task} {columns} review onDone={changed} onRefresh={refresh} onLatest={latest} />{/key}
          {/if}
        </div>
      {/if}
    </article>
  {/each}
</section>

<style>
  .review-detail {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(260px, 36%);
    gap: 18px;
    padding: 16px;
    background: var(--surface-muted);
    border-radius: 10px;
    margin-bottom: 16px;
    font-size: 13px;
  }
  .evidence {
    min-width: 0;
    overflow-wrap: anywhere;
  }
  .evidence p {
    white-space: pre-line;
    line-height: 1.55;
    max-height: 240px;
    overflow: auto;
  }
  .evidence h3 {
    margin: 0 0 6px;
    font-size: 14px;
  }
  .evidence code {
    display: block;
    margin-top: 4px;
  }
  .review-tags {
    display: flex;
    gap: 6px;
    flex-wrap: wrap;
  }
  .review-tags span {
    font-size: 11px;
    background: var(--purple-soft);
    color: var(--purple);
    font-weight: 600;
    padding: 3px 7px;
    border-radius: 5px;
  }
  .review-tags span.secondary {
    background: var(--surface);
    color: var(--ink-soft);
  }
  .outcome-note {
    color: var(--ink);
    padding: 10px;
    border-radius: 8px;
    background: var(--purple-soft);
  }
  .capacity-note {
    color: var(--ink-soft);
    padding: 10px;
    border-radius: 8px;
    background: var(--amber-soft);
  }
  @media (max-width: 800px) {
    .review-detail {
      grid-template-columns: minmax(0, 1fr);
      padding: 12px;
    }
  }
</style>
