import type {
  ActivityEvent,
  BugSeverity,
  Column,
  Project,
  RoadmapActivityFilter,
  RoadmapActivityKind,
  ReleaseFilterValue,
  Task,
  TaskRouteIntent
} from './types';
import { dependencyMatches } from './dependencies';

export interface BoardFilters {
  query: string;
  priority: string;
  label: string;
  assignee: string;
  state: string;
  dependency?: 'all' | 'blocked' | 'ready';
  /** Project-local release ID, or `unassigned`; `all` means no filter. */
  release?: ReleaseFilterValue;
  /** Stable global alias used by Issues/Search/My Work URL state. */
  release_id?: ReleaseFilterValue;
  /** Issue filters remain optional so existing board callers stay source-compatible. */
  kind?: string;
  severity?: string;
  reporter?: string;
  resolution?: string;
}

export function actorId(value: Task['assignee'] | Task['claimed_by']): string {
  if (!value) return '';
  return typeof value === 'string' ? value : value.id;
}

export function actorName(value: Task['assignee'] | Task['claimed_by']): string {
  if (!value) return '';
  return typeof value === 'string' ? value : value.name;
}

// Keep the existing imports available to board, drawer and activity views.
export * from './agentWorkState';
export * from './projectPreferences';
export * from './taskDates';

/** Classify the append-only event types into the bounded Roadmap filters. */
export function roadmapActivityKind(event: Pick<ActivityEvent, 'type'>): RoadmapActivityKind {
  const type = (event.type || '').toLowerCase();
  if (type === 'comment.created' || type.endsWith('.comment.created')) return 'comments';
  if (type === 'task.progressed' || type.endsWith('.progressed') || type.includes('agent.progress')) return 'agent-updates';
  return 'task-changes';
}

export function matchesRoadmapActivity(
  event: Pick<ActivityEvent, 'type'>,
  filter: RoadmapActivityFilter
): boolean {
  return filter === 'all' || roadmapActivityKind(event) === filter;
}

const roadmapActivityLabels: Record<RoadmapActivityKind, Record<string, string>> = {
  'agent-updates': {
    'task.progressed': 'updated agent progress'
  },
  comments: {
    'comment.created': 'left a comment'
  },
  'task-changes': {
    'agent.created': 'created an agent',
    'actor.created': 'created an actor',
    'alert.repeated': 'received a repeat alert',
    'bug.created': 'reported a bug',
    'bug.reopened': 'reopened the bug',
    'bug.resolved': 'resolved the bug',
    'bug.triaged': 'triaged the bug',
    'bug.updated': 'updated the bug',
    'column.created': 'created a column',
    'column.updated': 'updated a column',
    'label.created': 'created a label',
    'label.deleted': 'deleted a label',
    'project.created': 'created the project',
    'project.updated': 'updated the project',
    'task.blocked': 'blocked the task',
    'task.claimed': 'claimed the task',
    'task.claim_renewed': 'renewed the claim',
    'task.completed': 'completed the task',
    'task.created': 'created the task',
    'task.deleted': 'deleted the task',
    'task.moved': 'moved the task',
    'task.released': 'released the claim',
    'task.updated': 'updated the task'
  }
};

/** Human-readable event copy that intentionally stays at the event layer. */
export function roadmapActivityLabel(event: Pick<ActivityEvent, 'type'>): string {
  const kind = roadmapActivityKind(event);
  return roadmapActivityLabels[kind][event.type] || displayEvent(event).toLowerCase();
}

/** Build project -> column ID -> column lookup maps for cross-project views. */
export function columnLookupByProject(columns: Column[]): Map<string, Map<string, Column>> {
  const projects = new Map<string, Map<string, Column>>();
  columns.forEach((column) => {
    let byId = projects.get(column.project_id);
    if (!byId) {
      byId = new Map<string, Column>();
      projects.set(column.project_id, byId);
    }
    byId.set(column.id, column);
  });
  return projects;
}

export const columnsByProject = columnLookupByProject;

export function columnForTask(
  task: Pick<Task, 'project_id' | 'column_id'>,
  columns: Column[] | Map<string, Map<string, Column>>
): Column | undefined {
  if (columns instanceof Map) return columns.get(task.project_id)?.get(task.column_id);
  return columns.find((column) => column.project_id === task.project_id && column.id === task.column_id);
}

export function bugReporterId(task: Task): string {
  return task.bug?.reporter_id || '';
}

export function bugSeverity(task: Task): BugSeverity | '' {
  return task.bug?.severity || '';
}

export function bugResolution(task: Task): string {
  return task.bug?.resolution || '';
}

/** Return the stable target release ID from either task release field. */
export function taskReleaseId(task: Pick<Task, 'release_id' | 'release'> | null | undefined): string {
  const explicit = task?.release_id;
  // An explicit null is authoritative (for example, an optimistic clear in
  // the drawer); only an omitted release_id should fall back to the compact
  // relation for retained/legacy task payloads.
  if (explicit !== undefined) return typeof explicit === 'string' ? explicit.trim() : '';
  const reference = task?.release?.id;
  return typeof reference === 'string' ? reference.trim() : '';
}

/** Whether a task has no explicit product release assignment. */
export function taskReleaseIsUnassigned(task: Pick<Task, 'release_id' | 'release'> | null | undefined): boolean {
  return !taskReleaseId(task);
}

/** Match a task against a local release filter without mutating the snapshot. */
export function matchesReleaseFilter(
  task: Pick<Task, 'release_id' | 'release'>,
  filter?: ReleaseFilterValue | null
): boolean {
  const value = typeof filter === 'string' ? filter.trim() : '';
  if (!value || value.toLowerCase() === 'all') return true;
  if (value.toLowerCase() === 'unassigned' || value.toLowerCase() === 'none') return taskReleaseIsUnassigned(task);
  return taskReleaseId(task) === value;
}

export const matchesTaskReleaseFilter = matchesReleaseFilter;
export const releaseIdForTask = taskReleaseId;

export type BoardFilterReleaseParam = 'release' | 'release_id';
export type BoardFilterURLMode = 'project' | 'global';
export interface BoardFilterURLParams {
  /** Project routes use `release`; global routes use `release_id`. */
  releaseParam?: BoardFilterReleaseParam;
  mode?: BoardFilterURLMode;
}

function releaseParamForURL(options: BoardFilterURLParams | BoardFilterURLMode | BoardFilterReleaseParam = 'project'): BoardFilterReleaseParam {
  if (typeof options === 'string') {
    if (options === 'global' || options === 'release_id') return 'release_id';
    return 'release';
  }
  return options.releaseParam || (options.mode === 'global' ? 'release_id' : 'release');
}

/**
 * Serialize board/issue filter state into bookmark-safe query parameters.
 * `release` is emitted for project-scoped routes and `release_id` for global
 * routes; the unassigned sentinel is kept explicit rather than represented by
 * an empty value.
 */
export function boardFiltersToSearchParams(
  filters: Partial<BoardFilters>,
  options: BoardFilterURLParams | BoardFilterURLMode | BoardFilterReleaseParam = 'project'
): URLSearchParams {
  const params = new URLSearchParams();
  const setIfMeaningful = (name: string, value: unknown, allValues = ['all']): void => {
    if (typeof value !== 'string') return;
    const normalized = value.trim();
    if (!normalized || allValues.includes(normalized.toLowerCase())) return;
    params.set(name, normalized);
  };
  setIfMeaningful('q', filters.query);
  setIfMeaningful('priority', filters.priority);
  setIfMeaningful('label', filters.label);
  setIfMeaningful('assignee', filters.assignee);
  setIfMeaningful('state', filters.state);
  setIfMeaningful('dependency', filters.dependency);
  setIfMeaningful('kind', filters.kind);
  setIfMeaningful('severity', filters.severity);
  setIfMeaningful('reporter', filters.reporter);
  setIfMeaningful('resolution', filters.resolution);
  const releaseParam = releaseParamForURL(options);
  const release = releaseParam === 'release_id'
    ? filters.release_id ?? filters.release
    : filters.release ?? filters.release_id;
  setIfMeaningful(releaseParam, release);
  return params;
}

/** Parse bookmark-safe filter state from either a query string or URLSearchParams. */
export function boardFiltersFromSearchParams(
  input: URLSearchParams | string = '',
  defaults: Partial<BoardFilters> = {},
  options: BoardFilterURLParams | BoardFilterURLMode | BoardFilterReleaseParam = 'project'
): BoardFilters {
  const params = input instanceof URLSearchParams
    ? input
    : new URLSearchParams(input.trim().replace(/^\?/, ''));
  const result: BoardFilters = {
    query: '',
    priority: 'all',
    label: 'all',
    assignee: 'all',
    state: 'all',
    dependency: 'all',
    ...defaults
  };
  const value = (name: string): string | undefined => {
    const candidate = params.get(name);
    return candidate === null ? undefined : candidate;
  };
  const query = value('q') ?? value('query');
  if (query !== undefined) result.query = query;
  for (const field of ['priority', 'label', 'assignee', 'state', 'kind', 'severity', 'reporter', 'resolution'] as const) {
    const candidate = value(field);
    if (candidate !== undefined) result[field] = candidate;
  }
  const dependency = value('dependency');
  if (dependency !== undefined && ['all', 'blocked', 'ready'].includes(dependency)) result.dependency = dependency as BoardFilters['dependency'];
  const releaseKey = releaseParamForURL(options);
  const release = value(releaseKey) ?? value(releaseKey === 'release' ? 'release_id' : 'release');
  if (release !== undefined) {
    if (releaseKey === 'release_id') result.release_id = release;
    else result.release = release;
  }
  return result;
}

/** Naming aliases for callers that describe the same conversion as serialize/parse. */
export const serializeBoardFilters = boardFiltersToSearchParams;
export const parseBoardFilters = boardFiltersFromSearchParams;

export function filterTasks(tasks: Task[], columns: Column[], filters: BoardFilters): Task[] {
  const query = filters.query.trim().toLowerCase();
  const columnById = new Map(columns.map((column) => [column.id, column]));
  return tasks.filter((task) => {
    const column = columnById.get(task.column_id);
    if (
      query &&
      !`${task.key} ${task.title} ${task.description ?? ''} ${task.release?.name ?? ''} ${task.bug?.actual_behavior ?? ''} ${task.bug?.expected_behavior ?? ''} ${task.bug?.reproduction_steps ?? ''} ${task.bug?.environment ?? ''} ${task.bug?.affected_version ?? ''}`
        .toLowerCase()
        .includes(query)
    ) return false;
    if (filters.priority !== 'all' && task.priority !== filters.priority) return false;
    if (filters.state !== 'all' && column?.semantic_state !== filters.state) return false;
    if (!dependencyMatches(task, filters.dependency)) return false;
    if (filters.assignee !== 'all' && actorId(task.assignee) !== filters.assignee) return false;
    if (filters.label !== 'all' && !(task.labels ?? []).some((label) => label.id === filters.label || label.name === filters.label)) {
      return false;
    }
    if (filters.kind && filters.kind !== 'all' && (task.kind || 'task') !== filters.kind) return false;
    if (filters.severity && filters.severity !== 'all') {
      if ((filters.severity === 'untriaged' || filters.severity === 'none') && bugSeverity(task)) return false;
      if (filters.severity !== 'untriaged' && filters.severity !== 'none' && bugSeverity(task) !== filters.severity) return false;
    }
    if (filters.reporter && filters.reporter !== 'all' && bugReporterId(task) !== filters.reporter) return false;
    if (filters.resolution && filters.resolution !== 'all') {
      if ((filters.resolution === 'open' || filters.resolution === 'unresolved' || filters.resolution === 'none') && bugResolution(task)) return false;
      if (filters.resolution !== 'open' && filters.resolution !== 'unresolved' && filters.resolution !== 'none' && bugResolution(task) !== filters.resolution) return false;
    }
    if (!matchesReleaseFilter(task, filters.release ?? filters.release_id)) return false;
    return true;
  });
}

export function sortTasks(tasks: Task[]): Task[] {
  return [...tasks].sort((a, b) => a.position - b.position || a.number - b.number || a.id.localeCompare(b.id));
}

export function nextPosition(tasks: Task[], columnId: string): number {
  const inColumn = tasks.filter((task) => task.column_id === columnId);
  return inColumn.length ? Math.max(...inColumn.map((task) => task.position)) + 1 : 0;
}

export function moveTaskLocal(tasks: Task[], taskId: string, destinationColumnId: string): Task[] {
  const position = nextPosition(tasks, destinationColumnId);
  return tasks.map((task) =>
    task.id === taskId ? { ...task, column_id: destinationColumnId, position, version: task.version + 1 } : task
  );
}

export type TaskOrderingPlacement = 'first' | 'before' | 'between' | 'after' | 'last';

export interface TaskOrderingAnchors {
  before_task_id?: string;
  after_task_id?: string;
  placement: TaskOrderingPlacement;
}

/**
 * Return visible-card anchors for a destination insertion index. The server
 * resolves the gap against the complete column, so hidden cards between the
 * anchors remain undisturbed by filtered-board reorders.
 */
export function taskOrderingAnchors(tasks: Task[], destinationColumnId: string, targetIndex: number, movingTaskId = ''): TaskOrderingAnchors {
  const destination = sortTasks(tasks.filter((task) => task.column_id === destinationColumnId && task.id !== movingTaskId));
  const index = Math.max(0, Math.min(destination.length, Math.trunc(targetIndex)));
  if (index === 0) return { placement: 'first' };
  if (index === destination.length) return { placement: 'last' };
  return {
    after_task_id: destination[index - 1].id,
    before_task_id: destination[index].id,
    placement: 'between'
  };
}

/** Apply a precise reorder to a local snapshot without mutating its input. */
export function reorderTaskLocal(tasks: Task[], taskId: string, destinationColumnId: string, targetIndex: number): Task[] {
  const current = tasks.find((task) => task.id === taskId);
  if (!current) return [...tasks];
  const destination = sortTasks(tasks.filter((task) => task.column_id === destinationColumnId && task.id !== taskId));
  const index = Math.max(0, Math.min(destination.length, Math.trunc(targetIndex)));
  const before = destination[index - 1];
  const after = destination[index];
  let position = 0;
  if (before && after) position = before.position + (after.position - before.position) / 2;
  else if (before) position = before.position + 1;
  else if (after) position = after.position - 1 >= 0 ? after.position - 1 : 0;
  return tasks.map((task) => task.id === taskId
    ? { ...task, column_id: destinationColumnId, position, version: task.version + 1 }
    : task);
}

/**
 * Index at which a dragged card should be inserted, given the vertical
 * midpoints of the cards currently rendered in the target column and the
 * pointer's clientY. Pure so the DOM measuring stays in the component.
 */
export function dropIndexForPointer(cardMidpoints: number[], pointerY: number): number {
  for (let i = 0; i < cardMidpoints.length; i += 1) {
    if (pointerY < cardMidpoints[i]) return i;
  }
  return cardMidpoints.length;
}

export function projectInitials(project: Pick<Project, 'name' | 'key'>): string {
  const words = project.name.trim().split(/\s+/).filter(Boolean);
  if (words.length > 1) return words.slice(0, 2).map((word) => word[0]).join('').toUpperCase();
  return (project.key || project.name).slice(0, 2).toUpperCase();
}

/** Build a bookmarkable task route. Activity is an explicit intent so a
 * later drawer tab can consume the same URL without changing the path. */
export function taskDeepLink(
  projectSlug: string,
  taskReference: string,
  intent: TaskRouteIntent = 'details'
): string {
  const path = `/p/${encodeURIComponent(projectSlug)}/tasks/${encodeURIComponent(taskReference)}`;
  return intent === 'activity' ? `${path}?view=activity` : path;
}

export interface ParsedTaskRoute {
  projectSlug: string;
  taskReference: string;
  intent: TaskRouteIntent;
}

function decodeRoutePart(value: string): string {
  try {
    return decodeURIComponent(value);
  } catch {
    return value;
  }
}

/** Parse task routes defensively for direct navigation and browser history. */
export function parseTaskRoute(
  pathname: string,
  search = '',
  hash = ''
): ParsedTaskRoute | null {
  const match = pathname.match(/^\/p\/([^/]+)\/tasks\/([^/]+)\/?$/);
  if (!match) return null;
  let params: URLSearchParams;
  try {
    params = new URLSearchParams(search.startsWith('?') ? search.slice(1) : search);
  } catch {
    params = new URLSearchParams();
  }
  const requestedIntent = params.get('view') || params.get('intent') || params.get('tab') || hash.replace(/^#/, '');
  return {
    projectSlug: decodeRoutePart(match[1]),
    taskReference: decodeRoutePart(match[2]),
    intent: requestedIntent === 'activity' ? 'activity' : 'details'
  };
}

export function displayEvent(event: { action?: string; type?: string; kind?: string; message?: string | null }): string {
  if (event.message) return event.message;
  const raw = event.action || event.type || event.kind || 'updated task';
  return raw.replace(/[_-]+/g, ' ').replace(/\b\w/g, (letter) => letter.toUpperCase());
}
