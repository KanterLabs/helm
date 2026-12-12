<script lang="ts">
  import { tick } from 'svelte';
  import { api } from '../api';
  import type { Assignee } from '../api/workspace';

  let {
    project,
    value = $bindable(''),
    label = 'Assignee',
    previous = '',
    empty = 'Unassigned',
    disabled = false,
    onPick
  }: {
    project: string;
    value?: string;
    label?: string;
    previous?: string;
    empty?: string;
    disabled?: boolean;
    onPick?: (id: string) => void;
  } = $props();
  const uid = $props.id();
  let input: HTMLInputElement;
  let open = $state(false);
  let query = $state('');
  let rows = $state.raw<Assignee[]>([]);
  let selected = $state.raw<Assignee>();
  let loading = $state(false);
  let partial = $state(false);
  let error = $state('');
  let active = $state(-1);
  const displayed = $derived(
    value ? (selected?.id === value ? selected.name : previous || 'Current assignee') : ''
  );
  $effect(() => {
    const id = value,
      scope = project,
      term = query.trim(),
      expanded = open;
    if (!scope || (!expanded && (!id || selected?.id === id))) return;
    const controller = new AbortController();
    loading = true;
    active = -1;
    rows = [];
    error = '';
    const timer = setTimeout(
      async () => {
        try {
          const result = await api.assignees(scope, term, term ? '' : id, controller.signal);
          if (controller.signal.aborted) return;
          rows = result.data.slice().sort((a, b) => Number(a.kind === 'agent') - Number(b.kind === 'agent'));
          partial = result.partial;
          if (!term) selected = rows.find((row) => row.id === id);
        } catch {
          if (!controller.signal.aborted) error = 'Could not load assignees. Try again.';
        } finally {
          if (!controller.signal.aborted) loading = false;
        }
      },
      term ? 170 : 0
    );
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  });
  function close() {
    open = false;
    query = '';
    active = -1;
  }
  function choose(person?: Assignee) {
    selected = person;
    value = person?.id || '';
    close();
    onPick?.(value);
  }
  function keydown(e: KeyboardEvent) {
    if (e.key === 'Escape' && open) {
      e.stopPropagation();
      e.preventDefault();
      close();
    } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      open = true;
      if (rows.length) {
        active = e.key === 'ArrowDown' ? (active + 1) % rows.length : active <= 0 ? rows.length - 1 : active - 1;
        void tick().then(() => document.getElementById(uid + '-' + active)?.scrollIntoView({ block: 'nearest' }));
      }
    } else if (e.key === 'Enter' && open) {
      e.preventDefault();
      if (rows[active]) choose(rows[active]);
      else if (rows.length === 1 && query.trim()) choose(rows[0]);
    }
  }
</script>

<div class="assignee-picker">
  <label for={uid}>{label}</label>
  <div class="pick-input">
    <input
      id={uid}
      bind:this={input}
      role="combobox"
      autocomplete="off"
      aria-autocomplete="list"
      aria-expanded={open}
      aria-controls={uid + '-options'}
      aria-activedescendant={active >= 0 ? uid + '-' + active : undefined}
      {disabled}
      placeholder={open ? 'Search people and agents' : empty}
      value={open ? query : displayed}
      on:focus={() => (open = true)}
      on:click={() => (open = true)}
      on:blur={close}
      on:input={(e) => {
        query = e.currentTarget.value;
        open = true;
      }}
      on:keydown={keydown}
    />
    {#if value}<button
        type="button"
        class="text-button"
        aria-label={'Clear ' + label}
        {disabled}
        on:click={() => choose()}>×</button
      >{/if}
  </div>
  {#if open}
    <div class="pick-menu" role="listbox" aria-label={label} id={uid + '-options'}>
      {#each rows as person, i (person.id)}
        {#if person.kind !== rows[i - 1]?.kind}<small role="presentation"
            >{person.kind === 'human' ? 'People' : 'Agents'}</small
          >{/if}
        <button
          id={uid + '-' + i}
          type="button"
          role="option"
          tabindex="-1"
          class:highlight={active === i}
          aria-selected={value === person.id}
          on:mousedown|preventDefault
          on:click={() => choose(person)}
        >
          {person.name}{#if rows.some((row) => row.id !== person.id && row.name === person.name)}
            · {person.id.slice(-6)}{/if}
        </button>
      {/each}
      {#if loading || error || !rows.length || partial}
        <small role="presentation"
          >{loading
            ? 'Searching…'
            : error || (!rows.length ? 'No matches' : 'Type more to narrow the list')}</small
        >
      {/if}
    </div>
  {/if}
</div>

<style>
  .assignee-picker {
    min-width: 0;
    display: grid;
    gap: 6px;
    align-content: start;
  }
  .pick-input {
    display: flex;
    align-items: center;
    gap: 6px;
  }
  .pick-input input {
    min-height: 44px;
    width: 100%;
    min-width: 0;
    font: inherit;
    padding: 9px 10px;
    border: 1px solid var(--border-strong);
    border-radius: 8px;
    background: var(--surface);
    color: var(--ink);
  }
  .pick-menu {
    max-height: 190px;
    overflow: auto;
    border: 1px solid var(--border-strong);
    border-radius: 8px;
    padding: 4px;
    background: var(--surface);
  }
  .pick-menu button,
  .pick-menu small {
    display: block;
    padding: 8px;
    width: 100%;
    text-align: left;
    overflow-wrap: anywhere;
  }
  .pick-menu small {
    color: var(--muted);
    font-size: 11px;
    font-weight: 600;
  }
  .pick-menu button {
    background: none;
    color: var(--ink);
    border: 0;
    border-radius: 6px;
    font-size: 13px;
    cursor: pointer;
  }
  .pick-menu button:hover,
  .pick-menu button.highlight,
  .pick-menu button[aria-selected='true'] {
    background: var(--purple-soft);
    color: var(--purple);
  }
</style>
