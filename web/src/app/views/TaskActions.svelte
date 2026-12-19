<script lang="ts">
  import { untrack } from 'svelte';
  import { api } from '../../lib/api';
  import { actorId } from '../../lib/state';
  import { offlineReadOnly } from '../../lib/connectivity';
  import { dependencyBlocked } from '../../lib/dependencies';
  import { ApiError, type ReviewAction, type Task, type Column } from '../../lib/types';
  import AssigneePicker from '../../lib/components/AssigneePicker.svelte';
  import { claimConflict, claimIsActive, claimOwnerLabel } from '../taskQueries';
  import { live } from '../state/live.svelte';
  import { session } from '../state/session.svelte';
  import { friendlyError, toast } from '../feedback';
  import { replaceTask } from '../taskSync';
  import { openWorkTask } from '../drawer/open';
  import { hasDecisionPanel, pendingDecision, workStatusFor } from '../../lib/workStatus';
  import ReviewDecision from './review/ReviewDecision.svelte';

  let {
    task,
    columns,
    review = false,
    onOpen,
    onDone,
    onRefresh,
    onLatest = () => undefined
  }: {
    task: Task;
    columns: Column[];
    review?: boolean;
    onOpen?: () => void;
    onDone: (task: Task, action?: ReviewAction) => void;
    onRefresh: () => void;
    onLatest?: (latest: Task) => void;
  } = $props();
  type Action = 'assign' | 'move' | 'claim' | 'release' | 'complete' | 'return';
  let busy = $state(false);
  let error = $state('');
  let conflict = $state(false);
  let reason = $state('');
  let assignee = $state(untrack(() => actorId(task.assignee)));
  let column = $state('');
  const handoff = $derived(
    review &&
      task.agent_work?.state === 'handoff' && task.agent_work.action_needed !== false &&
      columns.find((c) => c.id === task.column_id)?.semantic_state !== 'blocked'
  );
  const blocked = $derived(dependencyBlocked(task));
  const checklistRequired = $derived(
    task.checklist_summary?.completion_policy === 'require' && task.checklist_summary.open > 0
  );
  const foreign = $derived(claimConflict(task, live.pulseClock));
  const claimed = $derived(claimIsActive(task, live.pulseClock));
  const destinations = $derived(
    columns.filter(
      (c) =>
        c.project_id === task.project_id &&
        c.id !== task.column_id &&
        ['backlog', 'ready'].includes(c.semantic_state)
    )
  );
  // Only a durable request uses the versioned decision endpoint. An
  // ordinary card can still be returned with feedback through Block.
  const status = $derived(workStatusFor(task));
  const decides = $derived(review ? Boolean(status) : hasDecisionPanel(task));
  // A held legacy handoff is released by its worker or converted by an
  // administrator; it is never accepted through the generic controls.
  const held = $derived(status?.reason === 'legacy_handoff' && Boolean(status.claim_generation));
  const deciding = $derived(pendingDecision(task) || held);
  const locked = $derived(busy || foreign || conflict || Boolean(task.completed_at) || $offlineReadOnly);

  async function apply(action: Action) {
    if (locked) return;
    const target = task;
    const generation = session.sessionGeneration;
    const { id, version } = target;
    const note = reason.trim();
    busy = true;
    error = '';
    try {
      let updated: Task;
      switch (action) {
        case 'assign':
          updated = await api.patchTask(id, { assignee: assignee || null }, version);
          break;
        case 'move':
          if (claimed || !destinations.some((c) => c.id === column)) return;
          updated = await api.moveTask(
            id,
            {
              expected_source_column_id: target.column_id,
              destination_column_id: column,
              source: review ? 'review' : 'command-palette'
            },
            version
          );
          break;
        case 'release':
          updated = await api.releaseTask(id, version);
          break;
        case 'claim':
          updated = await api.claimTask(id, version);
          break;
        case 'return':
          updated = await api.blockTask(id, version, 'Changes requested — ' + note);
          break;
        case 'complete':
          updated = await api.completeTask(
            id,
            version,
            handoff ? 'Handoff accepted in Work.' : review ? 'Completed in review.' : undefined
          );
          break;
      }
      if (generation !== session.sessionGeneration) return;
      replaceTask(updated, true);
      toast(
        'success',
        updated.key +
          (action === 'return' ? ' blocked with feedback.' : action === 'complete' ? ' completed.' : ' updated.')
      );
      onDone(updated);
    } catch (e) {
      if (generation !== session.sessionGeneration) return;
      conflict = e instanceof ApiError && (e.status === 412 || (e.status === 409 && Boolean(e.details.current)));
      error = conflict
        ? 'This task changed. Review the latest version before acting.'
        : friendlyError(e, 'The change could not be saved.');
    } finally {
      busy = false;
    }
  }
</script>

<div class="task-actions" aria-busy={busy}>
  {#if decides}<ReviewDecision {task} always={review} {onDone} {onLatest} />{/if}
  {#if deciding}
    {#if held && claimed && !foreign}
      {#if error}<p role="alert">{error}
        {#if conflict}<button type="button" class="text-button" on:click={onRefresh}>Reload task</button>{/if}
      </p>{/if}
      <button type="button" class="button quiet-button" disabled={locked} on:click={() => apply('release')}>Release claim</button>
    {/if}
    <div class="workspace-tools">
      <button
        type="button"
        class="text-button"
        on:click={() => {
          onOpen?.();
          void openWorkTask(task, null, 'details');
        }}>Open task</button
      >
    </div>
  {:else}
  {#if foreign}<p role="status">
      {claimOwnerLabel(task)} holds the current claim. Review the task when the claim ends.
    </p>{/if}
  {#if blocked}<p>Finish the outstanding prerequisites before claiming or completing this task.</p>{/if}
  {#if checklistRequired}<p>Finish the required checklist in task details before completing this work.</p>{/if}
  {#if task.kind === 'bug'}<p>Resolve this bug in its task details to record the resolution.</p>{/if}
  {#if error}<p role="alert">
      {error}
      {#if conflict}<button type="button" class="text-button" on:click={onRefresh}>Reload task</button>{/if}
    </p>{/if}
  <div class="workspace-tools">
    {#if task.kind !== 'bug' && !task.completed_at}
      <button
        type="button"
        class="button primary"
        disabled={locked || blocked || checklistRequired}
        on:click={() => apply('complete')}>{handoff ? 'Accept and complete' : 'Complete task'}</button
      >
    {/if}
    {#if claimed && !foreign && !task.completed_at}
      <button type="button" class="button quiet-button" disabled={locked} on:click={() => apply('release')}
        >Release claim</button
      >
    {/if}
    {#if !claimed && !task.completed_at}<button
        type="button"
        class="button quiet-button"
        disabled={locked || blocked}
        on:click={() => apply('claim')}>{task.claimed_by ? 'Reclaim for 1 hour' : 'Claim for 1 hour'}</button
      >{/if}
    <button
      type="button"
      class="text-button"
      disabled={busy}
      on:click={() => {
        onOpen?.();
        void openWorkTask(task, null, 'details');
      }}>Open task</button
    >
  </div>
  {#if !task.completed_at && !foreign}
    <div class="action-pair">
      <AssigneePicker
        project={task.project_id}
        bind:value={assignee}
        previous={task.assignee_name}
        disabled={locked}
      />
      <button
        type="button"
        class="button quiet-button"
        disabled={locked || assignee === actorId(task.assignee)}
        on:click={() => apply('assign')}>{assignee ? 'Assign' : 'Unassign'}</button
      >
    </div>
    {#if destinations.length}
      {#if claimed}<p>Release your claim before moving this task.</p>{/if}
      <div class="action-pair">
        <label
          >Move to<select aria-label="Move to" disabled={locked || claimed} bind:value={column}
            ><option value="">Choose a column</option>{#each destinations as c}<option value={c.id}
                >{c.name}</option
              >{/each}</select
          ></label
        >
        <button
          type="button"
          class="button quiet-button"
          disabled={locked || claimed || !column}
          on:click={() => apply('move')}>Move task</button
        >
      </div>
    {/if}
    {#if review && !status?.request}
      <details>
        <summary>Request changes</summary>
        <label
          >What needs to change?<textarea rows="2" maxlength="3000" bind:value={reason} disabled={locked}
          ></textarea></label
        >
        <p>This records your feedback, moves the task to Blocked and releases the claim.</p>
        <button
          class="button quiet-button"
          type="button"
          disabled={locked || !reason.trim()}
          on:click={() => apply('return')}>Block and send feedback</button
        >
      </details>
    {/if}
  {/if}
  {/if}
</div>

<style>
  .task-actions {
    display: grid;
    gap: 12px;
    align-items: start;
    min-width: 0;
  }
  .action-pair {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: start;
    gap: 10px;
  }
  .action-pair > .button {
    margin-top: 22px;
  }
  label {
    display: grid;
    gap: 6px;
    font-size: 13px;
    color: var(--ink-soft);
  }
  select,
  textarea {
    min-width: 0;
    max-width: 100%;
    background: var(--surface);
    border: 1px solid var(--border-strong);
    color: var(--ink);
    border-radius: 8px;
    padding: 9px;
  }
  summary {
    cursor: pointer;
    color: var(--purple);
    font-weight: 600;
    margin-bottom: 8px;
  }
  p {
    color: var(--ink-soft);
    font-size: 13px;
    line-height: 1.55;
    margin: 6px 0;
  }
</style>
