import { expect, type Page } from '@playwright/test';

/** The queue's own confirmation line (the toast repeats it). */
export const confirmed = (page: Page, text: string) => page.getByRole('region', { name: 'Review queue' }).getByRole('status').filter({ hasText: text });
export const phone = { width: 390, height: 844 };
export async function noSidewaysScroll(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), 'no horizontal overflow').toBe(true);
}
