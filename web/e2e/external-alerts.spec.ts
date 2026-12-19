import { expect, test, type Browser, type Page } from '@playwright/test';

// P35 browser journey for optional external alerts. It needs the dedicated
// fixture from test/e2e/external-alerts-browser.py: a local-auth server with
// the channel enabled against a loopback synthetic provider, whose control
// port creates occurrences and reports the last alert link. The main suite has
// no such fixture and skips this file. Traces and video stay off so typed
// synthetic passwords and session cookies never enter the evidence.
const control = process.env.HELM_E2E_EXTERNAL_ALERTS_CONTROL || '';
const password = process.env.HELM_E2E_EXTERNAL_ALERTS_PASSWORD || '';
const people = { owner: 'owner.alerts@example.test', ada: 'ada.alerts@example.test', ben: 'ben.alerts@example.test' };
const phone = { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true };

test.use({ trace: 'off', video: 'off', screenshot: 'off' });
test.skip(!control, 'requires the external alerts fixture');
test.describe.configure({ mode: 'serial' });

async function command(path: string, body: Record<string, unknown> = {}) {
  const response = await fetch(control + path, { method: 'POST', body: JSON.stringify(body) });
  expect(response.status, `fixture ${path}`).toBe(200);
  return response.json() as Promise<Record<string, string>>;
}

async function signIn(page: Page, email: string) {
  await page.getByLabel('Email').fill(email);
  await page.getByLabel('Password', { exact: true }).fill(password);
  await Promise.all([
    page.waitForResponse((response) => new URL(response.url()).pathname === '/api/v1/auth/login' && response.status() === 200),
    page.getByRole('button', { name: 'Sign in', exact: true }).click()
  ]);
  await expect(page.getByRole('button', { name: 'Sign in', exact: true })).toHaveCount(0);
}

async function signedIn(browser: Browser, email: string, options = {}) {
  const context = await browser.newContext(options);
  const page = await context.newPage();
  await page.goto('/settings');
  await signIn(page, email);
  return page;
}

const alerts = (page: Page) => page.getByRole('region', { name: 'External alerts' });

test('a member consents on a phone, and the alert link passes the real session gate', async ({ browser }, info) => {
  const page = await signedIn(browser, people.ada, phone);
  const section = alerts(page);
  await expect(section.getByText('Off', { exact: true })).toBeVisible();
  await expect(section).toContainText('127.0.0.1');
  await expect(section).toContainText('never includes the task');
  const enable = section.getByRole('button', { name: 'Turn on external alerts' });
  await expect(enable, 'consent is an explicit act').toBeDisabled();
  await section.getByRole('checkbox', { name: /I agree/ }).check();
  await enable.click();
  await expect(section.getByText('On', { exact: true })).toBeVisible();
  for (const paused of [true, false]) {
    const saved = page.waitForRequest((request) => request.method() === 'PUT' &&
      new URL(request.url()).pathname === '/api/v1/external-alerts/subscription');
    await section.getByRole('button', { name: paused ? 'Pause my alerts' : 'Resume my alerts' }).click();
    expect((await saved).postDataJSON()).toEqual({ paused });
    await expect(section.getByText(paused ? 'Paused' : 'On', { exact: true })).toBeVisible();
  }
  await info.attach('phone-consent.png', { body: await page.screenshot({ fullPage: true }), contentType: 'image/png' });

  const { link, task_key: taskKey, title } = await command('/occurrence', { recipient: 'ada' });
  expect(new URL(link).pathname).toMatch(/^\/alerts\/[0-9a-f]{32}$/);

  // A signed-out phone meets the ordinary login screen first.
  const fresh = await browser.newContext(phone);
  const opened = await fresh.newPage();
  await opened.goto(new URL(link).pathname);
  await expect(opened.getByRole('button', { name: 'Sign in', exact: true })).toBeVisible();
  await expect(opened.getByText(title)).toHaveCount(0);
  await signIn(opened, people.ada);
  await expect(opened).toHaveURL(new RegExp(`/tasks/${taskKey}`));
  await expect(opened.getByRole('dialog', { name: `${taskKey}: ${title}` })).toBeVisible();
  await info.attach('phone-deep-link.png', { body: await opened.screenshot(), contentType: 'image/png' });

  // Another signed-in member gains nothing from holding the same link.
  const other = await signedIn(browser, people.ben, phone);
  await other.goto(new URL(link).pathname);
  await expect(other.getByText('This alert link is no longer available.')).toBeVisible();
  await expect(other).not.toHaveURL(/\/tasks\//);
  await expect(other.getByText(title)).toHaveCount(0);

  await page.reload();
  await alerts(page).getByRole('button', { name: 'Turn off external alerts' }).click();
  await expect(alerts(page).getByText('Off', { exact: true })).toBeVisible();
  await alerts(page).getByRole('checkbox', { name: /I agree/ }).check();
  await alerts(page).getByRole('button', { name: 'Turn on external alerts' }).click();
  await expect(alerts(page).getByText('On', { exact: true })).toBeVisible();
});

test('an administrator sees outcomes, retries a failure and pauses the channel', async ({ browser }, info) => {
  await command('/mode', { mode: 'down' });
  await command('/occurrence', { recipient: 'ada', wait: 'exhausted' });
  await command('/mode', { mode: 'ok' });

  const page = await signedIn(browser, people.owner);
  await page.getByRole('button', { name: 'Admin metrics' }).click();
  const panel = page.getByRole('region', { name: 'External alert deliveries' });
  await expect(panel.getByText('Active', { exact: true })).toBeVisible();
  await expect(panel).toContainText('Synthetic provider');
  const failed = panel.getByRole('row').filter({ hasText: 'Exhausted' });
  await expect(failed).toHaveCount(1);
  await expect(failed).toContainText('5 of 5');
  await expect(panel.getByRole('row').filter({ hasText: 'Delivered' })).toHaveCount(1);
  await expect(panel, 'diagnostics never show task text').not.toContainText('Private synthetic title');
  await info.attach('operations-failed.png', { body: await page.screenshot({ fullPage: true }), contentType: 'image/png' });

  await failed.getByRole('button', { name: 'Retry' }).click();
  await expect(panel.getByRole('row').filter({ hasText: 'Delivered' })).toHaveCount(2);
  await expect(panel.getByRole('row').filter({ hasText: 'Exhausted' })).toHaveCount(0);

  await panel.getByLabel('Reason').fill('Provider maintenance');
  await panel.getByRole('button', { name: 'Pause sending' }).click();
  await expect(panel.getByText('Paused', { exact: true })).toBeVisible();
  await command('/occurrence', { recipient: 'ada', wait: 'pending' });
  await panel.getByRole('button', { name: 'Refresh' }).click();
  await expect(panel.getByRole('row').filter({ hasText: 'Pending' })).toHaveCount(1);
  await expect(panel).toContainText('Provider maintenance');
  await info.attach('operations-paused.png', { body: await page.screenshot({ fullPage: true }), contentType: 'image/png' });

  await panel.getByLabel('Reason').fill('Maintenance finished');
  await panel.getByRole('button', { name: 'Resume sending' }).click();
  await expect(panel.getByRole('row').filter({ hasText: 'Delivered' })).toHaveCount(3);

  // A member has no route to the delivery diagnostics.
  const member = await signedIn(browser, people.ada);
  await expect(member.getByRole('button', { name: 'Admin metrics' })).toHaveCount(0);
  const refused = await member.request.get('/api/v1/admin/external-alerts/deliveries');
  expect(refused.status()).toBe(403);
});
