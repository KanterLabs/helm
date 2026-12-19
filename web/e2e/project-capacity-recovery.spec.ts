import { expect, test } from '@playwright/test';
import { columns, headers, json, project, type Project } from './creation-safety-helpers';

// J16–17. The server must own the count, versions and atomic application.
// Only synthetic cards are used and no tokens or API bodies are attached.
test('previews the limit, preserves 15 active cards and rejects stale selections on a phone', async ({ page, request }, info) => {
  test.setTimeout(75_000);
  const fixture = await project(request);
  const path = `/api/v1/projects/${fixture.id}`;
  type Capacity = Project & { version: number; active_task_count: number; active_task_limit: number; capacity_configurable?: boolean };
  const read = async () => json<Capacity>(await request.get(path));
  const initial = await read();
  test.skip(!initial.capacity_configurable, 'Run with workflow and configurable capacity enabled');
  const active = (await columns(request, fixture)).find((column) => column.semantic_state === 'active')!;
  const raised = await json<Capacity>(await request.patch(path, {
    headers: { ...headers(), 'If-Match': `"v${initial.version}"` },
    data: { active_task_limit: 15, capacity_reason: 'Prepare synthetic overflow' }
  }));
  expect(raised.active_task_limit).toBe(15);
  const cards: { id: string; key: string; version: number }[] = [];
  for (let i = 1; i <= 15; i++) {
    cards.push(await json(await request.post(`${path}/tasks`, {
      headers: headers(), data: { title: `Capacity example ${i}`, column_id: active.id }
    })));
  }

  await page.goto('/settings');
  await page.locator('#admin-project-select').selectOption(fixture.id);
  const admin = page.locator('section[aria-labelledby="project-admin-heading"]');
  await admin.getByLabel('In Progress limit').fill('5');
  await expect(admin).toContainText('11 exits to open one slot');
  await expect(admin.getByRole('button', { name: 'Save project' })).toBeDisabled();
  await admin.getByLabel('Reason for changing the limit').fill('Return to regular staffing');
  await admin.getByRole('button', { name: 'Save project' }).click();
  const confirm = page.getByRole('alertdialog');
  await expect(confirm).toContainText('15 → 5');
  expect((await read()).active_task_limit).toBe(15);
  // Change a separate setting while the preview is open. A stale submit
  // must keep the draft, reveal the conflict and require a fresh preview.
  expect((await request.patch(path, {
    headers: { ...headers(), 'If-Match': `"v${raised.version}"` },
    data: { description: 'A concurrent administration change' }
  })).ok()).toBeTruthy();
  await confirm.getByRole('button', { name: 'Save project' }).click();
  await expect(confirm).toBeHidden();
  await expect(admin.getByRole('alert')).toContainText('changed');
  await expect(admin.getByLabel('Description')).toHaveValue('A concurrent administration change');
  await expect(admin.getByLabel('Reason for changing the limit')).toHaveValue('Return to regular staffing');
  expect((await read()).active_task_limit).toBe(15);
  await admin.getByRole('button', { name: 'Save project' }).click();
  await expect(confirm).toContainText('15 → 5');
  await confirm.getByRole('button', { name: 'Save project' }).click();
  await expect.poll(async () => (await read()).active_task_limit).toBe(5);

  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`/p/${fixture.slug}`);
  const summary = page.getByRole('region', { name: 'In Progress capacity' });
  await expect(summary).toContainText('15 of 5');
  await expect(summary).toContainText('11 In Progress tasks');
  await summary.getByRole('button', { name: 'Plan recovery' }).click();
  const recovery = page.getByRole('region', { name: 'Capacity recovery' });
  await expect(recovery).toContainText('15 missing claims');
  await expect(recovery.getByRole('checkbox')).toHaveCount(15);
  for (const card of cards.slice(0, 11)) {
    await recovery.getByRole('checkbox', { name: new RegExp(`${card.key}\\b`) }).check();
  }
  await recovery.getByRole('button', { name: 'Preview moves' }).click();
  await expect(recovery).toContainText('4 of 5');
  expect((await read()).active_task_count).toBe(15);
  await summary.evaluate((node) => node.scrollIntoView({ block: 'center' }));
  const screenshot = info.outputPath('phone-recovery-preview.png');
  await page.screenshot({ path: screenshot });
  await info.attach('phone-recovery-preview.png', { path: screenshot, contentType: 'image/png' });
  const stale = cards[2];
  expect((await request.patch(`/api/v1/tasks/${stale.id}`, {
    headers: { ...headers(), 'If-Match': `"v${stale.version}"` }, data: { title: 'Edited after preview' }
  })).ok()).toBeTruthy();
  await recovery.getByRole('button', { name: 'Move 11 to Ready' }).click();
  await expect(recovery.getByRole('alert')).toContainText('No cards moved');
  expect((await read()).active_task_count).toBe(15);
  await recovery.getByRole('button', { name: 'Reload cards' }).click();
  await expect(recovery).toContainText('Edited after preview');
  await recovery.getByRole('checkbox', { name: /Edited after preview/ }).check();
  await recovery.getByRole('button', { name: 'Preview moves' }).click();
  await recovery.getByRole('button', { name: 'Move 1 to Ready' }).click();
  await expect(summary).toContainText('14 of 5');
  expect((await read()).active_task_count).toBe(14);
});
