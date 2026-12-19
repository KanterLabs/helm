import { ApiError } from './types';

export function ambiguousCreation(error: unknown): boolean {
  if (error instanceof ApiError && error.code === 'storage_full') return false;
  return !(error instanceof ApiError) || error.status === 0 || error.status >= 500 || error.status === 408;
}

export function creationOperationKey(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') return crypto.randomUUID();
  return `create-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

// Replay only the original operation. Browser cancellation cannot undo a
// committed create, so a lost response must never allocate a new key.
export async function reconcileCreation<T>(commit: () => Promise<T>): Promise<T> {
  try {
    return await commit();
  } catch (error) {
    if (!ambiguousCreation(error)) throw error;
    if (error instanceof ApiError) {
      if (error.code === 'storage_busy') {
        await new Promise(resolve => setTimeout(resolve, 1000));
      } else if (![0, 408, 502, 504].includes(error.status)) {
        // An unknown failure may have committed. Keep its operation available
        // for an explicit reconciliation without repeating an unhealthy write.
        throw error;
      }
    }
    return await commit();
  }
}

export function creationNotice(error: unknown): string {
  if (error instanceof ApiError && ['storage_unavailable', 'storage_busy'].includes(error.code)) {
    return error.message + ' Keep this form open to check the original submission.';
  }
  return ambiguousCreation(error)
    ? 'The result is not confirmed. Keep this form open and retry to check the original submission safely.'
    : '';
}
