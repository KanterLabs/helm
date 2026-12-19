<script lang="ts">
  // The one place a person records a decision on a request or intervenes on a
  // stuck claim. The buttons mirror the server's `work_status.actions` hint;
  // the server rechecks actor, version, request and guards on every submit.
  import { onDestroy, tick, untrack } from 'svelte';
  import { api } from '../../../lib/api';
  import { offlineReadOnly } from '../../../lib/connectivity';
  import { dependencyBlocked } from '../../../lib/dependencies';
  import { actorId } from '../../../lib/state';
  import { ApiError, type ReviewAction, type ReviewInput, type Task } from '../../../lib/types';
  import {
    decisionLabels, decisionOutcomes, decisionSummary, isIntervention, permittedReviewActions, secondaryFacts, workReasonLabel, workStatusFor
  } from '../../../lib/workStatus';
  import { resolutionLabels } from '../../constants';
  import { friendlyError, toast } from '../../feedback';
  import {
    clearReviewDraft, loadReviewDraft, newReviewOperation, restoreReviewDraft, reviewDraftIsEmpty, reviewDraftKey,
    reviewResult, reviewRetryLimit, saveReviewDraft, type ReviewDraft
  } from '../../reviewDrafts';
  import { session } from '../../state/session.svelte';
  import { replaceTask } from '../../taskSync';
  import { resolutions, textModes, type TextMode } from './reviewDecisionInputs';

  let {
    task,
    always = false,
    onDone = () => undefined,
    onLatest = () => undefined
  }: {
    task: Task;
    /** Show the reason even when this person has nothing to decide. */
    always?: boolean;
    /** The server confirmed a decision. */
    onDone?: (updated: Task, action: ReviewAction) => void;
    /** A newer copy was fetched for a conscious recheck. */
    onLatest?: (latest: Task) => void;
  } = $props();

  const status = $derived(workStatusFor(task));
  const request = $derived(status?.request);
  const actions = $derived(permittedReviewActions(status));
  const me = $derived(session.user?.id || '');
  const liveKey = $derived(reviewDraftKey(me, task.id, request?.id || status?.claim_generation || 'claim'));

  const initial = untrack(() => restoreReviewDraft(me, task.id, liveKey, status?.last_decision?.request_id));
  const restored = !reviewDraftIsEmpty(initial.draft);
  let heldKey = $state(initial.key);
  let draft = $state<ReviewDraft>(initial.draft);
  let basis = $state(untrack(() => initial.draft.version ?? task.version));
  let busy = $state(false);
  let conflict = $state(false);
  let uncertain = $state(Boolean(initial.draft.operation));
  let mounted = true;
  onDestroy(() => { mounted = false; });
  let error = $state('');
  let recheckButton = $state<HTMLButtonElement>();
  let section = $state<HTMLElement>();

  const defaultMode = $derived<TextMode | ''>(request?.kind === 'waiting' && actions.includes('answer') ? 'answer' : '');
  const mode = $derived((draft.mode || defaultMode) as TextMode | '');
  const stale = $derived(task.version !== basis);
  // Typed text whose request closed, or whose decision is no longer offered.
  const orphan = $derived(
    !reviewDraftIsEmpty(draft) && (heldKey !== liveKey || Boolean(draft.mode && !actions.includes(draft.mode as ReviewAction)))
  );
  const bug = $derived(task.kind === 'bug');
  const prerequisites = $derived(dependencyBlocked(task));
  const checklistRequired = $derived(
    task.checklist_summary?.completion_policy === 'require' && task.checklist_summary.open > 0
  );
  const exhausted = $derived(uncertain && (draft.operation?.attempts || 0) >= reviewRetryLimit);
  const locked = $derived(busy || conflict || Boolean(draft.operation) || $offlineReadOnly);
  const visible = $derived(always || Boolean(request || status?.last_decision || actions.length || orphan || draft.operation));
  const acceptBlocked = $derived(prerequisites || checklistRequired || (bug && !draft.resolution));

  $effect(() => {
    // Follow a new occurrence only when nothing typed would be left behind.
    if (liveKey !== heldKey && reviewDraftIsEmpty(draft)) {
      heldKey = liveKey;
      draft = loadReviewDraft(liveKey);
    }
  });
  function persist() {
    if (session.user) saveReviewDraft(heldKey, { ...$state.snapshot(draft), version: basis });
  }
  $effect(persist);

  function name(id: string | undefined): string {
    if (!id) return '';
    if (id === me) return 'you';
    if (id === actorId(task.assignee)) return task.assignee_name || 'the assignee';
    if (id === actorId(task.claimed_by)) return task.claim_name || 'the current worker';
    if (id === task.agent_work?.actor_id) return task.agent_name || 'the previous worker';
    return 'a project member';
  }
  const when = (value: string | undefined) => {
    const parsed = value ? Date.parse(value) : NaN;
    return Number.isNaN(parsed) ? '' : new Date(parsed).toLocaleString();
  };

  function discard() {
    if (busy || draft.operation) return;
    clearReviewDraft(heldKey);
    heldKey = liveKey;
    draft = loadReviewDraft(liveKey);
    basis = draft.version ?? task.version;
    error = '';
    conflict = uncertain = false;
  }

  function build(action: ReviewAction): ReviewInput {
    const input: ReviewInput = { action };
    if (isIntervention(action)) input.claim_generation = status?.claim_generation;
    else input.request_id = request?.id;
    const text = draft.text.trim();
    if (action in textModes && text) input.reason = text;
    if (action === 'accept' && bug) {
      input.resolution = draft.resolution;
      if (draft.notes.trim()) input.resolution_notes = draft.notes.trim();
    }
    return input;
  }

  async function showConflict() {
    // The recheck control is disabled while busy and could not take focus.
    busy = false;
    conflict = true;
    uncertain = false;
    error = '';
    draft.operation = undefined;
    await tick();
    recheckButton?.focus();
  }

  function finish(updated: Task, action: ReviewAction) {
    clearReviewDraft(heldKey);
    draft = { mode: '', text: '', resolution: '', notes: '' };
    conflict = uncertain = false;
    error = '';
    // A receipt can predate a newer change that arrived through the live queue.
    const current = task.version > updated.version ? task : updated;
    basis = current.version;
    replaceTask(current, true);
    toast('success', `${updated.key} ${decisionOutcomes[action]}.`);
    onDone(current, action);
    // Still mounted (the drawer): put focus on the recorded outcome.
    void tick().then(() => section?.isConnected && section.focus());
  }

  async function submit(action?: ReviewAction) {
    if (busy || $offlineReadOnly) return;
    const retrying = Boolean(draft.operation);
    if (action) {
      if (locked) return;
      if (stale) return void showConflict();
      draft.operation = newReviewOperation(basis, build(action));
      if (action in textModes) draft.mode = action;
    }
    if (!draft.operation || exhausted) return;
    // The pending copy is the only source for a retry. Live edits, a new
    // occurrence and the open text editor must never alter its payload.
    draft.operation.attempts++;
    const operation = $state.snapshot(draft.operation);
    const generation = session.sessionGeneration;
    const id = task.id;
    persist();
    busy = true;
    error = '';
    try {
      const updated = await api.reviewTask(id, operation.version, operation.input, operation.key);
      if (!mounted || generation !== session.sessionGeneration) return;
      if (updated?.id === id && reviewResult(updated, operation, me, true) === 'confirmed') {
        finish(updated, operation.input.action);
      } else {
        uncertain = true;
      }
    } catch (reason) {
      if (!mounted || generation !== session.sessionGeneration) return;
      if (retrying) {
        // Even a definite rejection of this retry cannot establish whether
        // the earlier request committed. Reconcile the original occurrence.
        uncertain = true;
        if (reason instanceof ApiError && reason.status > 0 && reason.status < 500) {
          error = 'The retry was declined. Check what was saved before deciding again.';
        }
      } else if (reason instanceof ApiError && (reason.status === 412 || reason.status === 409)) {
        await showConflict();
      } else if (reason instanceof ApiError && reason.status < 500 && reason.status !== 408) {
        // A first-attempt refusal (including a local offline write block).
        draft.operation = undefined;
        error = friendlyError(reason, 'The decision could not be recorded.');
      } else {
        uncertain = true;
      }
    } finally {
      busy = false;
    }
  }

  /** Read-only reconciliation. No new decision is sent by this button. */
  async function recheck() {
    if (busy || $offlineReadOnly) return;
    const generation = session.sessionGeneration;
    const id = task.id;
    busy = true;
    try {
      const fetched = await api.getTask(id);
      if (!mounted || generation !== session.sessionGeneration) return;
      if (fetched?.id !== id || !fetched.work_status) {
        error = 'The server could not confirm this decision. Your draft is kept.';
        return;
      }
      const latest = task.version > fetched.version ? task : fetched;
      const pending = draft.operation;
      const result = pending ? reviewResult(latest, pending, me) : undefined;
      if (pending && result === 'confirmed') {
        finish(latest, pending.input.action);
        return;
      }
      replaceTask(latest, false);
      onLatest(latest);
      if (pending && result === 'unknown') {
        // The original key is still needed, even if the request looks open.
        if (exhausted) pending.attempts = 0;
        error = 'The decision is still unconfirmed. Retrying will submit it if the original request never reached Helm.';
      } else {
        basis = latest.version;
        conflict = uncertain = false;
        draft.operation = undefined;
        error = '';
      }
      await tick();
      section?.focus();
    } catch (reason) {
      if (mounted && generation === session.sessionGeneration) {
        error = friendlyError(reason, 'This task is no longer available to you. Your draft is kept on this device.');
      }
    } finally {
      busy = false;
    }
  }

  function toggle(next: TextMode) {
    draft.mode = mode === next && next !== defaultMode ? '' : next;
  }
</script>

{#if status && visible}
  <section
    bind:this={section}
    class="review-decision"
    aria-label={`Decision for ${task.key}`}
    aria-busy={busy}
    tabindex="-1"
  >
    <div class="reason-line">
      <span class="reason" data-reason={status.reason}>{workReasonLabel(status.reason)}</span>
      {#each secondaryFacts(status) as fact}<span class="fact">{workReasonLabel(fact)}</span>{/each}
    </div>
    {#if status.responsible_actor_id || status.deadline}
      <p class="meta">
        {#if status.responsible_actor_id}Waiting on {name(status.responsible_actor_id)}{/if}{#if status.responsible_actor_id && status.deadline} · {/if}{#if status.deadline}{task.claimed_by ? 'Claim ends' : 'Due'} <time datetime={status.deadline}>{when(status.deadline)}</time>{/if}
      </p>
    {/if}

    {#if request}
      <dl>
        <div><dt>{request.kind === 'waiting' ? 'Question' : 'What changed'}</dt><dd>{request.summary || 'Not recorded'}</dd></div>
        <div><dt>Next step</dt><dd>{request.next_action || 'Not recorded'}</dd></div>
        <div><dt>Done when</dt><dd>{request.finish_condition || task.finish_condition || 'Not recorded'}</dd></div>
        <div>
          <dt>Requested</dt>
          <dd>
            <time datetime={request.created_at}>{when(request.created_at)}</time> by {name(request.originator_id)} · v{request.submitted_version}
            · {request.recipient_count === 1 ? '1 person notified' : `${request.recipient_count} people notified`}
          </dd>
        </div>
      </dl>
    {/if}

    {#if status.last_decision}
      <p class="recorded" data-last-decision={status.last_decision.action}>
        <strong>{decisionSummary(status.last_decision)}</strong> · <time datetime={status.last_decision.at}>{when(status.last_decision.at)}</time>
        {#if status.last_decision.reason}<span class="recorded-reason">{status.last_decision.reason}</span>{/if}
      </p>
    {/if}

    {#if actions.some(isIntervention)}
      <p class="meta">
        {task.claim_name || 'A worker'} holds this claim · last check-in {when(task.agent_work?.updated_at) || 'not recorded'}.
      </p>
    {/if}

    {#if status.reason === 'legacy_handoff' && status.claim_generation && !actions.length}
      <p class="meta">
        The worker still holds this claim. It can release the claim, or an administrator can convert this handoff into a
        review.
      </p>
    {/if}

    {#if !draft.operation && (conflict || stale)}
      <p role={conflict ? 'alert' : 'status'} class="notice">
        This task changed {conflict ? 'while you were deciding' : 'during review'}. Check the latest outcome before deciding. Your draft is kept.
        <button bind:this={recheckButton} type="button" class="text-button" disabled={busy || $offlineReadOnly} onclick={recheck}>Review latest version</button>
      </p>
    {/if}
    {#if uncertain && draft.operation}
      <p role="alert" class="notice">
        We couldn’t confirm “{decisionLabels[draft.operation.input.action]}” on version {draft.operation.version}. Your draft is kept.
        {#if !exhausted}
          <button type="button" class="text-button" disabled={busy || $offlineReadOnly} onclick={() => submit()}>Retry the same decision</button>
        {/if}
        <button type="button" class="text-button" disabled={busy || $offlineReadOnly} onclick={recheck}>Check what was saved</button>
      </p>
    {/if}
    {#if error}<p role="alert" class="notice">{error}</p>{/if}
    {#if restored && !orphan && !reviewDraftIsEmpty(draft)}<p class="meta">Draft restored from this browser.</p>{/if}

    {#if orphan && draft.operation}
      {#if draft.text || draft.notes}
        <label>Your pending draft<textarea rows="3" readonly value={draft.text || draft.notes}></textarea></label>
      {/if}
    {:else if orphan}
      <p role="status" class="notice">
        {request || actions.length ? 'The decision you were writing is no longer available here.' : 'This request was already decided.'}
        You can copy your draft below.
      </p>
      <label>Your unsent draft<textarea rows="3" readonly value={draft.text || draft.notes}></textarea></label>
      <div class="buttons"><button type="button" class="button quiet-button" disabled={busy} onclick={discard}>Discard draft</button></div>
    {:else if actions.length}
      {#if actions.includes('accept')}
        {#if prerequisites}<p class="guard">Finish the outstanding prerequisite before accepting this work.</p>{/if}
        {#if checklistRequired}<p class="guard">Finish the required checklist in the task details before accepting this work.</p>{/if}
        {#if bug}
          <label for={`review-resolution-${task.id}`}>Resolution</label>
          <select id={`review-resolution-${task.id}`} bind:value={draft.resolution} disabled={locked}>
            <option value="">Choose a resolution</option>
            {#each resolutions as value}<option {value}>{resolutionLabels[value]}</option>{/each}
          </select>
          <label>Resolution notes<textarea rows="2" maxlength="3000" bind:value={draft.notes} disabled={locked}></textarea></label>
          <p class="meta">Mark a duplicate from the task details, where the original issue is chosen.</p>
        {/if}
      {/if}
      <div class="buttons">
        {#if actions.includes('accept')}
          <button type="button" class="button primary" disabled={locked || acceptBlocked} onclick={() => submit('accept')}
            >{bug ? 'Resolve and complete' : 'Accept and complete'}</button
          >
        {/if}
        {#each actions.filter((action) => action in textModes && action !== defaultMode) as action}
          <button type="button" class="button quiet-button" aria-pressed={mode === action} disabled={locked} onclick={() => toggle(action as TextMode)}
            >{textModes[action as TextMode].open}</button
          >
        {/each}
        {#if actions.includes('ready')}<button type="button" class="button quiet-button" disabled={locked} onclick={() => submit('ready')}>Return to Ready</button>{/if}
        {#if actions.includes('backlog')}<button type="button" class="button quiet-button" disabled={locked} onclick={() => submit('backlog')}>Move to Backlog</button>{/if}
      </div>
      {#if mode && actions.includes(mode)}
        <div class="text-form">
          <label>{textModes[mode].label}<textarea rows="3" maxlength="3000" bind:value={draft.text} disabled={locked}></textarea></label>
          <button type="button" class="button primary" disabled={locked || !draft.text.trim()} onclick={() => submit(mode as ReviewAction)}
            >{textModes[mode].submit}</button
          >
          <p class="meta">{textModes[mode].help}</p>
        </div>
      {/if}
    {/if}
  </section>
{/if}

<style>
  .review-decision {
    display: grid;
    gap: 10px;
    min-width: 0;
    padding: 12px;
    border: 1px solid var(--border);
    border-radius: 10px;
    background: var(--surface);
    font-size: 13px;
    overflow-wrap: anywhere;
  }
  .review-decision:focus-visible {
    outline: 2px solid var(--purple);
    outline-offset: 2px;
  }
  .reason-line,
  .buttons {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
  }
  .reason,
  .fact {
    padding: 3px 8px;
    border-radius: 5px;
    font-size: 11px;
    font-weight: 600;
  }
  .reason {
    background: var(--purple-soft);
    color: var(--purple);
  }
  .fact {
    background: var(--surface-muted);
    color: var(--ink-soft);
  }
  dl {
    display: grid;
    gap: 6px;
    margin: 0;
  }
  dl > div {
    display: grid;
    grid-template-columns: minmax(84px, 1fr) minmax(0, 3fr);
    gap: 8px;
  }
  dt {
    color: var(--ink-soft);
    font-weight: 600;
  }
  dd {
    margin: 0;
    white-space: pre-line;
  }
  p {
    margin: 0;
    line-height: 1.5;
  }
  .meta,
  .guard {
    color: var(--ink-soft);
  }
  .notice,
  .recorded {
    padding: 8px 10px;
    border-radius: 8px;
    background: var(--amber-soft);
    color: var(--ink);
  }
  .recorded {
    background: var(--surface-muted);
  }
  .recorded-reason {
    display: block;
    margin-top: 4px;
    white-space: pre-line;
  }
  label {
    display: grid;
    gap: 6px;
    color: var(--ink-soft);
  }
  .text-form {
    display: grid;
    gap: 8px;
    justify-items: start;
  }
  .text-form label {
    width: 100%;
  }
  select,
  textarea {
    min-width: 0;
    max-width: 100%;
    width: 100%;
    box-sizing: border-box;
    padding: 9px;
    border: 1px solid var(--border-strong);
    border-radius: 8px;
    background: var(--surface);
    color: var(--ink);
    font: inherit;
  }
  @media (max-width: 600px) {
    dl > div {
      grid-template-columns: minmax(0, 1fr);
      gap: 2px;
    }
    .buttons .button,
    .text-form .button {
      min-height: 44px;
    }
  }
</style>
