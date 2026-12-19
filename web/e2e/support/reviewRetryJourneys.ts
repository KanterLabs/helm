import { expect, type Page, type TestInfo } from '@playwright/test';
import { attachCapture, recordContextCredentials } from './membershipFixture';
import { admit, decision, openReview, readTask, shape, submit, type Task, type World } from './reviewWorkflowFixture';
import { confirmed, phone } from './reviewPage';

/** Drop a reply after a real write, or simulate a request that never arrived.
 * Keep keys and bodies in memory. Evidence only records equality and counts. */
async function interruptReview(page: Page, task: Task, drops: number, commit: boolean) {
  let first = '';
  const observed = { attempts: 0, identical: true, statuses: [] as number[] };
  await page.route(`**/api/v1/tasks/${task.id}/review`, async (route) => {
    const request = route.request();
    const key = request.headers()['idempotency-key'];
    const match = request.headers()['if-match'];
    const identity = JSON.stringify([key, match, request.postData()]);
    first ||= identity;
    observed.identical &&= Boolean(key) && match === `"v${task.version}"` && identity === first;
    const drop = ++observed.attempts <= drops;
    if (drop && !commit) return route.abort('connectionreset');
    const response = await route.fetch();
    observed.statuses.push(response.status());
    if (drop) return route.abort('connectionreset');
    await route.fulfill({ response });
  });
  return observed;
}

const draftCount = (page: Page) => page.evaluate(() => Object.keys(sessionStorage).filter((key) => key.startsWith('helm.review-draft.')).length);

export async function signedOutReview(world: World, info: TestInfo, page: Page) {
  const task = await submit(world, 'Signed-out review link');
  const other = await submit(world, 'Another review link');
  await page.setViewportSize(phone);
  await page.goto(`/my-work?review=${task.id}`);
  await expect(page.getByRole('button', { name: 'Sign in', exact: true })).toBeVisible();
  await expect(page.getByText(task.title)).toHaveCount(0);
  await page.getByLabel('Email').fill(world.reviewer.email);
  await page.getByLabel('Password', { exact: true }).fill(world.reviewer.password);
  await Promise.all([
    page.waitForResponse((response) => new URL(response.url()).pathname === '/api/v1/auth/login' && response.status() === 200),
    page.getByRole('button', { name: 'Sign in', exact: true }).click()
  ]);
  await recordContextCredentials(page.context());
  await expect(page).toHaveURL(new RegExp(`/my-work\\?review=${task.id}$`));
  await expect(decision(page, task)).toContainText('Review requested');
  await expect(decision(page, other)).toHaveCount(0);
  await expect(page.locator(`[data-review-task="${task.id}"] [data-review-toggle]`)).toBeFocused();
  await attachCapture(info, 'j06-local-login.json', { protected_before_login: true, focused_review: true, state: shape(task) });
}

export async function signOutWithDrafts(world: World, info: TestInfo) {
  const page = await world.reviewer.context.newPage();
  const first = await submit(world, 'Closed row with feedback');
  const second = await submit(world, 'Pending decision');
  await openReview(page, first);
  await decision(page, first).getByRole('button', { name: 'Request changes' }).click();
  await decision(page, first).getByLabel('What needs to change?').fill('Synthetic private draft.');
  await expect.poll(() => draftCount(page)).toBe(1);
  await openReview(page, second);
  await interruptReview(page, second, 1, false);
  await decision(page, second).getByRole('button', { name: 'Accept and complete' }).click();
  await expect(decision(page, second).getByRole('button', { name: 'Retry the same decision' })).toBeVisible();
  const before = await draftCount(page);
  expect(before).toBe(2);
  await page.getByRole('button', { name: 'Account menu' }).click();
  await Promise.all([
    page.waitForResponse((response) => new URL(response.url()).pathname === '/api/v1/auth/logout'),
    page.getByRole('menuitem', { name: 'Sign out' }).click()
  ]);
  await expect(page.getByRole('button', { name: 'Sign in', exact: true })).toBeVisible();
  const after = await draftCount(page);
  expect(after).toBe(0);
  await attachCapture(info, 'j10-explicit-logout.json', { before, after });
  await page.close();
}

export async function retryCommittedDecision(world: World, info: TestInfo, action: string, label: string, outcome: string) {
  const page = await world.reviewer.context.newPage();
  const task = await submit(world, `Lost reply ${action}`);
  const observed = await interruptReview(page, task, 1, true);
  await openReview(page, task);
  const panel = decision(page, task);
  if (action === 'backlog') {
    await panel.getByRole('button', { name: 'Request changes' }).click();
    await panel.getByLabel('What needs to change?').fill('This editor is not the decision.');
  }
  await panel.getByRole('button', { name: label }).click();
  const retry = panel.getByRole('button', { name: 'Retry the same decision' });
  await expect(retry).toBeVisible();
  expect(observed.statuses).toEqual([200]);
  const committed = await readTask(world.owner, task.id);
  expect(committed.work_status?.last_decision).toMatchObject({ action, actor_id: world.reviewer.id });
  if (action !== 'accept') await page.reload();
  await expect(retry).toBeEnabled();
  await retry.click();
  await expect(confirmed(page, `${task.key} ${outcome}.`)).toBeVisible();
  expect(observed).toEqual({ attempts: 2, identical: true, statuses: [200, 200] });
  expect((await readTask(world.owner, task.id)).version).toBe(committed.version);
  await expect.poll(() => draftCount(page)).toBe(0);
  await attachCapture(info, `j10-replay-${action}.json`, { ...observed, state: shape(committed) });
  await page.close();
}

export async function retryLostFeedback(world: World, info: TestInfo) {
  const task = await submit(world, 'Uncertain feedback');
  const page = await world.reviewer.context.newPage();
  const observed = await interruptReview(page, task, 3, false);
  await openReview(page, task);
  const panel = decision(page, task);
  const retry = panel.getByRole('button', { name: 'Retry the same decision' });
  const check = panel.getByRole('button', { name: 'Check what was saved' });
  const text = 'Keep this exact feedback.';
  await panel.getByRole('button', { name: 'Request changes' }).click();
  await panel.getByLabel('What needs to change?').fill(text);
  await panel.getByRole('button', { name: 'Block and send feedback' }).click();
  await expect(retry).toBeEnabled();
  await expect(panel.getByRole('button', { name: 'Accept and complete' })).toBeDisabled();
  await expect(panel.getByLabel('What needs to change?')).toBeDisabled();
  await check.click();
  await expect(retry).toBeEnabled();
  expect(observed.attempts).toBe(1);
  await page.reload();
  await expect(panel.getByLabel('What needs to change?')).toHaveValue(text);
  await expect(retry).toBeEnabled();
  await retry.click();
  await expect(retry).toBeEnabled();
  await retry.click();
  await expect(retry).toHaveCount(0);
  await check.click();
  await expect(retry).toBeEnabled();
  expect(observed.attempts).toBe(3);
  await retry.click();
  await expect(confirmed(page, `${task.key} blocked with your feedback.`)).toBeVisible();
  expect(observed).toEqual({ attempts: 4, identical: true, statuses: [200] });
  const after = await readTask(world.owner, task.id);
  expect(after.work_status?.last_decision).toMatchObject({ action: 'changes', reason: text, actor_id: world.reviewer.id });
  await attachCapture(info, 'j10-bounded-retries.json', { ...observed, state: shape(after) });
  await page.close();
}

export async function retryAfterCompetingDecision(world: World, info: TestInfo) {
  const task = await submit(world, 'Another reviewer decides');
  const page = await world.reviewer.context.newPage();
  const observed = await interruptReview(page, task, 1, false);
  await openReview(page, task);
  const panel = decision(page, task);
  const text = 'Synthetic feedback from the first reviewer.';
  await panel.getByRole('button', { name: 'Request changes' }).click();
  await panel.getByLabel('What needs to change?').fill(text);
  await panel.getByRole('button', { name: 'Block and send feedback' }).click();
  const retry = panel.getByRole('button', { name: 'Retry the same decision' });
  await expect(retry).toBeEnabled();
  expect((await world.second.context.request.post(`/api/v1/tasks/${task.id}/review`, {
    headers: { Origin: new URL(page.url()).origin, 'Content-Type': 'application/json', 'Idempotency-Key': `winner-${task.id}`, 'If-Match': `"v${task.version}"` },
    data: { request_id: task.work_status!.request!.id, action: 'changes', reason: text }
  })).ok()).toBeTruthy();
  await page.reload();
  await expect(retry).toBeEnabled();
  await retry.click();
  await expect(panel.getByRole('button', { name: 'Check what was saved' })).toBeEnabled();
  expect(observed.attempts).toBe(2);
  expect(observed.identical).toBe(true);
  expect([409, 412]).toContain(observed.statuses[0]);
  await panel.getByRole('button', { name: 'Check what was saved' }).click();
  await expect(panel).toContainText(`Changes requested by ${world.second.name}`);
  await expect(panel.getByLabel('Your unsent draft')).toHaveValue(text);
  await expect(retry).toHaveCount(0);
  await expect(page.getByText(/blocked with your feedback|Changes requested by you/)).toHaveCount(0);
  const after = await readTask(world.owner, task.id);
  expect(after.work_status?.last_decision?.actor_id).toBe(world.second.id);
  await attachCapture(info, 'j10-stale-retry.json', { ...observed, correct_reviewer: true, draft_preserved: true, state: shape(after) });
  await page.close();
}

export async function reconcileRecovery(world: World, info: TestInfo) {
  const running = await admit(world, 'Recovery reply dropped');
  const task = await readTask(world.owner, running.task.id);
  await running.agent.api.dispose();
  const page = await world.owner.newPage();
  const observed = await interruptReview(page, task, 1, true);
  await page.goto(`/p/${world.project.slug}/tasks/${task.key}`);
  const panel = decision(page, task);
  await panel.getByRole('button', { name: 'End this claim' }).click();
  await panel.getByLabel('Reason for ending this claim').fill('Synthetic host unavailable.');
  await panel.getByRole('button', { name: 'End claim now' }).click();
  await expect(panel.getByRole('button', { name: 'Check what was saved' })).toBeEnabled();
  expect(observed.statuses).toEqual([200]);
  await page.reload();
  await panel.getByRole('button', { name: 'Check what was saved' }).click({ timeout: 10_000 });
  await expect(panel).toContainText('Claim ended by Morgan Owner');
  await expect(panel.getByRole('button', { name: 'Retry the same decision' })).toHaveCount(0);
  await expect.poll(() => draftCount(page)).toBe(0);
  expect(observed.attempts, 'recheck is read-only').toBe(1);
  const after = await readTask(world.owner, task.id);
  expect(after.claimed_by).toBeFalsy();
  expect(after.completed_at).toBeFalsy();
  expect(after.work_status?.last_decision?.request_id === task.work_status?.claim_generation && Boolean(task.work_status?.claim_generation)).toBe(true);
  await attachCapture(info, 'j12-recovery-recheck.json', { ...observed, matched_generation: true, state: shape(after) });
  await page.close();
}
