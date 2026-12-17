import type { AgentWork, AgentWorkState, Task } from './types';

/** Runtime agent-work payloads are intentionally read defensively. */
export type AgentWorkLike = Partial<AgentWork> & { updated_at?: string };

/** Filters exposed by the board and cross-project live-work views. */
export type AgentWorkFilter = 'all' | 'action-needed' | AgentWorkState | 'stale' | 'missing';

export type AgentWorkDisplayStatus = AgentWorkState | 'stale' | 'missing' | 'completed';
export type LiveWorkGroup = 'stale' | 'waiting' | 'handoff' | 'verifying' | 'working' | 'missing';
export type AgentWorkBucket = LiveWorkGroup | 'completed';

export interface AgentWorkStatusCounts {
  actionNeeded: number;
  working: number;
  waiting: number;
  verifying: number;
  stale: number;
  handoff: number;
  missing: number;
}

type TimeValue = Date | number | string;
type AgentWorkSource = AgentWork | AgentWorkLike | Task | null | undefined;

const AGENT_WORK_STALE_AFTER_MS = 15 * 60 * 1000;

/** Completion is deliberately independent from agent_work. A task may retain
 * its last published work snapshot after completion so reopening can restore
 * that context, while all live-work presentation stays suppressed meanwhile.
 */
export function isTaskCompleted(task: Pick<Task, 'completed_at'> | null | undefined, semanticState = ''): boolean {
  return Boolean(task?.completed_at) || semanticState === 'completed';
}

/** Return the last published agent snapshot without mutating or clearing it. */
export function agentWorkForTask(task: Pick<Task, 'agent_work'> | null | undefined): AgentWorkLike | null {
  const candidate = task?.agent_work;
  return candidate && typeof candidate === 'object' ? candidate as AgentWorkLike : null;
}

function taskSource(value: AgentWorkSource): Task | null {
  if (!value || typeof value !== 'object') return null;
  // `completed_at` is optional in older task payloads, so project/column IDs
  // provide a second runtime discriminator for tasks that omit it.
  if ('completed_at' in value || ('project_id' in value && 'column_id' in value)) return value as Task;
  return null;
}

function sourceIsCompleted(value: AgentWorkSource): boolean {
  return isTaskCompleted(taskSource(value));
}

function milliseconds(value: TimeValue | undefined | null): number | null {
  if (value instanceof Date) {
    const timestamp = value.getTime();
    return Number.isFinite(timestamp) ? timestamp : null;
  }
  if (typeof value === 'number') return Number.isFinite(value) ? value : null;
  if (typeof value !== 'string' || !value.trim()) return null;
  const timestamp = Date.parse(value);
  return Number.isFinite(timestamp) ? timestamp : null;
}

function workValue(value: AgentWorkSource): AgentWorkLike | null {
  if (!value) return null;
  if (typeof value !== 'object') return null;
  // Tasks can omit `agent_work` when no pulse has ever been published. Do not
  // mistake the task object itself for a partial work snapshot in that case.
  if ('agent_work' in value || ('project_id' in value && 'column_id' in value)) {
    const candidate = 'agent_work' in value ? (value as { agent_work?: unknown }).agent_work : null;
    return candidate && typeof candidate === 'object' ? candidate as AgentWorkLike : null;
  }
  return value as AgentWorkLike;
}

function workUpdatedAt(value: AgentWorkSource): string | undefined {
  const work = workValue(value);
  return work?.updated_at;
}

function hasStaleWork(value: AgentWorkSource, now?: TimeValue): boolean {
  if (sourceIsCompleted(value)) return false;
  const work = workValue(value);
  if (!work) return false;
  // The API's flag is useful when a response was produced on the server
  // shortly before it reached the browser. Recompute as well so a response
  // can become stale while it remains mounted.
  return work.stale === true || isAgentWorkStale(work.updated_at, now);
}

/**
 * Return whether an agent update is at least fifteen minutes old.
 *
 * Invalid timestamps are treated as unknown (and therefore not stale) rather
 * than allowing NaN to leak into sorting or status decisions. `now` accepts a
 * Date, epoch milliseconds, or an ISO timestamp so callers can test the exact
 * boundary without changing the process clock.
 */
export function isAgentWorkStale(value: AgentWorkSource | string, now: TimeValue = Date.now()): boolean {
  if (typeof value !== 'string' && sourceIsCompleted(value)) return false;
  const updatedAt = typeof value === 'string' ? value : workUpdatedAt(value);
  const updated = milliseconds(updatedAt);
  const current = milliseconds(now);
  if (updated === null || current === null) return false;
  return current - updated >= AGENT_WORK_STALE_AFTER_MS;
}

/** Descriptive alias for callers that prefer the computation wording. */
export const computeAgentWorkStale = isAgentWorkStale;

/** Backwards-friendly alias for callers that read the predicate as a noun. */
export const agentWorkIsStale = isAgentWorkStale;

/**
 * Classify the compact status shown for a task's agent work.
 *
 * Waiting is intentionally preserved even after its update goes stale: the
 * waiting state tells a human why work needs attention, while the separate
 * action-needed helper supplies the attention signal.
 */
export function displayAgentWorkStatus(value: AgentWorkSource, now: TimeValue = Date.now()): AgentWorkDisplayStatus {
  if (sourceIsCompleted(value)) return 'completed';
  const work = workValue(value);
  if (!work) return 'missing';
  if (work.state === 'waiting') return 'waiting';
  if (hasStaleWork(value, now)) return 'stale';
  if (work.state === 'working' || work.state === 'verifying' || work.state === 'handoff') return work.state;
  // Runtime JSON can be malformed even though the TypeScript contract is
  // narrow. Unknown states are safer to surface as stale than as fresh work.
  return 'stale';
}

export const classifyAgentWorkStatus = displayAgentWorkStatus;
export const classifyDisplayedAgentWork = displayAgentWorkStatus;
export const classifyAgentWork = displayAgentWorkStatus;
export const agentWorkDisplayStatus = displayAgentWorkStatus;

/** Return whether a human should inspect or respond to the published work. */
export function agentWorkActionNeeded(
  value: AgentWorkSource,
  now: TimeValue = Date.now(),
  semanticState = ''
): boolean {
  if (sourceIsCompleted(value) || semanticState === 'completed') return false;
  const work = workValue(value);
  if (!work) {
    const task = taskSource(value);
    return Boolean(task?.claimed_by && ['active', 'blocked'].includes(semanticState));
  }
  return work.action_needed === true || hasStaleWork(value, now) || work.state === 'waiting' || work.state === 'handoff';
}

export const isAgentWorkActionNeeded = agentWorkActionNeeded;
export const actionNeededForAgentWork = agentWorkActionNeeded;
export const agentWorkNeedsAction = agentWorkActionNeeded;

function count(value: unknown): number | null {
  return typeof value === 'number' && Number.isInteger(value) && Number.isFinite(value) && value >= 0 ? value : null;
}

/**
 * Format checkpoint progress for a compact badge. Explicit server counts win;
 * when only refs are available their count is the total. Invalid or partial
 * counts produce an empty label instead of inventing progress.
 */
export function agentWorkProgressLabel(value: AgentWorkSource): string {
  if (sourceIsCompleted(value)) return '';
  const work = workValue(value);
  if (!work) return '';
  const completed = count(work.checkpoint_completed);
  const explicitTotal = count(work.checkpoint_total);
  const refs = Array.isArray(work.checkpoint_refs)
    ? work.checkpoint_refs.filter((reference): reference is string => typeof reference === 'string')
    : [];
  const total = explicitTotal ?? (refs.length ? refs.length : null);
  if (completed !== null && total !== null && completed <= total) return `${completed}/${total}`;
  return '';
}

export const progressLabelForAgentWork = agentWorkProgressLabel;
export const agentWorkProgress = agentWorkProgressLabel;
export const progressLabel = agentWorkProgressLabel;

/** Determine the sort bucket used by the live-work view. */
export function liveWorkGroup(value: AgentWorkSource, now: TimeValue = Date.now()): LiveWorkGroup {
  if (sourceIsCompleted(value)) return 'missing';
  const work = workValue(value);
  if (!work) return 'missing';
  if (work.state === 'waiting') return 'waiting';
  if (hasStaleWork(value, now)) return 'stale';
  if (work.state === 'handoff') return 'handoff';
  if (work.state === 'verifying') return 'verifying';
  if (work.state === 'working') return 'working';
  return 'stale';
}

/** Return the live-work bucket, with completion kept distinct from missing. */
export function agentWorkBucket(value: AgentWorkSource, now: TimeValue = Date.now()): AgentWorkBucket {
  if (sourceIsCompleted(value)) return 'completed';
  const work = workValue(value);
  if (!work) return 'missing';
  // All shows each task once. Filters and counts use independent state and freshness.
  if (hasStaleWork(value, now)) return 'stale';
  if (work.state === 'waiting') return 'waiting';
  if (work.state === 'handoff') return 'handoff';
  if (work.state === 'verifying') return 'verifying';
  if (work.state === 'working') return 'working';
  return 'stale';
}

/** The compact status helpers use the same task-aware work snapshot. */
export function agentWorkState(value: AgentWorkSource): string {
  return workValue(value)?.state || '';
}

export function agentWorkUpdatedAt(value: AgentWorkSource): string {
  return workValue(value)?.updated_at || '';
}

/** A missing pulse is actionable only for unfinished claimed/active work. */
export function isMissingAgentWorkCandidate(task: Task, semanticState = ''): boolean {
  if (isTaskCompleted(task, semanticState)) return false;
  return !agentWorkForTask(task) && Boolean(
    task.claimed_by || ['active', 'blocked'].includes(semanticState)
  );
}

/** Whether the board/drawer should mount any compact agent-work indicator. */
export function shouldShowAgentPulse(task: Task, semanticState = ''): boolean {
  if (isTaskCompleted(task, semanticState)) return false;
  return Boolean(agentWorkForTask(task) || isMissingAgentWorkCandidate(task, semanticState));
}

/** Completed tasks remain visible in the `all` view but never match a live
 * agent-work bucket, including missing/action-needed candidates. */
export function matchesAgentWorkFilter(
  task: Task,
  filter: AgentWorkFilter,
  now: TimeValue = Date.now(),
  semanticState = ''
): boolean {
  if (filter === 'all') return true;
  if (isTaskCompleted(task, semanticState)) return false;
  if (filter === 'action-needed') return agentWorkActionNeeded(task, now, semanticState);
  if (filter === 'missing') return isMissingAgentWorkCandidate(task, semanticState);
  return filter === 'stale' ? hasStaleWork(task, now) : workValue(task)?.state === filter;
}

/** Count only unfinished tasks so retained completed snapshots stay inert. */
export function agentWorkStatusCounts(
  tasks: Task[],
  now: TimeValue = Date.now(),
  semanticStateForTask: (task: Task) => string = () => ''
): AgentWorkStatusCounts {
  const unfinished = tasks.filter((task) => !isTaskCompleted(task, semanticStateForTask(task)));
  return {
    actionNeeded: unfinished.filter((task) => agentWorkActionNeeded(task, now, semanticStateForTask(task))).length,
    working: unfinished.filter((task) => workValue(task)?.state === 'working').length,
    waiting: unfinished.filter((task) => workValue(task)?.state === 'waiting').length,
    verifying: unfinished.filter((task) => workValue(task)?.state === 'verifying').length,
    stale: unfinished.filter((task) => agentWorkBucket(task, now) === 'stale').length,
    handoff: unfinished.filter((task) => workValue(task)?.state === 'handoff').length,
    missing: unfinished.filter((task) => isMissingAgentWorkCandidate(task, semanticStateForTask(task))).length
  };
}

const liveWorkRank: Record<LiveWorkGroup, number> = {
  stale: 0,
  waiting: 0,
  handoff: 0,
  verifying: 1,
  working: 2,
  missing: 3
};

function liveWorkTimestamp(task: Task): number | null {
  return milliseconds(task.agent_work?.updated_at) ?? milliseconds(task.updated_at);
}

/**
 * Sort live work by attention bucket and, within a bucket, newest update.
 * Input order is retained for equal/unknown timestamps to keep rendering
 * stable across refreshes.
 */
export function sortLiveWork(tasks: Task[], now: TimeValue = Date.now()): Task[] {
  return tasks
    .filter((task) => !isTaskCompleted(task))
    .map((task, index) => ({ task, index, group: liveWorkGroup(task, now), updated: liveWorkTimestamp(task) }))
    .sort((a, b) => {
      const groupDelta = liveWorkRank[a.group] - liveWorkRank[b.group];
      if (groupDelta) return groupDelta;
      if (a.updated !== null && b.updated !== null && a.updated !== b.updated) return b.updated - a.updated;
      if (a.updated !== null && b.updated === null) return -1;
      if (a.updated === null && b.updated !== null) return 1;
      return a.index - b.index;
    })
    .map(({ task }) => task);
}

export const sortAgentWork = sortLiveWork;
export const sortLiveWorkTasks = sortLiveWork;

export interface RoadmapLiveWorkCounts {
  working: number;
  needsYou: number;
  stale: number;
}

/**
 * Count the compact status buckets used by the Roadmap follow-along panel.
 * The API's live view already excludes completed tasks, but retaining the
 * completion guard keeps this helper safe with cached or fixture data.
 */
export function roadmapLiveWorkCounts(
  tasks: Task[],
  now: TimeValue = Date.now(),
  semanticStateForTask: (task: Task) => string = () => ''
): RoadmapLiveWorkCounts {
  const unfinished = tasks.filter((task) => !isTaskCompleted(task, semanticStateForTask(task)));
  return {
    working: unfinished.filter((task) => agentWorkBucket(task, now) === 'working').length,
    needsYou: unfinished.filter((task) => agentWorkActionNeeded(task, now, semanticStateForTask(task))).length,
    stale: unfinished.filter((task) => agentWorkBucket(task, now) === 'stale').length
  };
}

/**
 * Prioritize attention items ahead of ordinary working updates and use the
 * agent check-in timestamp as the stable secondary ordering. Unknown dates
 * retain their original order so a refresh cannot make rows jump randomly.
 */
export function sortRoadmapLiveWork(
  tasks: Task[],
  now: TimeValue = Date.now(),
  semanticStateForTask: (task: Task) => string = () => ''
): Task[] {
  return tasks
    .filter((task) => !isTaskCompleted(task, semanticStateForTask(task)))
    .map((task, index) => ({
      task,
      index,
      needsYou: agentWorkActionNeeded(task, now, semanticStateForTask(task)),
      updated: liveWorkTimestamp(task)
    }))
    .sort((a, b) => {
      if (a.needsYou !== b.needsYou) return a.needsYou ? -1 : 1;
      if (a.updated !== null && b.updated !== null && a.updated !== b.updated) return b.updated - a.updated;
      if (a.updated !== null && b.updated === null) return -1;
      if (a.updated === null && b.updated !== null) return 1;
      return a.index - b.index;
    })
    .map(({ task }) => task);
}

/**
 * Group live work while retaining the same display order as `sortLiveWork`.
 * Empty groups are included so a caller can render predictable sections.
 */
export function groupLiveWork(tasks: Task[], now: TimeValue = Date.now()): Record<LiveWorkGroup, Task[]> {
  const groups: Record<LiveWorkGroup, Task[]> = {
    stale: [],
    waiting: [],
    handoff: [],
    verifying: [],
    working: [],
    missing: []
  };
  sortLiveWork(tasks, now).forEach((task) => groups[liveWorkGroup(task, now)].push(task));
  return groups;
}

export const groupAgentWork = groupLiveWork;
