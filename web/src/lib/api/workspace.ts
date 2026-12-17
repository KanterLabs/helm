import type { Column } from '../types';
import { pathWithQuery, request } from './client';

export type Assignee = { id: string; name: string; kind: 'human' | 'agent' };
export type WorkFocus = { id: string; name: string; project_id: string; status: string; version: number };
export type Health = {
  project_id: string;
  active: number;
  limit: number;
  unowned: number;
  expired: number;
  blocked: number;
  quiet: number;
  unknown: number;
  overdue: number;
};
export type Pointer = { id: string; key: string; title: string };
export type Edge = { from: Pointer; to: Pointer; remaining: number; unlocks: number };
export type Recap = Pointer & { cursor: number; time: string; kind: string };
export type History = {
  name: string;
  finished: number;
  handoffs: number;
  accepted: number;
  rework: number;
  wait_seconds: number;
};
type Insights = { health: Health; history: History; dependencies: Edge; recap: Recap };
type Rows<T> = { data: T[]; partial: boolean };

export const workspaceApi = {
  workContext: (project?: string) =>
    request<{ columns: Column[]; focus: WorkFocus[] }>(pathWithQuery('/work-context', { project })),
  assignees: (project: string, q: string, current?: string, signal?: AbortSignal) =>
    request<Rows<Assignee>>(
      pathWithQuery('/projects/' + encodeURIComponent(project) + '/assignees', { q, current }),
      { signal }
    ),
  insights: <T extends keyof Insights>(section: T, project?: string, after?: number, signal?: AbortSignal) =>
    request<Rows<Insights[T]>>(pathWithQuery('/work-insights', { section, project, after }), { signal })
};
