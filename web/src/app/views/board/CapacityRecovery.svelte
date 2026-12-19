<script lang="ts">
  import { onMount, tick } from 'svelte';
  import { api } from '../../../lib/api';
  import { capacitySummary } from '../../../lib/capacity';
  import { loadRecovery, recoveryGroups } from '../../board/recovery';
  import { refreshProjectCapacity } from '../../board/capacity';
  import { loadBoard } from '../../board/load';
  import { toast } from '../../feedback';
  import { openWorkTaskById } from '../../releases/load';
  import { session } from '../../state/session.svelte';
  import { workspace } from '../../state/workspace.svelte';
  import { replaceTask } from '../../taskSync';

  let { projectId, close }: { projectId: string; close: () => void } = $props();
  let snapshot = $state.raw<Awaited<ReturnType<typeof loadRecovery>>>();
  let selected = $state<string[]>([]);
  let preview = $state(false);
  let loading = $state(false);
  let saving = $state(false);
  let error = $state('');
  let heading: HTMLHeadingElement;
  let mounted = false;

  const cards = $derived(snapshot?.cards ?? []);
  const chosen = $derived(cards.filter((card) => card.movable && selected.includes(card.task.id)));
  const groups = $derived(recoveryGroups(preview ? chosen : cards));
  const after = $derived(cards.length - chosen.length);
  const canApply = $derived(chosen.length > 0 && chosen.length <= 100 && !saving && !error);

  onMount(() => {
    mounted = true;
    void reload();
    return () => { mounted = false; };
  });

  function current() {
    return mounted && session.user && workspace.activeProject?.id === projectId;
  }

  async function reload() {
    selected = [];
    snapshot = undefined;
    preview = false;
    loading = true;
    error = '';
    try {
      const value = await loadRecovery(projectId);
      if (current()) snapshot = value;
    } catch {
      if (current()) error = 'Could not verify the Active cards and Ready column. Reload cards to try again.';
    } finally {
      loading = false;
    }
  }

  async function showPreview(value: boolean) {
    preview = value;
    await tick();
    heading?.focus();
  }

  async function apply() {
    if (!current() || !preview || !snapshot || !canApply) return;
    const ready = snapshot.ready;
    const mutations = chosen.map(({ task }) => ({
      task: task.id,
      version: task.version,
      operation: 'move' as const,
      source: 'capacity_recovery',
      expected_source_column_id: task.column_id,
      destination_column_id: ready.id
    }));
    saving = true;
    try {
      const result = await api.bulkTasks(projectId, { mode: 'atomic', mutations });
      if (!current()) return;
      if (result.applied !== mutations.length) {
        error = 'No cards moved. A card or column changed after this preview. Reload cards and select again.';
        await tick();
        heading?.focus();
        return;
      }
      for (const item of result.results) {
        if (item.task) replaceTask(item.task, true);
      }
      toast('success', `Moved ${result.applied} to ${ready.name}.`);
      close();
      void refreshProjectCapacity(projectId);
      void loadBoard({ background: true });
    } catch {
      if (current()) error = 'Could not confirm the result. Reload cards to check the latest board before trying again.';
    } finally {
      saving = false;
    }
  }
</script>

<section class="recovery" aria-label="Capacity recovery" aria-busy={loading || saving}>
  <h3 tabindex="-1" bind:this={heading}>{preview ? 'Confirm moves' : 'Capacity recovery'}</h3>
  {#if loading}
    <p role="status">Loading all In Progress cards…</p>
  {:else if error}
    <p class="error" role="alert">{error}</p>
    <button type="button" class="button quiet-button" onclick={reload}>Reload cards</button>
  {:else if snapshot}
    {#if preview}
      <p role="status">After moving {chosen.length} to {snapshot.ready.name} · {after} of {snapshot.limit} in progress · {capacitySummary(after, snapshot.limit)}.</p>
    {:else}
      <p>{cards.filter((c) => c.awaiting).length} awaiting a decision · {cards.filter((c) => c.expired).length} expired claims · {cards.filter((c) => !c.task.claimed_by).length} missing claims</p>
      <p>Select up to 100 cards to return to {snapshot.ready.name}. Open a held card to review its next action.</p>
    {/if}
    <div class="choices">
      {#each groups as [name, group] (name)}
        <fieldset>
          <legend>{name}</legend>
          {#each group as { task, movable } (task.id)}
            {#if preview}
              <p>{task.key} · {task.title}</p>
            {:else if movable}
              <label>
                <input type="checkbox" value={task.id} bind:group={selected} disabled={selected.length >= 100 && !selected.includes(task.id)} />
                <span>{task.key} · {task.title}</span>
              </label>
            {:else}
              <button class="text-button" type="button" onclick={() => openWorkTaskById(task.id)}>{task.key} · {task.title}</button>
            {/if}
          {/each}
        </fieldset>
      {/each}
    </div>
    <div class="controls">
      {#if preview}
        <button class="button primary" type="button" disabled={!canApply} onclick={apply}>Move {chosen.length} to {snapshot.ready.name}</button>
        <button class="button quiet-button" type="button" disabled={saving} onclick={() => showPreview(false)}>Edit selection</button>
      {:else}
        <span role="status">{chosen.length} selected</span>
        <button class="button primary" type="button" disabled={!canApply} onclick={() => showPreview(true)}>Preview moves</button>
      {/if}
      <button class="text-button" type="button" disabled={saving} onclick={close}>Cancel</button>
    </div>
  {/if}
</section>

<style>
  .recovery { flex: 1 0 100%; min-width: 0; color: var(--ink); overflow-wrap: anywhere; }
  h3 { scroll-margin-block-start: 80px; margin: 6px 0; font-size: var(--text-sm); }
  p { margin: 5px 0; }
  .choices { overflow: auto; max-height: min(35dvh, 22rem); margin-top: 8px; border: 1px solid var(--border); border-radius: 8px; }
  fieldset { margin: 0; padding: 0 10px 6px; min-width: 0; border: 0; }
  legend { padding: 8px 0 4px; font-weight: 600; }
  label, .controls { display: flex; align-items: center; gap: 8px; }
  label, button { min-height: 44px; cursor: pointer; }
  input { width: 18px; height: 18px; flex-shrink: 0; margin: 0; }
  .controls { flex-wrap: wrap; margin-top: 8px; }
  .choices button { display: block; text-align: left; white-space: normal; }
  .error { color: var(--danger); }
</style>
