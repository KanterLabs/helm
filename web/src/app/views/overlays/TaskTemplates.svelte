<script lang="ts">
  import { key as newTemplateId } from '../../../lib/api/client';
  import { taskModal } from '../../state/taskModal.svelte';
  import { session } from '../../state/session.svelte';

  type Template = { id: string; name: string; description: string; checklist: string };
  const builtins: Template[] = [
    {
      id: 'feature',
      name: 'Feature',
      description:
        '## Outcome\n\n## Acceptance criteria\n- Users can complete the flow with a keyboard.\n- Empty and failure states give a next step.\n\n## Agent instructions\nAttach a trace of the completed flow and flag remaining risks.',
      checklist:
        'Check the acceptance criteria\nVerify the main flow and failure states\nAttach evidence for review'
    },
    {
      id: 'fix',
      name: 'Fix a regression',
      description:
        '## Reproduction\n\n## Acceptance criteria\n- The original steps now succeed.\n- Adjacent workflows still work.\n\n## Agent instructions\nDocument the cause and attach verification steps.',
      checklist: 'Reproduce the issue\nVerify the fix\nCheck adjacent workflows'
    },
    {
      id: 'handoff',
      name: 'Review and handoff',
      description:
        '## Decision needed\n\n## Evidence\n\n## Acceptance criteria\n- A reviewer can repeat the verification.\n\n## Agent instructions\nList open questions and name the next action.',
      checklist: 'Link evidence\nRecord outstanding questions\nRequest review'
    }
  ];
  const key = 'helm.task-templates.v1.' + session.user?.id;
  function read(): Template[] {
    try {
      const saved = JSON.parse(localStorage.getItem(key) || '[]');
      return saved.filter(
        (item: Template) =>
          item && [item.id, item.name, item.description, item.checklist].every((v) => typeof v === 'string')
      );
    } catch {
      return [];
    }
  }
  let custom = $state.raw(read());
  let selected = $state('');
  let name = $state('');
  let message = $state('');
  let applied: Template | undefined;
  function apply(id: string) {
    const next = [...builtins, ...custom].find((item) => item.id === id);
    const description = taskModal.taskModalDescription;
    const items = taskModal.initialChecklist;
    // Preserve manual text when switching a template in an existing draft.
    const prefix = description === applied?.description ? '' : description;
    const extra = items === applied?.checklist ? '' : items;
    taskModal.taskModalDescription = [prefix, next?.description].filter(Boolean).join('\n\n');
    taskModal.initialChecklist = [extra, next?.checklist].filter(Boolean).join('\n');
    applied = next;
    selected = id;
    message = '';
  }
  function persist(next: Template[]) {
    try {
      localStorage.setItem(key, JSON.stringify(next));
      custom = next;
      message = 'Templates updated on this device.';
      name = '';
    } catch {
      message = 'Could not save templates on this device.';
    }
  }
</script>

<label
  >Task template
  <select value={selected} on:change={(e) => apply(e.currentTarget.value)}>
    <option value="">Blank task</option>
    {#each [...builtins, ...custom] as item}<option value={item.id}>{item.name}</option>{/each}
  </select>
</label>
<label
  >Description <span class="optional">Optional · Markdown supported</span><textarea
    rows="3"
    bind:value={taskModal.taskModalDescription}
    placeholder="What is the next step, and how will you know it’s done?"
  ></textarea></label
>
<details open={Boolean(selected)}>
  <summary>Checklist and saved templates</summary>
  <label
    >Checklist <span class="optional">One item per line</span><textarea
      rows="3"
      bind:value={taskModal.initialChecklist}
    ></textarea></label
  >
  <div class="save-template">
    <label
      >Template name<input maxlength="64" placeholder="Save for reuse on this device" bind:value={name} /></label
    >
    <button
      type="button"
      class="button quiet-button"
      disabled={!name.trim() || !(taskModal.taskModalDescription.trim() || taskModal.initialChecklist.trim())}
      on:click={() =>
        persist([
          ...custom,
          {
            id: newTemplateId(),
            name: name.trim(),
            description: taskModal.taskModalDescription,
            checklist: taskModal.initialChecklist
          }
        ])}>Save template</button
    >
  </div>
  {#if custom.some((t) => t.id === selected)}
    <button
      class="text-button"
      type="button"
      on:click={() => {
        persist(custom.filter((t) => t.id !== selected));
        selected = '';
      }}>Remove saved template</button
    >
  {/if}
  {#if message}<small role="status">{message}</small>{/if}
</details>

<style>
  summary {
    cursor: pointer;
    font-size: 13px;
    font-weight: 600;
    color: var(--ink-soft);
  }
  details[open] summary {
    margin-bottom: 12px;
  }
  .save-template {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: end;
    margin: 12px 0;
  }
  .save-template label {
    flex: 1 1 160px;
  }
</style>
