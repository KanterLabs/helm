// Reactive state: the focused board column. Exactly one column is always
// focused: it grows to show full cards while the others shrink to compact rows.
// In progress is focused until someone picks another column; that choice is a
// per-device convenience remembered per project. Phones keep the swipe layout.
import type { Column } from '../../lib/types';

const storageKey = 'helm.board-focus';
const phoneQuery = '(max-width: 600px)';

function readStoredFocus(): Record<string, string> {
  try {
    const parsed: unknown = JSON.parse(window.localStorage.getItem(storageKey) || '{}');
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {};
    return Object.fromEntries(Object.entries(parsed).filter((entry): entry is [string, string] => typeof entry[1] === 'string' && entry[1] !== ''));
  } catch {
    return {};
  }
}

class BoardFocusState {
  byProject = $state.raw<Record<string, string>>({});
  phone = $state.raw(false);

  constructor() {
    if (typeof window === 'undefined') return;
    this.byProject = readStoredFocus();
    if (typeof window.matchMedia !== 'function') return;
    const query = window.matchMedia(phoneQuery);
    this.phone = query.matches;
    query.addEventListener?.('change', (event) => { this.phone = event.matches; });
  }
}

export const boardFocus = new BoardFocusState();

/**
 * The focused column: the remembered choice while that column still exists,
 * otherwise the first In progress (active) column, otherwise the first column.
 * Phones return '' and keep every column full width.
 */
export function focusedColumnId(projectId: string, columns: readonly Pick<Column, 'id' | 'semantic_state'>[]): string {
  if (boardFocus.phone) return '';
  const remembered = boardFocus.byProject[projectId];
  if (remembered && columns.some((column) => column.id === remembered)) return remembered;
  return (columns.find((column) => column.semantic_state === 'active') || columns[0])?.id || '';
}

/** Focus another column; some column is always focused. */
export function setFocusedColumn(projectId: string, columnId: string): void {
  if (!columnId) return;
  boardFocus.byProject = { ...boardFocus.byProject, [projectId]: columnId };
  const next = boardFocus.byProject;
  try {
    window.localStorage.setItem(storageKey, JSON.stringify(next));
  } catch {
    // Storage can be unavailable; focus still applies for this session.
  }
}
