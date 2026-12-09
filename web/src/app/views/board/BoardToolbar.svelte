<svelte:options runes={true} />

<script lang="ts">
  // Board search, filters and secondary actions.
  import type { BoardOverflowDirection, BoardOverflowState } from '../../../lib/boardOverflowNavigation';
  import BoardFilterPanel from '../../../lib/components/BoardFilterPanel.svelte';
  import BoardOverflowControls from '../../../lib/components/BoardOverflowControls.svelte';
  import { actorId, actorName } from '../../../lib/state';
  import type { Project } from '../../../lib/types';
  import { loadBoard } from '../../board/load';
  import { boardFiltersActive, clearFilters, scheduleBoardReload, syncBoardReleaseURL } from '../../board/pages';
  import { clearTaskSelection, openBulkModal, selectVisibleTasks } from '../../bulk';
  import { stateLabels } from '../../constants';
  import { exportActiveProject } from '../../portable';
  import { board } from '../../state/board.svelte';
  import { focusedColumnId, setFocusedColumn } from '../../state/boardFocus.svelte';
  import { bulk } from '../../state/bulk.svelte';
  import { portable } from '../../state/portable.svelte';
  import { releasePlan } from '../../state/releasePlan.svelte';
  import ProjectCapacity from './ProjectCapacity.svelte';

  let { project, overflow, onMoveColumns }: { project: Project; overflow: BoardOverflowState; onMoveColumns: (direction: BoardOverflowDirection) => void } = $props();
</script>

<section class="board-toolbar" aria-label="Board filters">
  <div class="filter-search"><span aria-hidden="true">⌕</span><input bind:this={board.boardSearchInput} aria-label="Search tasks" bind:value={() => board.filters.query, (value) => board.filters = { ...board.filters, query: value }} on:input={scheduleBoardReload} placeholder="Search tasks…" /><kbd>/</kbd></div>
  <BoardFilterPanel activeCount={board.boardFilterChips.length} onClear={clearFilters}><div class="filter-group"><select aria-label="Filter by state" bind:value={() => board.filters.state, (value) => board.filters = { ...board.filters, state: value }} on:change={scheduleBoardReload}><option value="all">All states</option>{#each board.sortedColumns as column}<option value={column.semantic_state}>{stateLabels[column.semantic_state] || column.name}</option>{/each}</select><select aria-label="Filter by priority" bind:value={() => board.filters.priority, (value) => board.filters = { ...board.filters, priority: value }} on:change={scheduleBoardReload}><option value="all">All priorities</option><option value="urgent">Urgent</option><option value="high">High</option><option value="normal">Normal</option><option value="low">Low</option></select><select aria-label="Filter by focus" bind:value={board.boardReleaseFilter} on:change={() => { syncBoardReleaseURL(); scheduleBoardReload(); }}><option value="all">All focus areas</option>{#each releasePlan.activeProjectReleases as release}<option value={release.id}>{release.name}{release.status === 'released' ? ' · Completed' : ''}</option>{/each}<option value="unassigned">No focus</option></select><select aria-label="Filter by agent work" bind:value={board.boardWorkFilter} on:change={scheduleBoardReload}><option value="all">All agent work</option><option value="action-needed">Action needed{board.boardWorkCounts.actionNeeded ? ` · ${board.boardWorkCounts.actionNeeded}` : ''}</option><option value="missing">Missing{board.boardWorkCounts.missing ? ` · ${board.boardWorkCounts.missing}` : ''}</option><option value="stale">Stale{board.boardWorkCounts.stale ? ` · ${board.boardWorkCounts.stale}` : ''}</option><option value="waiting">Waiting{board.boardWorkCounts.waiting ? ` · ${board.boardWorkCounts.waiting}` : ''}</option><option value="handoff">Handoff{board.boardWorkCounts.handoff ? ` · ${board.boardWorkCounts.handoff}` : ''}</option><option value="working">Working{board.boardWorkCounts.working ? ` · ${board.boardWorkCounts.working}` : ''}</option><option value="verifying">Verifying{board.boardWorkCounts.verifying ? ` · ${board.boardWorkCounts.verifying}` : ''}</option></select><select aria-label="Filter by dependency readiness" bind:value={() => board.filters.dependency, (value) => board.filters = { ...board.filters, dependency: value }} on:change={scheduleBoardReload}><option value="all">All dependencies</option><option value="blocked">Waiting on prerequisites</option><option value="ready">Prerequisites finished</option></select><select aria-label="Filter by label" bind:value={() => board.filters.label, (value) => board.filters = { ...board.filters, label: value }} on:change={scheduleBoardReload}><option value="all">All labels</option>{#each board.labels as label}<option value={label.id}>{label.name}</option>{/each}</select><select aria-label="Filter by assignee" bind:value={() => board.filters.assignee, (value) => board.filters = { ...board.filters, assignee: value }} on:change={scheduleBoardReload}><option value="all">All assignees</option>{#each Array.from(new Map(board.tasks.map((task) => [actorId(task.assignee), task.assignee])).entries()).filter(([id]) => id) as pair}<option value={pair[0]}>{actorName(pair[1]) || pair[0]}</option>{/each}</select><select aria-label="Sort tasks" bind:value={board.boardSort} on:change={scheduleBoardReload}><option value="position">Board order</option><option value="number">Task number</option><option value="priority">Priority</option><option value="title">Title</option><option value="created_at">Created</option><option value="updated_at">Updated</option></select><select aria-label="Sort direction" bind:value={board.boardOrder} on:change={scheduleBoardReload}><option value="asc">Ascending</option><option value="desc">Descending</option></select></div></BoardFilterPanel>
  {#if boardFiltersActive()}<button class="clear-filters" type="button" on:click={clearFilters}>Clear filters</button>{/if}
  {#if focusedColumnId(project.id, board.sortedColumns.map((column) => column.id))}<button class="clear-filters" type="button" on:click={() => setFocusedColumn(project.id, '')}>Show all columns</button>{/if}
  <details class="board-secondary-actions"><summary data-board-actions-trigger>Actions</summary><div class="board-secondary-panel"><div class="portable-actions" role="group" aria-label="Project archive"><button class="text-button" type="button" disabled={portable.portableBusy} on:click={() => void exportActiveProject()}>Export project</button><button class="text-button" type="button" disabled={portable.portableBusy} on:click={() => portable.portableFileInput?.click()}>Import archive</button></div><div class="bulk-selection-actions" role="group" aria-label="Bulk task selection"><button class="text-button" type="button" aria-label="Select all loaded filtered tasks" on:click={selectVisibleTasks} disabled={board.boardCriteriaTransition || board.boardLoading || !board.visibleTasks.length || bulk.allVisibleTasksSelected}>Select loaded tasks</button></div>
  <button class="icon-button" type="button" aria-label="Refresh board" on:click={() => loadBoard()}>↻</button>
</div></details><div class="bulk-selection-actions">{#if bulk.selectedTaskIds.size}<span class="bulk-selection-count" aria-live="polite">{bulk.selectedTaskIds.size} selected</span><button class="text-button" type="button" on:click={clearTaskSelection}>Clear selection</button><button class="button primary compact-button" type="button" data-bulk-review-trigger on:click={openBulkModal}>Review bulk changes</button>{/if}</div>
  <div class="board-toolbar-meta">
    <div class="task-total">
      <div>{board.visibleTasks.length} loaded {board.visibleTasks.length === 1 ? 'task' : 'tasks'}</div>
      <ProjectCapacity {project} compact />
    </div>
    {#if overflow.hasOverflow}<BoardOverflowControls state={overflow} onMove={onMoveColumns} />{/if}
  </div>
</section>
