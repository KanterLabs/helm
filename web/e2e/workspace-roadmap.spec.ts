import { randomUUID } from 'node:crypto';
import { test, expect, type Page, type TestInfo, type APIRequestContext } from '@playwright/test';
import {
  getJSON,
  postJSON,
  etagForVersion,
  type Project,
  type Task,
  type Collection,
  type Column
} from './support/agentWorkApi';

async function project(request: APIRequestContext) {
  const key = 'WX' + Math.random().toString(36).slice(2, 10).toUpperCase();
  const p = await postJSON<Project>(request, '/api/v1/projects', { key, name: 'Workshop ' + key });
  const columns = (await getJSON<Collection<Column>>(request, '/api/v1/projects/' + p.id + '/columns')).data;
  const task = (title: string, state = 'ready') =>
    postJSON<Task>(request, '/api/v1/projects/' + p.id + '/tasks', {
      title,
      column_id: columns.find((c) => c.semantic_state === state)!.id
    });
  return { p, task, columns };
}
async function capture(page: Page, info: TestInfo, name: string) {
  const path = info.outputPath(name + '.png');
  await page.screenshot({ path });
  await info.attach(name, { path, contentType: 'image/png' });
}
test('a handoff remains discoverable after its check-in goes stale and acceptance persists', async ({
  page,
  request
}, info) => {
  const { p, task } = await project(request);
  let card = await task('Review accessible labels ' + p.key, 'active');
  const update = (path: string, body: unknown) =>
    postJSON<Task>(request, '/api/v1/tasks/' + card.id + '/' + path, body, {
      'Idempotency-Key': randomUUID(),
      'If-Match': etagForVersion(card.version)
    });
  card = await update('claim', { lease_seconds: 3600 });
  card = await update('progress', {
    operation_id: 'phase/' + card.id,
    state: 'handoff',
    phase: 'Keyboard checks',
    summary: 'Verified focus',
    next_action: 'Inspect the keyboard trace',
    checkpoint_refs: ['keyboard.trace'],
    checkpoint_completed: 1,
    checkpoint_total: 1
  });
  await page.clock.setFixedTime(new Date(Date.now() + 20 * 60_000));
  await page.goto('/my-work');
  await page.getByRole('button', { name: 'Agents', exact: true }).click();
  await page.getByRole('button', { name: 'Handoff', exact: true }).click();
  await expect(page.getByText(card.title, { exact: true }).first()).toBeVisible();
  await page.getByRole('button', { name: 'Needs review', exact: true }).click();
  const row = page.locator('[data-review-task="' + card.id + '"]');
  await expect(row).toContainText('Inspect the keyboard trace');
  const review = row.getByRole('button', { name: 'Review ' + card.key, exact: true });
  await review.click();
  await expect(row).toContainText('keyboard.trace');
  await expect(row.getByRole('button', { name: 'Move task', disabled: false })).toHaveCount(0);
  await expect(row.getByRole('button', { name: 'Accept and complete' })).toHaveCount(0);
  await capture(page, info, 'handoff-review');
  await row.getByRole('button', { name: 'Release claim' }).click();
  await expect.poll(async () => (await getJSON<{ claimed_by?: string }>(request, '/api/v1/tasks/' + card.id)).claimed_by).toBeFalsy();
  await review.click();
  await expect(row).not.toContainText('Held handoff');
  await expect(row).toContainText('keyboard.trace');
  await row.getByRole('button', { name: 'Accept and complete' }).click();
  await expect
    .poll(async () => (await getJSON<{ completed_at?: string }>(request, '/api/v1/tasks/' + card.id)).completed_at)
    .toBeTruthy();
  await expect(row).toHaveCount(0);
  await capture(page, info, 'review-complete');
});
test('phone capture, scoped assignment, checklist templates and persistent list layout', async ({
  page,
  request
}, info) => {
  const { p } = await project(request);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/p/' + p.slug);
  await page.getByRole('button', { name: 'New task', exact: true }).first().click();
  const modal = page.getByRole('dialog', { name: 'Create a task' });
  await modal.getByLabel('Task title').fill('Launch docs ' + p.key);
  await modal.getByLabel('Task template').selectOption('feature');
  await expect(modal.getByLabel('Description', { exact: false }).first()).toHaveValue(/Acceptance criteria/);
  await modal.getByRole('combobox', { name: 'Assignee', exact: true }).fill('Development');
  await modal.getByRole('option', { name: /Development user/ }).click();
  await modal.getByRole('button', { name: 'Create task', exact: true }).click();
  await expect(modal).toHaveCount(0);
  await page.getByRole('button', { name: 'List view' }).click();
  await page.reload();
  const list = page.getByRole('region', { name: 'Task list' });
  await expect(list).toContainText('Launch docs ' + p.key);
  await expect(list).toContainText('Development user');
  await capture(page, info, 'mobile-list');
  await list.getByText('Launch docs ' + p.key, { exact: true }).click();
  await expect(
    page.getByRole('checkbox', { name: 'Complete checklist item: Check the acceptance criteria' })
  ).toBeVisible();
  const save = (await page.locator('.drawer-save-bar').boundingBox())!;
  const scroller = (await page.locator('[data-drawer-scroll]').boundingBox())!;
  expect(save.y).toBeGreaterThanOrEqual(scroller.y + scroller.height - 1);
  await capture(page, info, 'mobile-drawer');
});
test('a dependency appears in progress and completing it refreshes the graph', async ({ page, request }, info) => {
  const { p, task } = await project(request);
  const first = await task('Prepare fixtures ' + p.key);
  const second = await task('Run checks ' + p.key);
  await postJSON(
    request,
    '/api/v1/tasks/' + second.id + '/dependencies',
    { prerequisite: first.id },
    { 'Idempotency-Key': randomUUID(), 'If-Match': etagForVersion(second.version) }
  );
  await page.goto('/p/' + p.slug + '/roadmap');
  await page.getByRole('button', { name: 'Dependencies', exact: true }).click();
  const graph = page.getByRole('region', { name: 'Dependency map' });
  await expect(graph).toContainText(first.title);
  await expect(graph).toContainText(second.title);
  await capture(page, info, 'dependency-map');
  const latest = await getJSON<Task>(request, '/api/v1/tasks/' + first.id);
  await postJSON(
    request,
    '/api/v1/tasks/' + first.id + '/complete',
    {},
    { 'Idempotency-Key': randomUUID(), 'If-Match': etagForVersion(latest.version) }
  );
  await expect(graph).not.toContainText(first.title, { timeout: 25000 });
  await capture(page, info, 'dependencies-cleared');
});
test('unified intake, project health, recap and agent history are reachable', async ({ page, request }, info) => {
  const { p, task } = await project(request);
  await task('Unowned verification ' + p.key, 'active');
  await page.goto('/p/' + p.slug);
  await page.getByRole('button', { name: 'Intake', exact: true }).first().click();
  await expect(page.getByRole('heading', { name: 'Intake', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'All incoming', exact: true }).click();
  await capture(page, info, 'intake');
  await page.getByRole('button', { name: 'Progress', exact: true }).first().click();
  await expect(page.getByRole('heading', { name: 'Project health' })).toBeVisible();
  await page.getByRole('button', { name: 'Agent history', exact: true }).click();
  const history = page.getByRole('region', { name: 'Agent history' });
  await expect(
    history.getByRole('table').or(history.getByText('No agent activity in the last 30 days.'))
  ).toBeVisible();
  await capture(page, info, 'agent-history');
  await page.getByRole('button', { name: 'Work', exact: true }).first().click();
  await page.getByRole('button', { name: 'Since you were away', exact: true }).click();
  await expect(page.getByText('Unowned verification ' + p.key, { exact: true }).first()).toBeVisible();
  await capture(page, info, 'recap');
});

test('the palette can assign, move, filter and complete with explicit actions', async ({
  page,
  request
}, info) => {
  const { p, task, columns } = await project(request);
  const card = await task('Confirm shortcut ' + p.key);
  await page.goto('/p/' + p.slug);
  await expect(page.getByRole('heading', { name: p.name, exact: true })).toBeVisible();
  const dialog = page.getByRole('dialog', { name: 'Search Helm' });
  async function actions() {
    await page.keyboard.press('Control+k');
    const input = dialog.getByRole('combobox').first();
    await input.fill(card.key);
    await expect(dialog.getByRole('option', { name: new RegExp(card.title) })).toHaveAttribute(
      'aria-selected',
      'true'
    );
    await input.press('Control+Enter');
    await expect(dialog.getByRole('button', { name: 'Complete task', exact: true })).toBeVisible();
  }
  await actions();
  const assignee = dialog.getByRole('combobox', { name: 'Assignee' });
  await assignee.fill('Development');
  await assignee.press('ArrowDown');
  await expect(dialog.getByRole('option', { name: /Development user/ })).toBeVisible();
  await assignee.press('Enter');
  await dialog.getByRole('button', { name: 'Assign', exact: true }).click();
  await expect(dialog).toBeHidden();
  const latest = () =>
    getJSON<Task & { assignee_name?: string; completed_at?: string }>(request, '/api/v1/tasks/' + card.id);
  await expect.poll(async () => (await latest()).assignee_name).toBe('Development user');
  await actions();
  const backlog = columns.find((c) => c.semantic_state === 'backlog')!;
  await dialog.getByRole('combobox', { name: 'Move to', exact: true }).selectOption(backlog.id);
  await capture(page, info, 'palette-actions');
  await dialog.getByRole('button', { name: 'Move task' }).click();
  await expect.poll(async () => (await latest()).column_id).toBe(backlog.id);
  await page.keyboard.press('Control+k');
  await dialog.getByRole('combobox').first().fill('Filter handoffs');
  await dialog.getByRole('option', { name: /Filter handoffs/ }).click();
  await expect(page.locator('.board-filter-chips')).toContainText(/handoff/i);
  await actions();
  await dialog.getByRole('button', { name: 'Complete task', exact: true }).click();
  await expect.poll(async () => (await latest()).completed_at).toBeTruthy();
  await expect(dialog).toBeHidden();
  await capture(page, info, 'palette-completed');
});

test('review returns unclaimed work with feedback and exposes the released slot', async ({
  page,
  request
}, info) => {
  const { p, task, columns } = await project(request);
  const card = await task('Decision needed ' + p.key, 'active');
  await page.goto('/my-work');
  await page.getByRole('button', { name: 'Needs review', exact: true }).click();
  await page.getByRole('combobox', { name: 'Review project' }).selectOption(p.id);
  const row = page.locator('[data-review-task="' + card.id + '"]');
  await expect(row).toContainText('Unclaimed');
  await row.getByRole('button', { name: 'Review ' + card.key, exact: true }).click();
  await row.getByText('Request changes', { exact: true }).click();
  const submit = row.getByRole('button', { name: 'Block and send feedback' });
  await expect(submit).toBeDisabled();
  await row.getByLabel('What needs to change?').fill('Include a keyboard trace.');
  await submit.click();
  await expect
    .poll(async () => (await getJSON<Task>(request, '/api/v1/tasks/' + card.id)).column_id)
    .toBe(columns.find((c) => c.semantic_state === 'blocked')!.id);
  const comments = await getJSON<Collection<{ body: string }>>(request, '/api/v1/tasks/' + card.id + '/comments');
  expect(comments.data.some((item) => item.body.includes('Include a keyboard trace.'))).toBeTruthy();
  await expect(row).toContainText('Blocked');
  await capture(page, info, 'review-returned');
  await row.getByRole('button', { name: 'Review ' + card.key, exact: true }).click();
  const ready = columns.find((c) => c.semantic_state === 'ready')!;
  await row.getByRole('combobox', { name: 'Move to' }).selectOption(ready.id);
  const move = page.waitForResponse(
    (r) => r.url().endsWith('/tasks/' + card.id + '/move') && r.request().method() === 'POST'
  );
  await row.getByRole('button', { name: 'Move task' }).click();
  expect((await move).ok()).toBe(true);
  await expect(row).toHaveCount(0);
  expect((await getJSON<Task>(request, '/api/v1/tasks/' + card.id)).column_id).toBe(ready.id);
  await capture(page, info, 'review-ready');
});

test('compact board reads preserve full detail on edit and keep loaded cards during a check-in', async ({
  page,
  request
}, info) => {
  const { p, columns } = await project(request);
  const ready = columns.find((c) => c.semantic_state === 'ready')!;
  const description = 'Long fixture for the task drawer. '.repeat(80) + 'Do not truncate this sentence.';
  const task = await postJSON<Task>(
    request,
    '/api/v1/projects/' + p.id + '/tasks',
    {
      title: 'Load full detail ' + p.key,
      description,
      column_id: ready.id,
      initial_checklist: ['Inspect the last line']
    },
    { 'Idempotency-Key': randomUUID() }
  );
  const getCards = () =>
    getJSON<
      Collection<
        Task & {
          board_summary: boolean;
          description: string;
          checklist: unknown[];
          checklist_summary: { total: number };
        }
      >
    >(request, '/api/v1/projects/' + p.id + '/tasks?summary=board&column=' + ready.id);
  const compact = (await getCards()).data[0];
  expect(compact.board_summary).toBe(true);
  expect(compact.description.length).toBeLessThan(200);
  expect(compact.checklist).toHaveLength(0);
  expect(compact.checklist_summary.total).toBe(1);
  await page.goto('/p/' + p.slug);
  await page.locator('[data-task-trigger="' + task.id + '"]').click();
  const drawer = page.locator('.task-drawer');
  await expect(drawer.getByLabel('Description', { exact: true })).toHaveValue(description);
  await drawer.getByLabel('Task title').fill('Unsaved title');
  await postJSON(
    request,
    '/api/v1/tasks/' + task.id + '/comments',
    { body: 'Visible after streaming.' },
    { 'Idempotency-Key': randomUUID() }
  );
  await expect(page.locator('.task-card .comment-count').first()).toContainText('1');
  await expect(drawer.getByLabel('Task title')).toHaveValue('Unsaved title');
  await expect(drawer.getByLabel('Description', { exact: true })).toHaveValue(description);
  await capture(page, info, 'draft-protected');
  await info.attach('compact-read.json', {
    body: JSON.stringify({
      descriptionLength: description.length,
      previewLength: compact.description.length,
      checklist: compact.checklist_summary.total
    }),
    contentType: 'application/json'
  });
});

test('reads recover after a detail outage and a disconnected event stream', async ({ page, request }, info) => {
  const { p, task } = await project(request);
  const card = await task('Recover details ' + p.key);
  await page.addInitScript(() => {
    // Exercise the production fallback with a shorter interval.
    Object.defineProperty(window, 'EventSource', { value: undefined });
    const interval = window.setInterval.bind(window);
    window.setInterval = ((handler: TimerHandler, delay?: number, ...args: any[]) =>
      interval(handler, delay === 15000 ? 750 : delay, ...args)) as typeof window.setInterval;
  });
  await page.goto('/p/' + p.slug);
  const trigger = page.locator('[data-task-trigger="' + card.id + '"]');
  await expect(trigger).toBeVisible();
  let outage = true;
  await page.route('**/api/v1/tasks/' + card.id, (route) =>
    outage
      ? route.fulfill({ status: 503, json: { error: { code: 'unavailable', message: 'Synthetic outage' } } })
      : route.continue()
  );
  await trigger.click();
  const drawer = page.locator('.task-drawer');
  await expect(drawer.getByRole('alert')).toContainText('Synthetic outage');
  await expect(drawer.getByLabel('Task title')).toHaveCount(0);
  outage = false;
  await drawer.getByRole('button', { name: 'Retry', exact: true }).click();
  await expect(drawer.getByLabel('Task title')).toHaveValue(card.title);
  await expect(drawer.getByText('Synthetic outage')).toHaveCount(0);
  await postJSON(
    request,
    '/api/v1/tasks/' + card.id + '/comments',
    { body: 'Read through polling.' },
    { 'Idempotency-Key': randomUUID() }
  );
  await expect(page.locator('.task-card .comment-count')).toContainText('1');
  await capture(page, info, 'polling-recovery');
});

test('an invalid template leaves no partial task and review markers survive reload', async ({
  page,
  request
}, info) => {
  const { p, task } = await project(request);
  const invalid = await request.post('/api/v1/projects/' + p.id + '/tasks', {
    data: { title: 'Reject invalid template', initial_checklist: ['Valid item', '  '] },
    headers: {
      Origin: new URL(process.env.HELM_E2E_BASE_URL || 'http://127.0.0.1:18080').origin,
      'Idempotency-Key': randomUUID()
    }
  });
  expect(invalid.status()).toBe(400);
  expect((await getJSON<Collection<Task>>(request, '/api/v1/projects/' + p.id + '/tasks')).data).toHaveLength(0);
  const card = await task('Review these changes ' + p.key);
  await page.goto('/my-work');
  const tab = page.getByRole('button', { name: 'Since you were away', exact: true });
  await tab.click();
  const recap = page.getByRole('region', { name: 'Since you were away' });
  await expect(recap).toContainText(card.title);
  page.once('dialog', (d) => d.accept());
  await recap.getByRole('button', { name: 'Mark all reviewed' }).click();
  await expect(recap).toContainText('You’re caught up.');
  await page.reload();
  await tab.click();
  await expect(recap).toContainText('You’re caught up.');
  await postJSON(
    request,
    '/api/v1/tasks/' + card.id + '/comments',
    { body: 'Review this new change.' },
    { 'Idempotency-Key': randomUUID() }
  );
  await expect(recap).toContainText(card.title);
  await expect(recap).toContainText('Commented');
  await capture(page, info, 'recap-marker');
});
