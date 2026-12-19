/** Server-derived answer to "who acts next" for one task. */
export type WorkReason =
  | 'review' | 'waiting' | 'continuation' | 'blocked' | 'quiet' | 'expired' | 'unclaimed'
  | 'legacy_handoff' | 'working' | 'verifying' | 'assigned' | 'completed' | 'idle';

export type WorkRequestKind = 'review' | 'waiting' | 'continuation';

/** Decisions a person may record. The server lists the permitted subset. */
export type ReviewAction =
  | 'accept' | 'changes' | 'ready' | 'backlog' | 'continue' | 'cancel' | 'answer'
  | 'recover' | 'convert_review' | 'convert_continuation';

export interface WorkRequest {
  id: string;
  kind: WorkRequestKind;
  originator_id: string;
  reviewer_id?: string;
  summary: string;
  next_action: string;
  finish_condition: string;
  history_id: string;
  created_at: string;
  submitted_version: number;
  recipient_count: number;
}

export interface WorkDecision {
  request_id?: string;
  action: string;
  actor_id: string;
  actor_name: string;
  at: string;
  reason: string;
}

export interface WorkStatus {
  reason: WorkReason | string;
  facts: string[];
  server_time: string;
  deadline?: string;
  responsible_actor_id?: string;
  /** A hint only. The server rechecks every decision under its write lock. */
  actions: string[];
  claim_generation?: string;
  request?: WorkRequest;
  last_decision?: WorkDecision;
}

/** Body of POST /tasks/{task}/review. Recovery and conversion omit request_id. */
export interface ReviewInput {
  request_id?: string;
  action: ReviewAction;
  reason?: string;
  claim_generation?: string;
  resolution?: string;
  resolution_notes?: string;
}
