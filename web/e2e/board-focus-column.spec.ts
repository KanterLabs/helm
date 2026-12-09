import { expect, test, type Locator, type Page } from '@playwright/test';

// Focus mode lets one column grow while the others shrink to compact rows.
// Failure modes this guards against:
// - focusing does nothing visible (widths stay even, cards stay full-size);
// - compact rows lose the task title or can no longer open the task;
// - a task cannot be dragged from a compact column into the focused one;
// - the choice is lost on reload, or leaks into "Show all columns";
// - phones, which swipe one column at a time, get a cramped focus layout;
// - focus survives for a column id the project no longer shows.
const origin = new URL(process.env.HELM_E2E_BASE_URL || 'http://127.0.0.1:18080').origin;
const headers = () => ({ Origin: origin, 'Idempotency-Key': crypto.randomUUID() });

const column = (page: Page, name: string) => page.locator('section.board > .board-column').filter({ has: page.getByRole('heading', { name, exact: true }) });
const width = async (locator: Locator) => (await locator.boundingBox())!.width;

test('a board column can be focused, switched, persisted and cleared', async ({ page, request }, info) => {
  const suffix = crypto.randomUUID().slice(0, 6).toUpperCase();
  const created = await request.post('/api/v1/projects', { headers: headers(), data: { key: `FOC${suffix}`, name: `Focus demo ${suffix}` } });
  expect(created.ok()).toBeTruthy();
  const project = await created.json();
  const columns = (await (await request.get(`/api/v1/projects/${project.id}/columns`)).json()).data as { id: string; name: string }[];
  const seed: [string, string][] = [
    ['Backlog', 'Draft the onboarding checklist'],
    ['Ready', 'Write release notes for the board refresh'], ['Ready', 'Review keyboard shortcuts'],
    ['In progress', 'Score incoming tasks for readiness'], ['In progress', 'Guest actors in membership store'],
    ['In progress', 'Attachment upload size validation']
  ];
  for (const [name, title] of seed) {
    const response = await request.post(`/api/v1/projects/${project.id}/tasks`, { headers: headers(), data: {
      title, column_id: columns.find((item) => item.name === name)!.id, description: 'Synthetic focus-mode task.'
    } });
    expect(response.ok()).toBeTruthy();
  }

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(`/p/${project.slug}`);
  const active = column(page, 'In progress');
  const ready = column(page, 'Ready');
  const backlog = column(page, 'Backlog');
  await expect(active.locator('.task-card')).toHaveCount(3);
  await expect(page.locator('section.board.focus-mode')).toHaveCount(0);
  expect(Math.abs(await width(active) - await width(ready))).toBeLessThan(2);

  // Focus In progress from its header.
  await active.getByRole('button', { name: 'Focus In progress column' }).click();
  await expect(page.locator('section.board.focus-mode')).toHaveCount(1);
  await expect(active).toHaveClass(/focused/);
  await expect(active.getByRole('button', { name: 'Focus In progress column' })).toHaveAttribute('aria-pressed', 'true');
  await expect(ready.getByRole('button', { name: 'Focus Ready column' })).toHaveAttribute('aria-pressed', 'false');
  await expect.poll(async () => await width(active) / await width(ready)).toBeGreaterThan(2);
  await expect(active.locator('.task-card')).toHaveCount(3);
  await expect(ready.locator('.task-card')).toHaveCount(0);
  await expect(ready.locator('.task-row')).toHaveCount(2);
  await expect(ready.locator('.task-row').first()).toContainText('Write release notes for the board refresh');
  // Focused cards sit side by side instead of in one stack.
  const cardTops = await active.locator('.task-card').evaluateAll((cards) => cards.map((card) => Math.round(card.getBoundingClientRect().top)));
  expect(new Set(cardTops).size).toBeLessThan(cardTops.length);
  await info.attach('board-focus-in-progress.png', { body: await page.screenshot(), contentType: 'image/png' });

  // A compact row still opens its task.
  await ready.locator('.task-row').filter({ hasText: 'Review keyboard shortcuts' }).click();
  const drawer = page.locator('.task-drawer');
  await expect(drawer).toBeVisible();
  await expect(drawer.getByLabel('Task title')).toHaveValue('Review keyboard shortcuts');
  await page.keyboard.press('Escape');
  await expect(drawer).toHaveCount(0);

  // A compact row can be dragged into the focused column.
  const row = backlog.locator('.task-row').filter({ hasText: 'Draft the onboarding checklist' });
  const dataTransfer = await page.evaluateHandle(() => new DataTransfer());
  const moved = page.waitForResponse((response) => response.request().method() !== 'GET' && /\/api\/v1\/tasks\/[^/?]+(\/(move|reorder))?(\?|$)/.test(response.url()));
  // The row leaves the DOM once the move lands, so end the drag on its handle.
  const source = await row.elementHandle();
  await source!.dispatchEvent('dragstart', { dataTransfer });
  await active.locator('.column-cards').dispatchEvent('dragover', { dataTransfer });
  await active.locator('.column-cards').dispatchEvent('drop', { dataTransfer });
  await source!.dispatchEvent('dragend', { dataTransfer });
  await source!.dispose();
  expect((await moved).ok()).toBeTruthy();
  await dataTransfer.dispose();
  await expect(active.locator('.task-card').filter({ hasText: 'Draft the onboarding checklist' })).toHaveCount(1);
  await expect(backlog.locator('.task-row')).toHaveCount(0);

  // The choice survives a reload.
  await page.reload();
  await expect(active).toHaveClass(/focused/);
  await expect(ready.locator('.task-row')).toHaveCount(2);

  // Switching focus to another column.
  await ready.getByRole('button', { name: 'Focus Ready column' }).click();
  await expect(ready).toHaveClass(/focused/);
  await expect(active).not.toHaveClass(/focused/);
  await expect(active.locator('.task-row')).toHaveCount(4);
  await expect(ready.locator('.task-card')).toHaveCount(2);
  await info.attach('board-focus-ready.png', { body: await page.screenshot(), contentType: 'image/png' });

  // Phones keep the one-column swipe layout and hide the toggle.
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.locator('section.board.focus-mode')).toHaveCount(0);
  await expect(ready.getByRole('button', { name: 'Focus Ready column' })).toBeHidden();
  await expect(page.getByRole('button', { name: 'Show all columns', exact: true })).toBeHidden();
  await expect(active.locator('.task-card')).toHaveCount(4);
  await info.attach('board-focus-phone.png', { body: await page.screenshot(), contentType: 'image/png' });
  await page.setViewportSize({ width: 1440, height: 900 });
  await expect(ready).toHaveClass(/focused/);

  // The toolbar returns to even columns, and that also persists.
  await page.getByRole('button', { name: 'Show all columns', exact: true }).click();
  await expect(page.locator('section.board.focus-mode')).toHaveCount(0);
  await expect(active.locator('.task-card')).toHaveCount(4);
  await page.reload();
  await expect(active.locator('.task-card')).toHaveCount(4);
  await expect(page.locator('section.board.focus-mode')).toHaveCount(0);

  // A remembered column that is no longer on the board is ignored.
  await page.evaluate((projectId) => localStorage.setItem('helm.board-focus', JSON.stringify({ [projectId]: 'missing-column' })), project.id);
  await page.reload();
  await expect(active.locator('.task-card')).toHaveCount(4);
  await expect(page.locator('section.board.focus-mode')).toHaveCount(0);
});
