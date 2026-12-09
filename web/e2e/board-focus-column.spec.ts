import { expect, test, type Locator, type Page } from '@playwright/test';

// One board column is always focused: it grows into a grid of cards while the
// others keep full cards at a narrower width. In progress is focused until
// someone picks another column. Failure modes this guards against:
// - a board opens with no focused column, or focuses something other than In progress;
// - focusing does nothing visible (widths stay even, cards stay in one stack);
// - unfocused columns lose card controls (selection, actions) or can no longer open a task;
// - a task cannot be dragged from an unfocused column into the focused one;
// - the focused column starts or ends up off-screen, or switching leaves keyboard focus on a removed button;
// - the choice is lost on reload, or the board can end up with nothing focused;
// - phones, which swipe one column at a time, get a cramped focus layout;
// - focus survives for a column id the project no longer shows.
const origin = new URL(process.env.HELM_E2E_BASE_URL || 'http://127.0.0.1:18080').origin;
const headers = () => ({ Origin: origin, 'Idempotency-Key': crypto.randomUUID() });

const column = (page: Page, name: string) => page.locator('section.board > .board-column').filter({ has: page.getByRole('heading', { name, exact: true }) });
const focusedClass = /(^|\s)focused(\s|$)/;
// A focused column starts the visible board where the scroll range allows it.
const focusScrollDistance = (locator: Locator) => locator.evaluate((element) => {
  const board = element.closest<HTMLElement>('section.board')!;
  const box = element.getBoundingClientRect();
  const view = board.getBoundingClientRect();
  const start = board.scrollLeft + box.left - view.left;
  const target = Math.min(board.scrollWidth - board.clientWidth, Math.max(0, start));
  return Math.abs(board.scrollLeft - target);
});
const width = async (locator: Locator) => (await locator.boundingBox())!.width;

test('one board column is always focused, In progress by default', async ({ page, request }, info) => {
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

  // In progress opens focused with no click, and has no control to unfocus it.
  await expect(page.locator('section.board.focus-mode')).toHaveCount(1);
  await expect(active).toHaveClass(focusedClass);
  await expect(page.locator('section.board > .board-column.focused')).toHaveCount(1);
  await expect(active.getByRole('button', { name: 'Focus In progress column' })).toHaveCount(0);
  await expect(ready.getByRole('button', { name: 'Focus Ready column' })).toBeVisible();
  await expect(page.getByRole('button', { name: /show all columns/i })).toHaveCount(0);
  await expect.poll(async () => await width(active) / await width(ready)).toBeGreaterThan(1.8);
  await expect.poll(() => focusScrollDistance(active)).toBeLessThanOrEqual(1);
  await expect(active.locator('.task-card')).toHaveCount(3);
  // Unfocused columns keep full cards with their selection and action controls.
  await expect(ready.locator('.task-card')).toHaveCount(2);
  const readyCard = ready.locator('.task-card').filter({ hasText: 'Write release notes for the board refresh' });
  await expect(readyCard.getByRole('checkbox')).toBeAttached();
  await expect(readyCard.locator('[data-card-actions]')).toBeVisible();
  // Focused cards sit side by side instead of in one stack.
  const cardTops = await active.locator('.task-card').evaluateAll((cards) => cards.map((card) => Math.round(card.getBoundingClientRect().top)));
  expect(new Set(cardTops).size).toBeLessThan(cardTops.length);
  await info.attach('board-focus-in-progress.png', { body: await page.screenshot(), contentType: 'image/png' });

  // A card in an unfocused column still opens its task.
  await ready.locator('.task-card').filter({ hasText: 'Review keyboard shortcuts' }).locator('.task-main').click();
  const drawer = page.locator('.task-drawer');
  await expect(drawer).toBeVisible();
  await expect(drawer.getByLabel('Task title')).toHaveValue('Review keyboard shortcuts');
  await page.keyboard.press('Escape');
  await expect(drawer).toHaveCount(0);

  // A card can be dragged from an unfocused column into the focused one.
  const row = backlog.locator('.task-card').filter({ hasText: 'Draft the onboarding checklist' }).locator('.task-drag-handle');
  const dataTransfer = await page.evaluateHandle(() => new DataTransfer());
  const moved = page.waitForResponse((response) => response.request().method() !== 'GET' && /\/api\/v1\/tasks\/[^/?]+(\/(move|reorder))?(\?|$)/.test(response.url()));
  // The card leaves this column once the move lands, so end the drag on the original element.
  const source = await row.elementHandle();
  await source!.dispatchEvent('dragstart', { dataTransfer });
  await active.locator('.column-cards').dispatchEvent('dragover', { dataTransfer });
  await active.locator('.column-cards').dispatchEvent('drop', { dataTransfer });
  await source!.dispatchEvent('dragend', { dataTransfer });
  await source!.dispose();
  expect((await moved).ok()).toBeTruthy();
  await dataTransfer.dispose();
  await expect(active.locator('.task-card').filter({ hasText: 'Draft the onboarding checklist' })).toHaveCount(1);
  await expect(backlog.locator('.task-card')).toHaveCount(0);

  // The choice survives a reload.
  await page.reload();
  await expect(active).toHaveClass(focusedClass);
  await expect(ready.locator('.task-card')).toHaveCount(2);

  // Switching focus to another column moves keyboard focus to its heading.
  const pageTop = await page.evaluate(() => window.scrollY);
  await ready.getByRole('button', { name: 'Focus Ready column' }).click();
  await expect(ready).toHaveClass(focusedClass);
  await expect(active).not.toHaveClass(focusedClass);
  await expect(ready.getByRole('heading', { name: 'Ready', exact: true })).toBeFocused();
  await expect(active.locator('.task-card')).toHaveCount(4);
  await expect(ready.locator('.task-card')).toHaveCount(2);
  await expect.poll(async () => await width(ready) / await width(active)).toBeGreaterThan(1.8);
  await expect.poll(() => focusScrollDistance(ready)).toBeLessThanOrEqual(1);
  expect(await page.evaluate(() => window.scrollY)).toBe(pageTop);
  await info.attach('board-focus-ready.png', { body: await page.screenshot(), contentType: 'image/png' });

  // Phones keep the one-column swipe layout and hide the toggle.
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.locator('section.board.focus-mode')).toHaveCount(0);
  await expect(ready.getByRole('button', { name: 'Focus Ready column' })).toBeHidden();
  await expect(active.locator('.task-card')).toHaveCount(4);
  await info.attach('board-focus-phone.png', { body: await page.screenshot(), contentType: 'image/png' });
  await page.setViewportSize({ width: 1440, height: 900 });
  await expect(ready).toHaveClass(focusedClass);

  // At tablet width the focused column still fits inside the scrollport.
  await page.setViewportSize({ width: 768, height: 900 });
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await active.getByRole('button', { name: 'Focus In progress column' }).click();
  await expect(active).toHaveClass(focusedClass);
  await expect.poll(async () => await width(active) - await width(page.locator('section.board'))).toBeLessThanOrEqual(1);
  await expect.poll(() => focusScrollDistance(active)).toBeLessThanOrEqual(1);
  await ready.getByRole('button', { name: 'Focus Ready column' }).click();
  await expect(ready).toHaveClass(focusedClass);
  await expect.poll(() => focusScrollDistance(ready)).toBeLessThanOrEqual(1);
  await page.setViewportSize({ width: 1440, height: 900 });

  // Some column stays focused: the only way out of Ready is focusing another column.
  await expect(ready.getByRole('button', { name: 'Focus Ready column' })).toHaveCount(0);
  await active.getByRole('button', { name: 'Focus In progress column' }).click();
  await expect(active).toHaveClass(focusedClass);
  await expect(page.locator('section.board > .board-column.focused')).toHaveCount(1);
  await page.reload();
  await expect(active).toHaveClass(focusedClass);

  // A remembered column that is no longer on the board falls back to In progress.
  await page.evaluate((projectId) => localStorage.setItem('helm.board-focus', JSON.stringify({ [projectId]: 'missing-column' })), project.id);
  await page.reload();
  await expect(active).toHaveClass(focusedClass);
  await expect(page.locator('section.board > .board-column.focused')).toHaveCount(1);
  await expect(active.locator('.task-card')).toHaveCount(4);

  // Even a fully visible column farther along the board scrolls into position.
  await page.setViewportSize({ width: 1920, height: 960 });
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  const scroller = page.locator('section.board');
  await scroller.evaluate((element) => { element.scrollLeft = 0; });
  const bugs = column(page, 'Bugs');
  const focusBugs = bugs.getByRole('button', { name: 'Focus Bugs column' });
  await expect(focusBugs).toBeInViewport({ ratio: 1 });
  await focusBugs.click();
  await expect(bugs).toHaveClass(focusedClass);
  await expect.poll(() => focusScrollDistance(bugs)).toBeLessThanOrEqual(1);
  await expect.poll(() => scroller.evaluate((element) => element.scrollLeft)).toBeGreaterThan(0);
  await info.attach('board-focus-bugs.png', { body: await page.screenshot(), contentType: 'image/png' });
});
