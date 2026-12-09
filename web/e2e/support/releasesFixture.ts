// Shared API fixture for the focus (release) browser journeys.
import { expect, type APIRequestContext, type APIResponse } from '@playwright/test';

export type Project = { id: string; key: string; name: string; slug: string };
export type Column = { id: string; name: string; semantic_state: string };
export type Release = {
  id: string;
  project_id: string;
  name: string;
  status: 'planned' | 'released';
  version: number;
};
export type Task = {
  id: string;
  key: string;
  title: string;
  project_id: string;
  column_id: string;
  version: number;
  release_id?: string | null;
};
export type Collection<T> = { data: T[]; next_cursor?: string | null };

const e2eOrigin = new URL(process.env.HELM_E2E_BASE_URL || process.env.ROADMAP_E2E_BASE_URL || 'http://127.0.0.1:18080').origin;

export function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

export function mutationHeaders(version?: number): Record<string, string> {
  return {
    Origin: e2eOrigin,
    'Content-Type': 'application/json',
    'Idempotency-Key': `releases-e2e-${crypto.randomUUID()}`,
    ...(version === undefined ? {} : { 'If-Match': `"v${version}"` })
  };
}

export async function json<T>(response: APIResponse, description: string): Promise<T> {
  expect(response.ok(), `${description} returned HTTP ${response.status()}`).toBeTruthy();
  return await response.json() as T;
}

export async function createTask(
  request: APIRequestContext,
  project: Project,
  column: Column,
  title: string,
  releaseId?: string
): Promise<Task> {
  return json<Task>(await request.post(`/api/v1/projects/${project.id}/tasks`, {
    data: {
      title,
      column_id: column.id,
      priority: 'normal',
      ...(releaseId ? { release_id: releaseId } : {})
    },
    headers: mutationHeaders()
  }), `create ${title}`);
}

export async function createRelease(
  request: APIRequestContext,
  project: Project,
  name: string
): Promise<Release> {
  return json<Release>(await request.post(`/api/v1/projects/${project.id}/releases`, {
    data: { name },
    headers: mutationHeaders()
  }), `create ${name}`);
}

export async function createBug(
  request: APIRequestContext,
  project: Project,
  column: Column,
  title: string,
  releaseId?: string
): Promise<Task> {
  return json<Task>(await request.post(`/api/v1/projects/${project.id}/tasks`, {
    data: {
      title,
      kind: 'bug',
      column_id: column.id,
      priority: 'normal',
      bug: { actual_behavior: `Actual behavior for ${title}.` },
      ...(releaseId ? { release_id: releaseId } : {})
    },
    headers: mutationHeaders()
  }), `create ${title}`);
}
