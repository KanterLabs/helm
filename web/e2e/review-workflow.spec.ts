import { expect, test } from '@playwright/test';
import { assertNoSecretsInEvidence, attachCapture, attachScreenshot, authMode, ensureOwner } from './support/membershipFixture';
import {
  captureTransition, createWorld, decision, inbox, openReview, ownerPatch, ownerPost, readTask, shape, submit, type Task, type World
} from './support/reviewWorkflowFixture';
import { confirmed, noSidewaysScroll, phone } from './support/reviewPage';
import { answerAndConvert, muteRequests, renewedClaim, reviewEditAndRevocation, reviewHistory } from './support/reviewAccessJourneys';
import {
  reconcileRecovery, retryAfterCompetingDecision, retryCommittedDecision, retryLostFeedback, signedOutReview, signOutWithDrafts
} from './support/reviewRetryJourneys';

// P16, P17, J06, J09–J12 and administrator recovery in the browser.
// Failure inventory: test/e2e/REVIEW_UI_FAILURES.md. Every person is a real
// local-auth session. Traces and video stay off so no cookie reaches evidence.
test.use({ trace: 'off', video: 'off', screenshot: 'off' });

const required = process.env.HELM_E2E_REVIEW_REQUIRED === 'true';
let world: World;

// A fresh project, two members and an agent per journey: the default limit
// of five active cards must never couple one journey to another.
test.beforeEach(async ({ browser, request }) => {
  const mode = (await authMode(request)).mode;
  if (mode !== 'local') {
    expect(required, 'the review fixture must use real local auth').toBe(false);
    test.skip(true, 'requires the local-auth review fixture (test/e2e/review-ui.sh)');
  }
  await ensureOwner(request);
  world = await createWorld(browser);
});
test.afterEach(async ({}, info) => assertNoSecretsInEvidence(info));

test('J06 the bell item for a request opens its decision, once per occurrence', async ({}, info) => {
  // The reviewer is both the named reviewer and a watcher: still one alert.
  const task = await submit(world, 'Bell route', 'review', {}, { reviewer_id: world.reviewer.id });
  const mine = async () => (await inbox(world.reviewer.context)).filter((item) => item.task_id === task.id);
  await expect.poll(async () => (await mine()).map((item) => item.payload.request_id), { message: 'one alert for this occurrence' })
    .toEqual([task.work_status!.request!.id]);
  const [alert] = await mine();
  const page = await world.reviewer.context.newPage();
  await page.setViewportSize(phone);
  await page.goto('/');
  await page.getByRole('button', { name: /^Open notifications/ }).click();
  await page.locator(`[data-notification-open="${alert.id}"]`).click();
  await expect(page).toHaveURL(new RegExp(`/my-work\\?review=${task.id}$`));
  await expect(decision(page, task)).toContainText('Review requested');
  await expect(page.locator('#notifications-panel'), 'the inbox must not cover the requested decision').toBeHidden();
  await decision(page, task).getByRole('button', { name: 'Accept and complete' }).click({ trial: true });
  await noSidewaysScroll(page);
  await attachScreenshot(info, page, 'j06-bell-route-phone.png');
  await attachCapture(info, 'j06-bell.json', { alerts_for_request: (await mine()).length, state: shape(task) });
  await page.close();
});

test('J06 a different member accepts while the worker is gone', async ({}, info) => {
  const task = await submit(world, 'Stopped worker handoff');
  expect(shape(task), 'submission released the claim').toMatchObject({ reason: 'review', claimed: false, request_kind: 'review' });
  const page = await world.reviewer.context.newPage();
  await openReview(page, task);
  const row = page.locator(`[data-review-task="${task.id}"]`);
  const panel = decision(page, task);
  await expect(row).toContainText('Review requested');
  await expect(row).toContainText('Finished Stopped worker handoff. Evidence is attached.');
  await expect(row).toContainText('All synthetic checks pass');
  await expect(row.locator('code')).toHaveText('docs/synthetic-evidence.md');
  await expect(row.getByRole('button', { name: /claim/i }), 'no generic pickup beside a review').toHaveCount(0);
  await attachScreenshot(info, page, 'j06-review-open-desktop.png');

  // Keyboard only: the primary decision is reachable and operable.
  const accept = panel.getByRole('button', { name: 'Accept and complete' });
  await accept.focus();
  await page.keyboard.press('Enter');
  await expect(confirmed(page, `${task.key} accepted and completed.`)).toBeVisible();
  await expect(row, 'row leaves only after the server confirmed').toHaveCount(0);
  await expect(page.locator(':focus'), 'focus is not dropped on the page body').not.toHaveJSProperty('tagName', 'BODY');
  const after = await readTask(world.owner, task.id);
  expect(after.completed_at).toBeTruthy();
  expect(after.work_status?.last_decision, 'acceptance names the reviewer').toMatchObject({
    action: 'accept', actor_id: world.reviewer.id, actor_name: world.reviewer.name
  });
  await captureTransition(info, 'j06-accept', task, after);
  await attachScreenshot(info, page, 'j06-review-recorded-desktop.png');
  await page.close();
});

test('J09 feedback is mandatory, blocks atomically, and Ready returns the card', async ({}, info) => {
  const changes = await submit(world, 'Needs another pass');
  const page = await world.reviewer.context.newPage();
  await openReview(page, changes);
  let panel = decision(page, changes);
  await panel.getByRole('button', { name: 'Request changes' }).click();
  const send = panel.getByRole('button', { name: 'Block and send feedback' });
  await expect(send).toBeDisabled();
  await panel.getByLabel('What needs to change?').fill('   ');
  await expect(send, 'blank feedback is refused before sending').toBeDisabled();
  await panel.getByLabel('What needs to change?').fill('Cover the empty state.');
  await send.click();
  await expect(confirmed(page, `${changes.key} blocked with your feedback.`)).toBeVisible();
  const blocked = await readTask(world.owner, changes.id);
  expect(blocked.column_id, 'feedback and block commit together').toBe(world.columns.blocked);
  expect(blocked.work_status?.last_decision).toMatchObject({ action: 'changes', reason: 'Cover the empty state.' });
  await captureTransition(info, 'j09-changes', changes, blocked);

  const back = await submit(world, 'Return to the queue');
  await openReview(page, back);
  panel = decision(page, back);
  await panel.getByRole('button', { name: 'Return to Ready' }).click();
  await expect(confirmed(page, `${back.key} returned to Ready.`)).toBeVisible();
  const ready = await readTask(world.owner, back.id);
  expect(ready.column_id).toBe(world.columns.ready);
  expect(ready.completed_at).toBeFalsy();
  await captureTransition(info, 'j09-ready', back, ready);
  await page.close();
});

test('J09 bug resolution, a required checklist and an unmet prerequisite follow the ordinary guards', async ({}, info) => {
  const reported = await (await ownerPost(world, `/projects/${world.project.id}/tasks`, {
    title: 'Synthetic defect', kind: 'bug', bug: { actual_behavior: 'Synthetic failure' }, column_id: world.columns.ready
  })).json() as Task;
  const bug = await submit(world, '', 'review', { task_key: reported.key });
  const page = await world.reviewer.context.newPage();
  await openReview(page, bug);
  let panel = decision(page, bug);
  const resolve = panel.getByRole('button', { name: 'Resolve and complete' });
  await expect(resolve, 'a bug cannot be accepted without a resolution').toBeDisabled();
  await panel.getByLabel('Resolution', { exact: true }).selectOption('fixed');
  await panel.getByLabel('Resolution notes').fill('Verified against the synthetic reproduction.');
  await resolve.click();
  await expect(confirmed(page, `${bug.key} accepted and completed.`)).toBeVisible();
  const resolved = await readTask(world.owner, bug.id) as Task & { bug?: { resolution?: string } };
  expect(resolved.bug?.resolution).toBe('fixed');
  await captureTransition(info, 'j09-bug', bug, resolved);

  // Required checklist with an open item.
  const project = await (await world.owner.request.get(`/api/v1/projects/${world.project.id}`)).json() as { version: number };
  expect((await ownerPatch(world, `/projects/${world.project.id}`, { checklist_completion_policy: 'require' }, project.version)).ok()).toBeTruthy();
  const guarded = await submit(world, 'Unfinished checklist');
  const withItem = await (await ownerPost(world, `/tasks/${guarded.id}/checklist`, { text: 'Synthetic acceptance step' }, guarded.version)).json() as Task;
  // An unmet prerequisite cannot be introduced under an open review: the
  // ordinary lifecycle refuses both an unfinished one and reopening a finished one.
  const unfinished = await (await ownerPost(world, `/projects/${world.project.id}/tasks`, { title: 'Synthetic prerequisite' })).json() as Task;
  const direct = await ownerPost(world, `/tasks/${guarded.id}/dependencies`, { prerequisite: unfinished.id }, withItem.version);
  const defect = await (await ownerPost(world, `/projects/${world.project.id}/tasks`, {
    title: 'Synthetic finished prerequisite', kind: 'bug', bug: { actual_behavior: 'Synthetic failure' }
  })).json() as Task;
  const finished = await (await ownerPost(world, `/tasks/${defect.id}/resolve`, { resolution: 'fixed' }, defect.version)).json() as Task;
  expect((await ownerPost(world, `/tasks/${guarded.id}/dependencies`, { prerequisite: defect.id }, withItem.version)).ok(), 'finished prerequisite added').toBeTruthy();
  const reopened = await ownerPost(world, `/tasks/${defect.id}/reopen`, { reason: 'Synthetic regression' }, finished.version);
  expect([direct.status(), reopened.status()], 'no unmet prerequisite under an open review').toEqual([409, 409]);
  await attachCapture(info, 'j09-prerequisite-guards.json', { add_unfinished: direct.status(), reopen_finished: reopened.status() });
  const before = await readTask(world.owner, guarded.id);
  await openReview(page, before);
  panel = decision(page, before);
  await expect(panel.getByRole('button', { name: 'Accept and complete' })).toBeDisabled();
  await expect(panel).toContainText('Finish the required checklist');
  await expect(panel.getByRole('button', { name: 'Request changes' }), 'feedback stays available').toBeEnabled();
  await attachScreenshot(info, page, 'j09-guards-desktop.png');
  // The server, not the disabled button, is the guard.
  const forced = await world.reviewer.context.request.post(`/api/v1/tasks/${before.id}/review`, {
    headers: { Origin: new URL(page.url()).origin, 'Content-Type': 'application/json', 'Idempotency-Key': `forced-${before.id}`, 'If-Match': `"v${before.version}"` },
    data: { request_id: before.work_status!.request!.id, action: 'accept' }
  });
  expect(forced.ok(), 'server refuses acceptance past the guards').toBe(false);
  const after = await readTask(world.owner, before.id);
  await captureTransition(info, 'j09-guards', before, after);
  expect(after.completed_at).toBeFalsy();
  expect((await ownerPatch(world, `/projects/${world.project.id}`, { checklist_completion_policy: 'warn' },
    (await (await world.owner.request.get(`/api/v1/projects/${world.project.id}`)).json() as { version: number }).version)).ok()).toBeTruthy();
  await page.close();
});

test('J10 two reviewers, an edit and a revoked membership never lose the draft or bypass the request', async ({}, info) =>
  reviewEditAndRevocation(world, info));

test('J11 muting work requests stops new alerts, keeps the queue row and unmuting does not replay', async ({}, info) =>
  muteRequests(world, info));

test('J12 phone and keyboard: answer without taking the claim, and only an administrator converts a held handoff', async ({}, info) =>
  answerAndConvert(world, info));

test('recovery: a renewed claim defeats an outdated intervention and keeps the reason', async ({}, info) =>
  renewedClaim(world, info));

test('P17 the board badge, drawer and queue agree, and history separates recorded from estimated', async ({}, info) =>
  reviewHistory(world, info));

test('J06 a signed-out review link survives local login and reveals only the requested card', async ({ page }, info) =>
  signedOutReview(world, info, page));

test('J10 explicit sign-out clears drafts from every row and the pending retry', async ({}, info) =>
  signOutWithDrafts(world, info));

for (const [action, label, outcome] of [
  ['accept', 'Accept and complete', 'accepted and completed'],
  ['ready', 'Return to Ready', 'returned to Ready'],
  ['backlog', 'Move to Backlog', 'moved to Backlog']
]) {
  test(`J10 a lost reply to ${action} retries the identical decision after commit`, async ({}, info) =>
    retryCommittedDecision(world, info, action, label, outcome));
}

test('J10 lost reply before delivery keeps feedback frozen through reload and bounded retries', async ({}, info) =>
  retryLostFeedback(world, info));

test('J10 a stale retry after a lost reply never credits the other reviewer’s decision to you', async ({}, info) =>
  retryAfterCompetingDecision(world, info));

test('J12 a lost reply to recovery reconciles the original claim generation after reload', async ({}, info) =>
  reconcileRecovery(world, info));
