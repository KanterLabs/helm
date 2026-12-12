<script lang="ts">
  import { board } from '../../state/board.svelte';
  import { live } from '../../state/live.svelte';
  import { bulk } from '../../state/bulk.svelte';
  import { toggleTaskSelection } from '../../bulk';
  import { openTask } from '../../drawer/open';
  import { loadMoreBoardColumn, loadBoardColumn } from '../../board/load';
  import { activeTaskOwner, claimIsActive } from '../../taskQueries';
  import { formatDate, isAgentWorkStale } from '../../../lib/state';
  import { priorityLabels } from '../../constants';
</script>

<section class="compact-tasks" aria-label="Task list">
  {#each board.sortedColumns as column (column.id)}
    {@const page = board.boardPages[column.id]}
    {@const tasks = board.tasksByColumn[column.id] || []}
    {#if tasks.length || page?.nextCursor || page?.error}
      <h2 data-active-column={column.semantic_state === 'active' ? '' : undefined} tabindex="-1">
        {column.name} <span>{tasks.length}{page?.nextCursor ? '+' : ''}</span>
      </h2>
      {#each tasks as task (task.id)}
        <div class="compact-row">
          <input
            type="checkbox"
            aria-label={'Select ' + task.key}
            checked={bulk.selectedTaskIds.has(task.id)}
            on:change={() => toggleTaskSelection(task)}
          />
          <button type="button" data-task-trigger={task.id} on:click={() => openTask(task)}>
            <span class="task-key">{task.key}</span>
            <span class="compact-main">
              <strong>{task.title}</strong>
              {#if !task.completed_at && task.agent_work}<small
                  >{task.agent_work.state}{isAgentWorkStale(task, live.pulseClock) ? ' · stale' : ''} · {task
                    .agent_work.next_action || task.agent_work.phase}</small
                >{/if}
            </span>
            <span
              >{claimIsActive(task, live.pulseClock) ? 'Claimed by ' : ''}{activeTaskOwner(
                task,
                live.pulseClock
              )}</span
            >
            <span class={'priority-pill priority-' + task.priority}>{priorityLabels[task.priority]}</span>
            <span>{task.due_at ? formatDate(task.due_at) : ''}</span>
          </button>
        </div>
      {/each}
      {#if page?.error}<button class="text-button" on:click={() => loadBoardColumn(column.id, { reset: true })}
          >Retry {column.name}</button
        >
      {:else if page?.nextCursor}<button
          class="text-button"
          disabled={page.loading}
          on:click={() => loadMoreBoardColumn(column.id)}>Load more in {column.name}</button
        >{/if}
    {/if}
  {/each}
  {#if !board.visibleTasks.length}<p role="status">
      {board.boardLoading ? 'Loading tasks…' : 'No tasks match this view.'}
    </p>{/if}
</section>

<style>
  .compact-tasks {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 12px;
    overflow: hidden;
    flex: 1 1 auto;
    overflow-y: auto;
    min-height: 150px;
  }
  h2 {
    margin: 0;
    background: var(--surface-muted);
    padding: 12px 16px;
    font-size: 13px;
    display: flex;
    gap: 12px;
  }
  h2 span,
  small {
    color: var(--muted);
  }
  .compact-row {
    display: flex;
    padding: 0 16px;
    border-top: 1px solid var(--border);
    align-items: center;
    gap: 12px;
  }
  .compact-row:hover {
    background: var(--surface-hover);
  }
  .compact-row button {
    flex: 1;
    min-width: 0;
    text-align: left;
    color: var(--ink-soft);
    display: grid;
    align-items: center;
    grid-template-columns: 94px minmax(0, 1fr) minmax(90px, 18%) 76px 85px;
    gap: 12px;
    font-size: 13px;
    border: 0;
    background: none;
    padding: 12px 0;
    overflow-wrap: anywhere;
    cursor: pointer;
  }
  .compact-main {
    display: grid;
    gap: 4px;
    color: var(--ink);
    min-width: 0;
  }
  .priority-pill {
    justify-self: start;
  }
  .text-button,
  p {
    margin: 14px;
  }
  @media (max-width: 880px) {
    .compact-row button {
      grid-template-columns: 1fr auto;
      gap: 6px;
    }
    .compact-main {
      grid-column: 1/-1;
      font-size: 15px;
    }
    .priority-pill {
      grid-area: 1/2;
    }
    .compact-row {
      padding: 0 12px;
      align-items: start;
    }
    .compact-row input {
      margin: 14px 0;
    }
  }
</style>
