// One place for the words shown for a server-derived work status. Board,
// drawer and the review queue all read these so a reason never differs.
import type { ReviewAction, Task, WorkStatus } from './types';

export const workReasonLabels: Record<string, string> = {
  blocked: 'Blocked',
  waiting: 'Decision needed',
  review: 'Review requested',
  continuation: 'Continuation requested',
  legacy_handoff: 'Held handoff',
  expired: 'Expired claim',
  quiet: 'Quiet claim',
  unclaimed: 'Unclaimed',
  verifying: 'Verifying',
  working: 'Working',
  assigned: 'Assigned',
  completed: 'Completed',
  idle: 'No current claim'
};

/** Queue order: a blocker outranks a question, a review and stale claims. */
export const workReasonOrder = Object.keys(workReasonLabels);

/** Reasons that mean a person, not the current worker, should act. */
const attention = new Set(['blocked', 'waiting', 'review', 'continuation', 'legacy_handoff', 'expired', 'quiet', 'unclaimed']);

export function workStatusFor(task: Pick<Task, 'work_status'> | null | undefined): WorkStatus | null {
  const status = task?.work_status;
  return status && typeof status === 'object' && typeof status.reason === 'string' ? status : null;
}

export function workReasonLabel(reason: string): string {
  return workReasonLabels[reason] || reason.replaceAll('_', ' ');
}

export function workReasonNeedsAttention(reason: string): boolean {
  return attention.has(reason);
}

const reviewActions: ReviewAction[] = [
  'accept', 'changes', 'ready', 'backlog', 'continue', 'cancel', 'answer', 'recover', 'convert_review', 'convert_continuation'
];

/** The permitted decisions, in a stable display order. Unknown hints are ignored. */
export function permittedReviewActions(status: WorkStatus | null): ReviewAction[] {
  const allowed = new Set(status?.actions || []);
  return reviewActions.filter((action) => allowed.has(action));
}

/** Interventions on a claim rather than answers to a request. */
export function isIntervention(action: ReviewAction): boolean {
  return action === 'recover' || action === 'convert_review' || action === 'convert_continuation';
}

/** Whether an open review means generic claim and pickup must stay hidden. */
export function pendingDecision(task: Pick<Task, 'work_status'> | null | undefined): boolean {
  const status = workStatusFor(task);
  return Boolean(status?.request && status.request.kind !== 'continuation');
}

export const decisionLabels: Record<string, string> = {
  accept: 'Accepted',
  changes: 'Changes requested',
  ready: 'Returned to Ready',
  backlog: 'Moved to Backlog',
  continue: 'Continuation requested',
  cancel: 'Request withdrawn',
  answer: 'Answered',
  recover: 'Claim ended',
  convert_review: 'Converted to review',
  convert_continuation: 'Converted to continuation'
};

/** Sentence fragment announced after the server confirms a decision. */
export const decisionOutcomes: Record<ReviewAction, string> = {
  accept: 'accepted and completed',
  changes: 'blocked with your feedback',
  ready: 'returned to Ready',
  backlog: 'moved to Backlog',
  continue: 'handed to another worker',
  cancel: 'request withdrawn',
  answer: 'answer sent',
  recover: 'claim ended',
  convert_review: 'converted to review',
  convert_continuation: 'converted to continuation'
};

/** "Accepted by Riley" — recorded decisions always name the person. */
export function decisionSummary(decision: NonNullable<WorkStatus['last_decision']>): string {
  return `${decisionLabels[decision.action] || decision.action.replaceAll('_', ' ')} by ${decision.actor_name || 'a former member'}`;
}

/** Whether the decision panel has anything to show for this person. */
export function hasDecisionPanel(task: Pick<Task, 'work_status'> | null | undefined): boolean {
  const status = workStatusFor(task);
  return Boolean(status && (status.request || status.last_decision || permittedReviewActions(status).length));
}

/**
 * Additional facts worth showing beside the primary reason. An open request
 * supersedes the "held handoff" fact: the claim was released on submission.
 */
export function secondaryFacts(status: WorkStatus): string[] {
  return status.facts.filter((fact) => fact !== status.reason && !(fact === 'legacy_handoff' && status.request));
}
