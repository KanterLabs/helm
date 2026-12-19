import type { ReviewInput, Task } from '../types';
import { request } from './client';

export const reviewApi = {
  /**
   * Record one decision on an open request, or an administrator intervention.
   * The caller owns the Idempotency-Key: it must stay the same for an
   * identical retry and change whenever the payload changes.
   */
  reviewTask: (task: string, version: number, input: ReviewInput, idempotencyKey: string) =>
    request<Task>(`/tasks/${encodeURIComponent(task)}/review`, {
      method: 'POST',
      body: input,
      ifMatch: version,
      idempotencyKey,
      // A dropped reply may already be committed; report it beside the draft.
      suppressNetworkUnavailable: true
    })
};
