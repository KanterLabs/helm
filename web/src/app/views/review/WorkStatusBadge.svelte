<script lang="ts">
  // Compact "who acts next" badge. It shows the same server-derived reason as
  // the drawer and the review queue, and only when a person should act.
  import type { Task } from '../../../lib/types';
  import { decisionSummary, workReasonLabel, workReasonNeedsAttention, workStatusFor } from '../../../lib/workStatus';

  let { task }: { task: Task } = $props();
  const status = $derived(workStatusFor(task));
  const shown = $derived(Boolean(status && (status.request || workReasonNeedsAttention(status.reason))));
</script>

{#if status && shown}
  <span
    class="work-status-badge"
    data-work-status-task={task.id}
    data-reason={status.reason}
    title={status.last_decision ? decisionSummary(status.last_decision) : undefined}>{workReasonLabel(status.reason)}</span
  >
{/if}

<style>
  .work-status-badge {
    display: inline-block;
    margin: 0 10px 6px;
    padding: 2px 7px;
    border-radius: 5px;
    background: var(--purple-soft);
    color: var(--purple);
    font-size: var(--text-2xs, 11px);
    font-weight: 600;
    line-height: 1.5;
  }
  .work-status-badge[data-reason='blocked'],
  .work-status-badge[data-reason='expired'],
  .work-status-badge[data-reason='quiet'],
  .work-status-badge[data-reason='legacy_handoff'] {
    background: var(--amber-soft);
    color: var(--ink);
  }
</style>
