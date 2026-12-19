import { randomUUID } from 'node:crypto';
import { test, expect } from '@playwright/test';
import { columns, evidence, project } from './creation-safety-helpers';
import { postJSON, etagForVersion, type Task } from './support/agentWorkApi';
import { createAgent, issueToken, TASK_WORKER } from './support/agentTokens';

// Keep the disposable agent credential out of the test artifacts.
test.use({ trace: 'off', video: 'off', screenshot: 'off' });

test('agent history counts a handoff once and attributes completion to the human reviewer', async ({
  page,
  request
}, info) => {
  const p = await project(request);
  const ready = (await columns(request, p)).find((c) => c.semantic_state === 'ready')!;
  let card = await postJSON<Task>(request, '/api/v1/projects/' + p.id + '/tasks', {
    title: 'Review the report',
    column_id: ready.id
  });
  const agent = await createAgent(request, 'Report checker ' + p.key, [p.id]);
  const grant = await issueToken(request, agent.id, {
    name: 'Report fixture',
    scopes: TASK_WORKER,
    project_ids: [p.id]
  });
  const update = (action: string, body: unknown, human = false) =>
    postJSON<Task>(request, '/api/v1/tasks/' + card.id + '/' + action, body, {
      'Idempotency-Key': randomUUID(),
      'If-Match': etagForVersion(card.version),
      ...(human ? {} : { Authorization: 'Bearer ' + grant.token })
    });
  card = await update('claim', { lease_seconds: 600 });
  for (const summary of ['Reviewed headings', 'Confirmed labels']) {
    card = await update('progress', { operation_id: card.id, state: 'handoff', summary });
  }
  card = await update('release', {});
  await update('complete', {}, true);
  await page.goto('/p/' + p.slug + '/roadmap');
  await page.getByRole('button', { name: 'Agent history', exact: true }).click();
  const row = page.getByRole('row').filter({ hasText: agent.name });
  await expect(page.getByRole('columnheader', { name: 'Accepted (recorded)' })).toBeVisible();
  await expect(page.getByRole('columnheader', { name: 'Accepted (estimated)' })).toBeVisible();
  await expect(row.getByRole('cell')).toHaveText(['0', '1', '0', '1', '0', '0s']);
  await evidence(page, info, 'legacy-handoff-estimate', { counts: await row.getByRole('cell').allTextContents() });
});
