// Real local-auth people and a real agent token for the review journeys.
// Failure inventory: test/e2e/REVIEW_UI_FAILURES.md. Sessions, fences and
// bearer values stay in memory and are registered for the evidence scrub.
import { randomUUID } from 'node:crypto';
import { expect, request as playwrightRequest, type APIRequestContext, type Browser, type BrowserContext, type Page, type TestInfo } from '@playwright/test';
import {
  attachCapture, baseURL, createMemberViaApi, createProject, mutationHeaders, origin, owner, registerSecret, runId,
  signedInContext, syntheticPassword
} from './membershipFixture';

export type WorkStatus = {
  reason: string;
  facts: string[];
  actions: string[];
  claim_generation?: string;
  request?: { id: string; kind: string; reviewer_id?: string; submitted_version: number; recipient_count: number };
  last_decision?: { request_id?: string; action: string; actor_id: string; actor_name: string; reason: string };
};
export type Task = {
  id: string; key: string; title: string; version: number; column_id: string; kind?: string;
  completed_at?: string; claimed_by?: unknown; work_status?: WorkStatus;
};
export type Person = { id: string; name: string; email: string; password: string; context: BrowserContext };
type Agent = { api: APIRequestContext; session: string; fence: string };
export type World = {
  owner: BrowserContext;
  project: { id: string; key: string; name: string; slug: string };
  columns: Record<string, string>;
  reviewer: Person;
  second: Person;
  agentId: string;
  agentToken: string;
};

const json = async <T>(response: Awaited<ReturnType<APIRequestContext['get']>>, what: string): Promise<T> => {
  expect(response.ok(), `${what} returned HTTP ${response.status()}`).toBeTruthy();
  return await response.json() as T;
};
const write = (version?: number) => ({
  ...mutationHeaders(), 'Idempotency-Key': randomUUID(), ...(version === undefined ? {} : { 'If-Match': `"v${version}"` })
});

async function member(browser: Browser, world: Pick<World, 'owner' | 'project'>, label: string): Promise<Person> {
  const id = runId();
  const password = syntheticPassword(`${label}-${id}`);
  const input = { name: `${label} ${id}`, email: `${label.toLowerCase()}.${id}@example.test`, password, project_ids: [world.project.id] };
  const created = await createMemberViaApi(world.owner, input);
  const context = await signedInContext(browser, input.email, password);
  // Work requests alert the named reviewer, the assignee and watchers. Each
  // member follows the project the way a person would from the bell.
  const watching = await context.request.post('/api/v1/watches', { headers: write(), data: { project_id: world.project.id } });
  expect(watching.ok(), `member watches the project (HTTP ${watching.status()})`).toBeTruthy();
  return { id: created.id, name: input.name, email: input.email, password, context };
}

/** One project, two independently signed-in members and one agent credential. */
export async function createWorld(browser: Browser): Promise<World> {
  const ownerContext = await signedInContext(browser, owner.email, owner.password);
  const created = await createProject(ownerContext, 'Review');
  const project = await json<World['project']>(await ownerContext.request.get(`/api/v1/projects/${created.id}`), 'read project');
  const listed = await json<{ data: Array<{ id: string; semantic_state: string }> }>(
    await ownerContext.request.get(`/api/v1/projects/${project.id}/columns?limit=20`), 'list columns');
  const columns = Object.fromEntries(listed.data.map((column) => [column.semantic_state, column.id]));
  const base = { owner: ownerContext, project };
  const agent = await json<{ id: string }>(await ownerContext.request.post('/api/v1/agents', {
    headers: write(), data: { name: `Synthetic worker ${runId()}`, project_ids: [project.id] }
  }), 'create agent');
  const issued = await json<{ token: string }>(await ownerContext.request.post(`/api/v1/agents/${agent.id}/tokens`, {
    headers: mutationHeaders(),
    data: { name: 'Synthetic review journey', scopes: ['tasks:read', 'tasks:write', 'tasks:claim', 'projects:read'], project_ids: [project.id] }
  }), 'issue agent token');
  registerSecret(issued.token);
  return {
    ...base, columns, agentId: agent.id, agentToken: issued.token,
    reviewer: await member(browser, base, 'Reviewer'), second: await member(browser, base, 'Second')
  };
}

/** Admit a fresh worker session. The caller discards it to simulate a stopped worker. */
export async function admit(world: World, title: string, fields: Record<string, unknown> = {}): Promise<{ agent: Agent; task: Task }> {
  const api = await playwrightRequest.newContext({ baseURL, extraHTTPHeaders: { Authorization: `Bearer ${world.agentToken}` } });
  const session = randomUUID();
  registerSecret(session);
  const admission = await json<{ data: { fence: string; task: Task } }>(await api.post(
    `/api/v1/projects/${world.project.key}/agent-work/admit`, {
      headers: { Origin: origin, 'Content-Type': 'application/json', 'Idempotency-Key': randomUUID() },
      data: { session_id: session, ...(title ? { title } : {}), next_action: 'Run the synthetic checks', finish_condition: 'All synthetic checks pass', ...fields }
    }), 'agent admission');
  registerSecret(admission.data.fence);
  return { agent: { api, session, fence: admission.data.fence }, task: admission.data.task };
}

async function agentPost(agent: Agent, task: Task, action: string, data: Record<string, unknown>): Promise<Task> {
  return json<Task>(await agent.api.post(`/api/v1/tasks/${task.id}/${action}`, {
    headers: {
      Origin: origin, 'Content-Type': 'application/json', 'Idempotency-Key': randomUUID(), 'If-Match': `"v${task.version}"`,
      'X-Helm-Agent-Session': agent.session, 'X-Helm-Agent-Fence': agent.fence
    },
    data
  }), `agent ${action}`);
}

const work = (state: string, summary: string) => ({
  operation_id: randomUUID(), state, phase: 'Synthetic delivery', summary,
  next_action: 'Read the synthetic evidence', checkpoint_refs: ['docs/synthetic-evidence.md'], checkpoint_completed: 1, checkpoint_total: 1
});

export const progress = (agent: Agent, task: Task, state: string, summary: string) => agentPost(agent, task, 'progress', work(state, summary));

/** Atomic submission. The worker is disposed afterwards: nobody is running. */
export async function submit(
  world: World, title: string, intent: 'review' | 'continuation' = 'review', fields: Record<string, unknown> = {},
  handoff: Record<string, unknown> = {}
): Promise<Task> {
  const { agent, task } = await admit(world, title, fields);
  const worked = await progress(agent, task, 'working', `Implemented ${title || task.key}`);
  const submitted = await agentPost(agent, worked, 'handoff', {
    ...work('handoff', `Finished ${title || task.key}. Evidence is attached.`), intent, finish_condition: 'All synthetic checks pass', ...handoff
  });
  await agent.api.dispose();
  return submitted;
}

export async function readTask(context: BrowserContext, id: string): Promise<Task> {
  return json<Task>(await context.request.get(`/api/v1/tasks/${id}`), 'read task');
}

export async function ownerPost(world: World, path: string, data: unknown, version?: number) {
  return world.owner.request.post(`/api/v1${path}`, { headers: write(version), data });
}

export async function ownerPatch(world: World, path: string, data: unknown, version?: number) {
  return world.owner.request.patch(`/api/v1${path}`, { headers: write(version), data });
}

export async function inbox(context: BrowserContext, type = 'work.requested'): Promise<Array<{ id: string; event_type: string; task_id?: string; payload: { request_id?: string } }>> {
  const body = await json<{ data: Array<{ id: string; event_type: string; task_id?: string; payload: { request_id?: string } }> }>(
    await context.request.get('/api/v1/notifications?limit=100'), 'read inbox');
  return body.data.filter((item) => item.event_type === type);
}

/** State summary only: codes, counts and versions. Never titles, text or ids of people. */
export function shape(task: Task) {
  return {
    version: task.version, completed: Boolean(task.completed_at), claimed: Boolean(task.claimed_by), column: task.column_id,
    reason: task.work_status?.reason, facts: task.work_status?.facts, actions: task.work_status?.actions,
    request_kind: task.work_status?.request?.kind, recipients: task.work_status?.request?.recipient_count,
    last_decision: task.work_status?.last_decision?.action
  };
}

export async function captureTransition(info: TestInfo, name: string, before: Task, after: Task): Promise<void> {
  await attachCapture(info, `${name}.json`, { before: shape(before), after: shape(after) });
}

/** Open the deep link a bell item uses and return the expanded queue row. */
export async function openReview(page: Page, task: Task) {
  await page.goto(`/my-work?review=${task.id}`);
  const row = page.locator(`[data-review-task="${task.id}"]`);
  await expect(row.getByRole('region', { name: `Decision for ${task.key}` })).toBeVisible();
  return row;
}

export const decision = (page: Page, task: Task) => page.getByRole('region', { name: `Decision for ${task.key}` });
