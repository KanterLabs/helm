<script lang="ts">
  import { api } from '../../../lib/api';
  import type { Recap } from '../../../lib/api/workspace';
  import { session } from '../../state/session.svelte';
  import { live } from '../../state/live.svelte';
  import { friendlyError } from '../../feedback';
  import { openWorkTaskById } from '../../releases/load';

  const key = 'helm.reviewed-events.v1.' + session.user?.id;
  function readCursor() {
    try {
      const value = Number(localStorage.getItem(key));
      return Number.isSafeInteger(value) && value > 0 ? value : 0;
    } catch {
      return 0;
    }
  }
  let after = $state(readCursor());
  let rows = $state.raw<Recap[]>([]);
  let error = $state('');
  let partial = $state(false);
  let loading = $state(true);
  let retry = $state(0);
  const verbs: Record<string, string> = {
    'task.progressed': 'Reported progress',
    'comment.created': 'Commented',
    'task.created': 'Created',
    'task.blocked': 'Blocked',
    'task.completed': 'Completed',
    'task.moved': 'Moved',
    'bug.triaged': 'Triaged',
    'task.checklist_item_added': 'Checklist item added',
    'task.checklist_item_updated': 'Checklist updated',
    'task.checklist_item_removed': 'Checklist item removed',
    'task.checklist_reordered': 'Checklist reordered',
    'task.dependency_added': 'Prerequisite added',
    'task.dependency_removed': 'Prerequisite removed'
  };
  $effect(() => {
    void live.eventsCursor;
    void retry;
    const controller = new AbortController();
    loading = true;
    api
      .insights('recap', undefined, after, controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return;
        rows = result.data;
        partial = result.partial;
        error = '';
      })
      .catch((e) => {
        if (!controller.signal.aborted) error = friendlyError(e, 'Unable to load recent activity.');
      })
      .finally(() => {
        if (!controller.signal.aborted) loading = false;
      });
    return () => controller.abort();
  });
  function reviewed() {
    const highest = rows[0]?.cursor;
    if (!highest) return;
    if (partial && !confirm('Mark all changes reviewed, including the older tasks outside this list?')) return;
    try {
      localStorage.setItem(key, String(highest));
      after = highest;
      rows = [];
    } catch {
      error = 'The review marker could not be saved on this device.';
    }
  }
</script>

<section class="workspace-panel" aria-label="Since you were away">
  <div class="workspace-tools">
    <h2>Since you were away</h2>
    {#if after}<button
        class="text-button"
        type="button"
        on:click={() => {
          after = 0;
        }}>Show recent history</button
      >{/if}
    <button type="button" class="button quiet-button" disabled={loading || !rows.length} on:click={reviewed}
      >Mark all reviewed</button
    >
  </div>
  <p>
    Latest change per task {after ? 'since your last review' : 'across your projects'}. Review markers stay on this
    device.
  </p>
  {#if partial}<p>Showing the 100 most recently changed tasks.</p>{/if}
  {#if error}<p role="alert">{error} <button class="text-button" on:click={() => retry++}>Retry</button></p>{/if}
  {#each rows as row (row.id)}
    <button type="button" class="workspace-row workspace-item" on:click={() => openWorkTaskById(row.id)}>
      <small
        >{row.key} · {verbs[row.kind] || row.kind.split('.').pop()?.replaceAll('_', ' ')} · {new Date(
          row.time
        ).toLocaleString()}</small
      >
      <strong>{row.title}</strong>
    </button>
  {:else}
    {#if !error}<p role="status">{loading ? 'Loading changes…' : 'You’re caught up.'}</p>{/if}
  {/each}
</section>
