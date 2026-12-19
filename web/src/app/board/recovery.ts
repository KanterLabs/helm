import { api } from '../../lib/api';
import type { Task } from '../../lib/types';
import { activeTaskOwner, claimIsActive } from '../taskQueries';

export function recoveryCard(task: Task) {
  const at = Date.parse(task.work_status?.server_time || '') || Date.now();
  const live = claimIsActive(task, at);
  const request = task.work_status?.request;
  const owner = activeTaskOwner(task, at);
  const awaiting = request?.kind === 'review' || request?.kind === 'waiting';
  const expired = Boolean(task.claimed_by && !live);
  const unavailable = awaiting ? 'Awaiting a decision'
    : request ? 'Continuation pending'
    : live ? 'Live claim'
    : task.release?.status === 'released' ? 'Completed focus'
    : task.completed_at ? 'Completed' : '';
  const reason = unavailable || (expired ? 'Expired claim' : 'Missing claim');
  return { task, owner, reason, awaiting, expired, movable: !unavailable };
}

export type RecoveryCard = ReturnType<typeof recoveryCard>;

export function recoveryGroups(cards: RecoveryCard[]) {
  const groups = new Map<string, RecoveryCard[]>();
  for (const card of cards) {
    const title = `${card.owner} · ${card.reason}`;
    const group = groups.get(title) ?? [];
    group.push(card);
    groups.set(title, group);
  }
  return Array.from(groups);
}

// Read all Active columns independently of board filters and loaded pages.
// Keep these versions immutable until the person explicitly reloads the list.
export async function loadRecovery(projectId: string) {
  const columns = (await api.listAllColumns(projectId)).data;
  const ready = columns.find((c) => c.semantic_state === 'ready' && !c.archived_at);
  if (!ready) throw new Error('No Ready column is available.');
  const tasks = new Map<string, Task>();
  let cursor: string | undefined;
  do {
    const page = await api.listTasks(projectId, { state: 'active', summary: 'board', sort: 'number', limit: 200, cursor });
    for (const task of page.data) tasks.set(task.id, task);
    cursor = page.next_cursor || undefined;
  } while (cursor);
  const current = await api.getProject(projectId);
  if (current.archived_at || !current.active_task_limit || current.active_task_count !== tasks.size) {
    throw new Error('Active work changed. Reload cards to review the new count.');
  }
  return { ready, limit: current.active_task_limit, cards: Array.from(tasks.values(), recoveryCard) };
}
