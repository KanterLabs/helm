import type { Project } from './types';

export const helmStorageKeys = {
  theme: 'helm.theme',
  lastProject: 'helm.last-project',
  recentProjects: 'helm.recent-projects',
  projectOrder: 'helm.project-order'
} as const;

export type ProjectOrderMode = 'smart' | 'recent' | 'alphabetical';

/** Favorites stay pinned; callers may filter them into a separate section. */
export function orderProjects(
  projects: readonly Project[],
  mode: ProjectOrderMode,
  intelligenceProjectIds: readonly string[] = [],
  recentProjectIds: readonly string[] = []
): Project[] {
  const smart = new Map(intelligenceProjectIds.map((id, index) => [id, index]));
  const recent = new Map(recentProjectIds.map((id, index) => [id, index]));
  return [...projects].sort((left, right) => {
    if (left.favorite !== right.favorite) return left.favorite ? -1 : 1;
    const positions = mode === 'smart' ? smart : mode === 'recent' ? recent : undefined;
    if (positions) {
      const leftPosition = positions.get(left.id) ?? Number.MAX_SAFE_INTEGER;
      const rightPosition = positions.get(right.id) ?? Number.MAX_SAFE_INTEGER;
      if (leftPosition !== rightPosition) return leftPosition - rightPosition;
    }
    return left.name.localeCompare(right.name, undefined, { sensitivity: 'base' }) || left.id.localeCompare(right.id);
  });
}

export const legacyRoadmapStorageKeys = {
  theme: 'roadmap.theme',
  lastProject: 'roadmap.last-project',
  recentProjects: 'roadmap.recent-projects'
} as const;

/** Read the Helm key first, then copy a retained Roadmap value forward. */
export function readMigratedStorage(
  storage: Storage | undefined,
  key: string,
  legacyKey: string
): string | null {
  if (!storage) return null;
  try {
    const current = storage.getItem(key);
    if (current !== null) return current;
    const legacy = storage.getItem(legacyKey);
    if (legacy !== null) storage.setItem(key, legacy);
    return legacy;
  } catch {
    return null;
  }
}

export function loadRecentProjects(
  storage: Storage | undefined,
  key = helmStorageKeys.recentProjects,
  legacyKey = legacyRoadmapStorageKeys.recentProjects
): string[] {
  if (!storage) return [];
  try {
    const parsed = JSON.parse(readMigratedStorage(storage, key, legacyKey) || '[]');
    return Array.isArray(parsed) ? parsed.filter((value): value is string => typeof value === 'string') : [];
  } catch {
    return [];
  }
}

export function rememberProject(
  projectId: string,
  storage: Storage | undefined,
  key = helmStorageKeys.recentProjects,
  legacyKey = legacyRoadmapStorageKeys.recentProjects
): string[] {
  const next = [projectId, ...loadRecentProjects(storage, key, legacyKey).filter((id) => id !== projectId)].slice(0, 6);
  try {
    storage?.setItem(key, JSON.stringify(next));
  } catch {
    // Storage can be disabled by browser policy; in-memory navigation remains usable.
  }
  return next;
}
