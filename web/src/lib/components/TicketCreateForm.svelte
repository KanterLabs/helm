<script lang="ts" context="module">
  import type { Task } from '../types';

  /** Unsent ticket fields; the parent keeps them so Cancel does not discard a draft. */
  export type TicketDraft = { title: string; description: string; priority: Task['priority']; assignMe: boolean };

  export function emptyTicketDraft(): TicketDraft {
    return { title: '', description: '', priority: 'normal', assignMe: true };
  }
</script>

<script lang="ts">
  import { api } from '../api';
  import { ambiguousCreation, creationNotice, creationOperationKey, reconcileCreation } from '../creationRetry';
  import type { Actor } from '../types';
  import { ticketErrorMessage, ticketPriorities, ticketPriorityLabels } from '../tickets';

  export let user: Actor;
  export let draft: TicketDraft = emptyTicketDraft();
  export let onPending: (pending: boolean) => void = () => undefined;
  export let onCreated: (task: Task, keepDraft: boolean) => void | Promise<void> = () => undefined;
  export let onCancel: () => void = () => undefined;

  let createError = '';
  let savedNotice = '';
  let createSaving = false;
  let pending: { actor: string; key: string; snapshot: string; input: Parameters<typeof api.createTicket>[0] } | null = null;

  async function createTicket() {
    if ((!pending && !draft.title.trim()) || createSaving) return;
    if (!pending) {
      pending = {
        actor: user.id,
        key: creationOperationKey(),
        snapshot: JSON.stringify(draft),
        input: {
          title: draft.title.trim(),
          description: draft.description.trim() || undefined,
          priority: draft.priority,
          assignee: draft.assignMe ? user.id : null
        }
      };
      onPending(true);
    }
    const operation = pending;
    createSaving = true;
    createError = '';
    savedNotice = '';
    try {
      const task = await reconcileCreation(() => api.createTicket(operation.input, operation.key));
      if (operation.actor !== user.id) return;
      const changed = JSON.stringify(draft) !== operation.snapshot;
      pending = null;
      onPending(false);
      if (changed) savedNotice = `Ticket ${task.key} was created. Your later edits are still here for a new ticket.`;
      else draft = { ...draft, title: '', description: '', priority: 'normal' };
      await onCreated(task, changed);
    } catch (error) {
      if (operation.actor !== user.id) return;
      if (!ambiguousCreation(error)) {
        pending = null;
        onPending(false);
      }
      createError = creationNotice(error) || ticketErrorMessage(error, 'The ticket could not be created.');
    } finally {
      createSaving = false;
    }
  }
</script>

<form class="ticket-create" aria-label="New ticket" on:submit|preventDefault={createTicket}>
  <label>Title<input bind:value={draft.title} maxlength="500" required={!pending} placeholder="What needs attention?" /></label>
  <label>Details <span class="optional">Optional</span><textarea rows="3" bind:value={draft.description} placeholder="Context, links, or the alert text"></textarea></label>
  <div class="ticket-create-row">
    <label>Priority<select bind:value={draft.priority}>{#each ticketPriorities as value}<option value={value}>{ticketPriorityLabels[value]}</option>{/each}</select></label>
    <label class="ticket-check"><input type="checkbox" bind:checked={draft.assignMe} /> Assign to me</label>
  </div>
  {#if savedNotice}<div role="status">{savedNotice}</div>{/if}
  {#if createError}<div class="inline-alert error" role="alert"><span>!</span>{createError}</div>{/if}
  <div class="ticket-create-actions"><button class="text-button" type="button" disabled={Boolean(pending)} on:click={onCancel}>Cancel</button><button class="button primary" type="submit" disabled={(!pending && !draft.title.trim()) || createSaving}>{createSaving ? 'Creating…' : pending ? 'Retry original submission' : 'Create ticket'}</button></div>
</form>

<style>
  .ticket-create { display: grid; gap: 10px; padding: 14px; border: 1px solid var(--border); border-radius: 10px; background: var(--surface); }
  .ticket-create label { display: grid; gap: 5px; font-size: var(--text-xs); font-weight: 600; }
  .ticket-create-row { display: flex; flex-wrap: wrap; align-items: end; gap: 14px; }
  .ticket-check { display: flex !important; align-items: center; gap: 6px !important; }
  .ticket-create-actions { display: flex; justify-content: flex-end; align-items: center; gap: 12px; }
  .optional { color: var(--muted); font-size: var(--text-xs); }
</style>
