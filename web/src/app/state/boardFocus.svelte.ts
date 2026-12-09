// Reactive state: the focused board column. One column grows to show full
// cards while the others shrink to compact rows. The choice is a per-device
// convenience remembered per project; phones keep the swipe layout.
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

/** The column to focus, or '' when the board shows every column evenly. */
export function focusedColumnId(projectId: string, columnIds: readonly string[]): string {
  if (boardFocus.phone) return '';
  const id = boardFocus.byProject[projectId] || '';
  return columnIds.includes(id) ? id : '';
}

/** Focus a column, or pass '' to show every column evenly again. */
export function setFocusedColumn(projectId: string, columnId: string): void {
  const next = { ...boardFocus.byProject };
  if (columnId) next[projectId] = columnId;
  else delete next[projectId];
  boardFocus.byProject = next;
  try {
    window.localStorage.setItem(storageKey, JSON.stringify(next));
  } catch {
    // Storage can be unavailable; focus still applies for this session.
  }
}
