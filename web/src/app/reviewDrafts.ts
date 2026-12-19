// Session drafts are scoped to a person, a task and a request or claim.
// A pending operation also freezes exactly what was sent, independently of
// the editor the person happened to have open when clicking a decision.
import type { ReviewInput, Task } from '../lib/types';
import { key as newKey } from '../lib/api/client';

export interface ReviewOperation {
  key: string;
  version: number;
  input: ReviewInput;
  attempts: number;
}

export interface ReviewDraft {
  mode: string;
  text: string;
  resolution: string;
  notes: string;
  /** The version this person actually inspected, even after a page reload. */
  version?: number;
  operation?: ReviewOperation;
}

const prefix = 'helm.review-draft.v1:';
const empty = (): ReviewDraft => ({ mode: '', text: '', resolution: '', notes: '' });

function storage(): Storage | null {
  try {
    return typeof sessionStorage === 'undefined' ? null : sessionStorage;
  } catch {
    return null;
  }
}

export function reviewDraftKey(actor: string, task: string, occurrence: string): string {
  return `${prefix}${actor}:${task}:${occurrence}`;
}

export function loadReviewDraft(key: string): ReviewDraft {
  try {
    const raw = storage()?.getItem(key);
    const parsed = raw ? JSON.parse(raw) as Partial<ReviewDraft> : null;
    if (!parsed || typeof parsed !== 'object') return empty();
    const operation = parsed.operation;
    if (operation && (!operation.key || !Number.isSafeInteger(operation.version) || !operation.input?.action ||
        !Number.isSafeInteger(operation.attempts))) delete parsed.operation;
    return { ...empty(), ...parsed, text: String(parsed.text || ''), notes: String(parsed.notes || '') };
  } catch {
    return empty();
  }
}

/** The completed occurrence may have left the queue before the reply arrived.
 * Recover its pending action before offering any decision on a fresh request. */
export function restoreReviewDraft(actor: string, task: string, liveKey: string, decided?: string) {
  const current = loadReviewDraft(liveKey);
  const scope = reviewDraftKey(actor, task, '');
  if (!current.operation) {
    try {
      for (const key of Object.keys(storage() || {})) {
        if (!key.startsWith(scope) || key === liveKey) continue;
        const draft = loadReviewDraft(key);
        if (draft.operation) return { key, draft };
      }
    } catch {
      // Browsers can deny storage access even when reading an existing key.
    }
    if (decided && reviewDraftIsEmpty(current)) {
      const key = reviewDraftKey(actor, task, decided);
      const draft = loadReviewDraft(key);
      if (!reviewDraftIsEmpty(draft)) return { key, draft };
    }
  }
  return { key: liveKey, draft: current };
}

export function reviewDraftIsEmpty(draft: ReviewDraft): boolean {
  return !draft.text.trim() && !draft.notes.trim() && !draft.resolution && !draft.operation;
}

export function saveReviewDraft(key: string, draft: ReviewDraft): void {
  try {
    if (reviewDraftIsEmpty(draft) && !draft.mode) storage()?.removeItem(key);
    else storage()?.setItem(key, JSON.stringify(draft));
  } catch {
    // Private browsing or a full quota: the draft still lives in memory.
  }
}

export function clearReviewDraft(key: string): void {
  try {
    storage()?.removeItem(key);
  } catch {
    // Nothing retained to clear.
  }
}

export function clearAllReviewDrafts(): void {
  const store = storage();
  if (!store) return;
  try {
    Object.keys(store).filter((name) => name.startsWith(prefix)).forEach((name) => store.removeItem(name));
  } catch {
    // Nothing retained to clear.
  }
}

export function newReviewOperation(version: number, input: ReviewInput): ReviewOperation {
  return { key: newKey(), version, input, attempts: 0 };
}

/**
 * Only the original occurrence can prove the outcome. For administrator
 * decisions the server records the public claim generation as request_id.
 * The latest task can supersede a receipt, so a missing decision isn't a
 * refusal. A still-open occurrence on a higher version rules out the write.
 */
export function reviewResult(task: Task, operation: ReviewOperation, actor: string, receipt = false) {
  const { input, version } = operation;
  const status = task.work_status;
  if (!status || task.version <= version) return 'unknown';
  const occurrence = input.request_id || input.claim_generation;
  const last = status.last_decision;
  if (occurrence && last?.request_id === occurrence) {
    if (last.actor_id !== actor || last.action !== input.action || last.reason !== (input.reason || '')) return 'superseded';
    // Resolution notes are only proven by a successful replay of the exact
    // mutation. Task reads expose the resolution, but omit the notes.
    if (input.resolution && task.bug?.resolution !== input.resolution) return 'unknown';
    if (input.resolution_notes && !receipt) return 'unknown';
    return 'confirmed';
  }
  const stillOpen = input.claim_generation ? status.claim_generation : status.request?.id;
  return occurrence && stillOpen === occurrence ? 'superseded' : 'unknown';
}

/** After this many attempts a read-only check is required before retrying. */
export const reviewRetryLimit = 3;
