import { expect, type TestInfo } from '@playwright/test';
import { attachCapture, attachScreenshot } from './membershipFixture';
import {
  admit, captureTransition, decision, inbox, openReview, ownerPatch, ownerPost, progress, readTask, shape, submit, type World
} from './reviewWorkflowFixture';
import { confirmed, noSidewaysScroll, phone } from './reviewPage';

export async function reviewEditAndRevocation(world: World, info: TestInfo) {
  // Edited during review: the draft survives the conflict, a reload and the recheck.
  const edited = await submit(world, 'Edited during review');
  const first = await world.reviewer.context.newPage();
  await openReview(first, edited);
  let panel = decision(first, edited);
  await panel.getByRole('button', { name: 'Request changes' }).click();
  const draft = 'Synthetic draft feedback that must survive.';
  await panel.getByLabel('What needs to change?').fill(draft);
  expect((await ownerPatch(world, `/tasks/${edited.id}`, { title: 'Edited during review v2' }, edited.version)).ok()).toBeTruthy();
  await panel.getByRole('button', { name: 'Block and send feedback' }).click();
  await expect(panel).toContainText('This task changed');
  await expect(panel).toContainText('Your draft is kept');
  await expect(panel.getByLabel('What needs to change?')).toHaveValue(draft);
  expect((await readTask(world.owner, edited.id)).work_status?.reason, 'no stale decision landed').toBe('review');
  await attachScreenshot(info, first, 'j10-retained-draft-desktop.png');
  await first.reload();
  panel = decision(first, edited);
  await expect(panel.getByLabel('What needs to change?'), 'draft recovered after reload').toHaveValue(draft);
  const recheck = panel.getByRole('button', { name: 'Review latest version' });
  if (await recheck.count()) await recheck.click();
  await expect(first.locator(`[data-review-task="${edited.id}"]`)).toContainText('Edited during review v2');
  await panel.getByRole('button', { name: 'Block and send feedback' }).click();
  await expect(confirmed(first, `${edited.key} blocked with your feedback.`)).toBeVisible();
  expect((await readTask(world.owner, edited.id)).work_status?.last_decision?.reason).toBe(draft);

  // Two reviewers: one authorized outcome and the loser sees who decided.
  const raced = await submit(world, 'Two reviewers');
  const second = await world.second.context.newPage();
  await openReview(first, raced);
  await openReview(second, raced);
  panel = decision(first, raced);
  await panel.getByRole('button', { name: 'Request changes' }).click();
  await panel.getByLabel('What needs to change?').fill(draft);
  // Hold this page's background reads so the stale click really reaches the server.
  let release = () => {};
  const held = new Promise<void>((resolve) => { release = resolve; });
  await first.route('**/api/v1/**', async (route) => {
    if (route.request().method() === 'GET') await held;
    await route.continue();
  });
  // The other reviewer's decision lands first; this click is already stale.
  expect((await world.second.context.request.post(`/api/v1/tasks/${raced.id}/review`, {
    headers: { Origin: new URL(first.url()).origin, 'Content-Type': 'application/json', 'Idempotency-Key': `race-${raced.id}`, 'If-Match': `"v${raced.version}"` },
    data: { request_id: raced.work_status!.request!.id, action: 'accept' }
  })).ok()).toBeTruthy();
  await panel.getByRole('button', { name: 'Block and send feedback' }).click();
  await expect(panel.getByRole('button', { name: 'Review latest version' })).toBeFocused();
  await expect(panel.getByLabel('What needs to change?')).toHaveValue(draft);
  release();
  await panel.getByRole('button', { name: 'Review latest version' }).click();
  await expect(panel).toContainText(`Accepted by ${world.second.name}`);
  await expect(panel.getByLabel('Your unsent draft')).toHaveValue(draft);
  await expect(panel.getByRole('button', { name: 'Block and send feedback' })).toHaveCount(0);
  const outcome = await readTask(world.owner, raced.id);
  expect(outcome.work_status?.last_decision).toMatchObject({ action: 'accept', actor_id: world.second.id });
  expect(outcome.column_id, 'the losing feedback did not block the task').not.toBe(world.columns.blocked);
  await attachScreenshot(info, first, 'j10-second-reviewer-outcome-desktop.png');
  await captureTransition(info, 'j10-race', raced, outcome);

  // A bulk move cannot quietly bypass an open request.
  const bulk = await submit(world, 'Bulk bypass attempt');
  const moved = await (await ownerPost(world, `/projects/${world.project.id}/tasks/bulk`, {
    mode: 'partial',
    mutations: [{ task: bulk.id, version: bulk.version, operation: 'move', destination_column_id: world.columns.backlog, expected_source_column_id: bulk.column_id, source: 'bulk' }]
  })).json() as { applied: number };
  expect(moved.applied, 'bulk move skipped the card under review').toBe(0);
  expect((await readTask(world.owner, bulk.id)).work_status?.reason).toBe('review');

  // Membership revoked mid-review: nothing is recorded and the draft stays private to this person.
  await openReview(second, bulk);
  const revoked = decision(second, bulk);
  await revoked.getByRole('button', { name: 'Request changes' }).click();
  await revoked.getByLabel('What needs to change?').fill(draft);
  expect((await ownerPatch(world, `/members/${world.second.id}`, { project_ids: [] })).ok()).toBeTruthy();
  await revoked.getByRole('button', { name: 'Block and send feedback' }).click();
  await expect(second.getByRole('alert').first()).toBeVisible();
  const untouched = await readTask(world.owner, bulk.id);
  expect(untouched.work_status?.reason, 'a revoked member decided nothing').toBe('review');
  await attachCapture(info, 'j10-conflicts.json', { bulk_applied: moved.applied, revoked_member_state: shape(untouched) });
  expect((await ownerPatch(world, `/members/${world.second.id}`, { project_ids: [world.project.id] })).ok()).toBeTruthy();
  await first.close();
  await second.close();
}

export async function muteRequests(world: World, info: TestInfo) {
  const count = async (who: World['reviewer']) => (await inbox(who.context)).length;
  const base = { reviewer: await count(world.reviewer), second: await count(world.second) };
  const page = await world.reviewer.context.newPage();
  await page.goto('/');
  await page.getByRole('button', { name: /^Open notifications/ }).click();
  await page.getByRole('button', { name: /Notification preferences/ }).click();
  const toggle = page.getByRole('checkbox', { name: 'Work requests' });
  await expect(toggle).toBeChecked();
  await toggle.uncheck();
  await expect(toggle).not.toBeChecked();
  await attachScreenshot(info, page, 'j11-work-requests-muted-desktop.png');

  const muted = await submit(world, 'Muted occurrence');
  await expect.poll(() => count(world.second), 'the other member gets exactly one').toBe(base.second + 1);
  expect(await count(world.reviewer), 'a muted member gets none').toBe(base.reviewer);
  await openReview(page, muted);
  await expect(page.locator(`[data-review-task="${muted.id}"]`), 'muting never hides work').toContainText('Review requested');

  await page.getByRole('button', { name: /^Open notifications/ }).click();
  await page.getByRole('button', { name: /Notification preferences/ }).click();
  await page.getByRole('checkbox', { name: 'Work requests' }).check();
  await expect(page.getByRole('checkbox', { name: 'Work requests' })).toBeChecked();
  expect(await count(world.reviewer), 'unmuting does not replay').toBe(base.reviewer);
  await submit(world, 'Second occurrence');
  await expect.poll(() => count(world.reviewer)).toBe(base.reviewer + 1);
  await expect.poll(() => count(world.second)).toBe(base.second + 2);
  await attachCapture(info, 'j11-inbox-deltas.json', {
    muted: { reviewer: 0, second: 1 }, after_unmute: { reviewer: (await count(world.reviewer)) - base.reviewer, second: (await count(world.second)) - base.second }
  });
  await page.close();
}

export async function answerAndConvert(world: World, info: TestInfo) {
  // A question keeps the worker's claim.
  const asking = await admit(world, 'Needs a decision');
  const waiting = await progress(asking.agent, asking.task, 'waiting', 'Should the synthetic limit be five or ten?');
  expect(shape(waiting)).toMatchObject({ reason: 'waiting', claimed: true, request_kind: 'waiting' });
  const page = await world.reviewer.context.newPage();
  await page.setViewportSize(phone);
  await openReview(page, waiting);
  let panel = decision(page, waiting);
  await expect(page.locator(`[data-review-task="${waiting.id}"]`)).toContainText('Decision needed');
  await expect(panel.getByRole('button', { name: 'Accept and complete' }), 'a question is not a review').toHaveCount(0);
  const send = panel.getByRole('button', { name: 'Send answer' });
  await expect(send).toBeDisabled();
  await panel.getByLabel('Your answer').focus();
  await page.keyboard.type('Use five.');
  await page.keyboard.press('Tab');
  await expect(send).toBeFocused();
  await noSidewaysScroll(page);
  await attachScreenshot(info, page, 'j12-answer-phone.png');
  await page.keyboard.press('Enter');
  await expect(confirmed(page, `${waiting.key} answer sent.`)).toBeVisible();
  const answered = await readTask(world.owner, waiting.id);
  expect(answered.claimed_by, 'answering never takes or ends the claim').toBeTruthy();
  expect(answered.work_status?.last_decision).toMatchObject({ action: 'answer', actor_id: world.reviewer.id, reason: 'Use five.' });
  await captureTransition(info, 'j12-answer', waiting, answered);
  await asking.agent.api.dispose();

  // A legacy handoff that still holds its claim.
  const legacy = await admit(world, 'Held legacy handoff');
  const held = await progress(legacy.agent, legacy.task, 'handoff', 'Legacy handoff without release.');
  await legacy.agent.api.dispose();
  expect(shape(held)).toMatchObject({ reason: 'legacy_handoff', claimed: true });
  await openReview(page, held);
  panel = decision(page, held);
  await expect(page.locator(`[data-review-task="${held.id}"]`)).toContainText('Held handoff');
  for (const name of ['Accept and complete', 'Convert to review', 'End this claim']) {
    await expect(panel.getByRole('button', { name }), `a member has no "${name}"`).toHaveCount(0);
  }
  await attachScreenshot(info, page, 'j12-held-member-phone.png');
  const heldViews = { member: (await readTask(world.reviewer.context, held.id)).work_status?.actions, administrator: (await readTask(world.owner, held.id)).work_status?.actions };
  expect(heldViews.member, 'a member may not intervene on a held claim').toEqual([]);

  const admin = await world.owner.newPage();
  await admin.setViewportSize(phone);
  await openReview(admin, held);
  panel = decision(admin, held);
  await panel.getByRole('button', { name: 'Convert to review' }).click();
  const confirm = panel.getByRole('button', { name: 'Confirm conversion' });
  await expect(confirm, 'conversion needs a reason').toBeDisabled();
  await panel.getByLabel('Reason for converting').fill('Worker stopped; evidence is complete.');
  await noSidewaysScroll(admin);
  await attachScreenshot(info, admin, 'j12-held-admin-phone.png');
  await confirm.click();
  await expect(confirmed(admin, `${held.key} converted to review.`)).toBeVisible();
  const converted = await readTask(world.owner, held.id);
  expect(shape(converted)).toMatchObject({ reason: 'review', claimed: false, request_kind: 'review' });
  await captureTransition(info, 'j12-convert', held, converted);
  await attachCapture(info, 'j12-controls.json', { held_handoff_actions: heldViews });
  await admin.close();
  await page.close();
}

export async function renewedClaim(world: World, info: TestInfo) {
  const running = await admit(world, 'Stuck live claim');
  const stuck = await progress(running.agent, running.task, 'working', 'Synthetic work in flight.');
  // An ordinary member sees the live claim but no way to end it.
  const member = await world.reviewer.context.newPage();
  await member.goto(`/p/${world.project.slug}/tasks/${stuck.key}`);
  await expect(member.getByRole('dialog').first()).toContainText('Claimed by');
  await expect(member.getByRole('button', { name: 'End this claim' })).toHaveCount(0);
  await member.close();
  const admin = await world.owner.newPage();
  await admin.goto(`/p/${world.project.slug}/tasks/${stuck.key}`);
  const panel = decision(admin, stuck);
  await panel.getByRole('button', { name: 'End this claim' }).click();
  const reason = 'Worker host was retired.';
  await panel.getByLabel('Reason for ending this claim').fill(reason);
  await expect(panel).toContainText('The current worker must stop');
  // The worker checks in again: the administrator's view is now outdated.
  const renewed = await progress(running.agent, await readTask(world.owner, stuck.id), 'working', 'Still running.');
  await panel.getByRole('button', { name: 'End claim now' }).click();
  await expect(panel).toContainText('Your draft is kept');
  await expect(panel.getByLabel('Reason for ending this claim')).toHaveValue(reason);
  expect((await readTask(world.owner, stuck.id)).claimed_by, 'the current claim survived').toBeTruthy();
  await attachScreenshot(info, admin, 'recovery-outdated-desktop.png');
  await panel.getByRole('button', { name: 'Review latest version' }).click();
  await panel.getByRole('button', { name: 'End claim now' }).click();
  await expect(panel).toContainText('Claim ended by');
  const ended = await readTask(world.owner, stuck.id);
  expect(ended.claimed_by).toBeFalsy();
  expect(ended.completed_at, 'recovery never force-completes').toBeFalsy();
  await captureTransition(info, 'recovery', renewed, ended);

  await running.agent.api.dispose();
  await admin.close();
}

export async function reviewHistory(world: World, info: TestInfo) {
  const task = await submit(world, 'Consistent reason');
  const page = await world.reviewer.context.newPage();
  await page.goto(`/p/${world.project.slug}`);
  const badge = page.locator(`[data-work-status-task="${task.id}"]`).first();
  await expect(badge).toHaveText(/Review requested/);
  await attachScreenshot(info, page, 'p17-board-badge-desktop.png');
  await page.goto(`/p/${world.project.slug}/tasks/${task.key}`);
  await expect(decision(page, task)).toContainText('Review requested');
  await openReview(page, task);
  await expect(page.locator(`[data-review-task="${task.id}"]`), 'one row per card').toHaveCount(1);

  // A decision made elsewhere reaches this open queue without a manual refresh.
  expect((await world.second.context.request.post(`/api/v1/tasks/${task.id}/review`, {
    headers: { Origin: new URL(page.url()).origin, 'Content-Type': 'application/json', 'Idempotency-Key': `p17-${task.id}`, 'If-Match': `"v${task.version}"` },
    data: { request_id: task.work_status!.request!.id, action: 'accept' }
  })).ok()).toBeTruthy();
  await expect(decision(page, task)).toContainText(`Accepted by ${world.second.name}`, { timeout: 35_000 });

  await page.goto('/roadmap');
  await page.getByRole('button', { name: 'Agent history' }).click();
  const history = page.getByRole('region', { name: 'Agent history' });
  await expect(history.getByRole('columnheader', { name: 'Accepted (recorded)' })).toBeVisible();
  await expect(history.getByRole('columnheader', { name: 'Accepted (estimated)' })).toBeVisible();
  const recorded = history.locator('[data-recorded-acceptances]').first();
  await expect.poll(async () => Number(await recorded.textContent())).toBeGreaterThan(0);
  await attachScreenshot(info, page, 'p17-history-desktop.png');
  await page.setViewportSize(phone);
  await openReview(page, await submit(world, 'Phone queue'));
  await noSidewaysScroll(page);
  await attachScreenshot(info, page, 'p17-queue-phone.png');
  await page.close();
}
