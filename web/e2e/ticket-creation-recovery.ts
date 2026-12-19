import { expect, type APIRequestContext, type Page, type TestInfo } from '@playwright/test';
import { evidence, json, project, suffix, type Task } from './creation-safety-helpers';

export async function recoverTicketDraft({ page, request }: { page: Page; request: APIRequestContext }, info: TestInfo) {
  await project(request);
  await page.goto('/tickets');
  await page.getByRole('button', { name: '＋ New ticket', exact: true }).click();
  const form = page.getByRole('form', { name: 'New ticket', exact: true });
  const field = form.getByRole('textbox', { name: 'Title', exact: true });
  const original = `Original ticket ${suffix()}`;
  const revised = `Next ticket ${suffix()}`;
  await field.fill(original);
  const attempts: { key: string | undefined; body: string | null }[] = [];
  await page.route('**/api/v1/tickets', async route => {
    if (route.request().method() !== 'POST') return route.continue();
    attempts.push({ key: route.request().headers()['idempotency-key'], body: route.request().postData() });
    const response = await route.fetch();
    expect(response.ok()).toBeTruthy();
    if (attempts.length <= 2) return route.fulfill({ status: 502, json: { error: { code: 'response_lost', message: 'Synthetic loss' } } });
    await route.fulfill({ response });
  });
  await form.getByRole('button', { name: 'Create ticket', exact: true }).click();
  await expect(form.getByRole('alert')).toContainText('The result is not confirmed');
  await expect(form.getByRole('button', { name: 'Cancel' })).toBeDisabled();
  await field.fill(revised);
  await form.getByRole('button', { name: 'Retry original submission' }).click();
  await expect(form.getByRole('button', { name: 'Create ticket', exact: true })).toBeEnabled();
  await expect(field).toHaveValue(revised);
  expect(attempts).toHaveLength(3);
  expect(attempts[0].key).toBeTruthy();
  expect(attempts[1]).toEqual(attempts[0]);
  expect(attempts[2]).toEqual(attempts[0]);
  const saved = async (title: string) => (await json<{ data: Task[] }>(await request.get(`/api/v1/tickets?q=${encodeURIComponent(title)}`))).data;
  expect(await saved(original)).toHaveLength(1);
  expect(await saved(revised)).toHaveLength(0);
  await evidence(page, info, 'ticket-unconfirmed-retained-draft', { attempts: attempts.length, sameKey: true, saved: 1 });
  await form.getByRole('button', { name: 'Create ticket', exact: true }).click();
  await expect(form).toBeHidden();
  expect(attempts[3].key).not.toEqual(attempts[0].key);
  await page.reload();
  expect(await saved(revised)).toHaveLength(1);
  expect(await saved(original)).toHaveLength(1);
}
