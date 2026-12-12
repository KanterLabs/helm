export function toInputDate(value?: string | null): string {
  if (!value) return '';
  const normalized = value.trim();
  const datePart = normalized.match(/^(\d{4}-\d{2}-\d{2})(?:$|[T ])/);
  if (datePart) return datePart[1];
  const date = new Date(normalized);
  if (Number.isNaN(date.getTime())) return value.slice(0, 10);
  return date.toISOString().slice(0, 10);
}

export function dateToIso(value: string): string | null {
  const normalized = value.trim();
  if (!normalized) return null;
  // Due dates are day-oriented in the UI; use the end of the UTC day so a
  // task remains due throughout the date selected by the user.
  return `${normalized}T23:59:59Z`;
}

export function isOverdue(value?: string | null): boolean {
  if (!value) return false;
  const due = new Date(value);
  return !Number.isNaN(due.getTime()) && due.getTime() < Date.now();
}

export function isDueSoon(value?: string | null): boolean {
  if (!value) return false;
  const due = new Date(value);
  if (Number.isNaN(due.getTime())) return false;
  const now = Date.now();
  return due.getTime() >= now && due.getTime() <= now + 1000 * 60 * 60 * 24 * 7;
}

export function formatDate(value?: string | null): string {
  if (!value) return '';
  const normalized = value.trim();
  const datePart = normalized.match(/^(\d{4}-\d{2}-\d{2})(?:$|[T ])/);
  const date = datePart ? new Date(`${datePart[1]}T00:00:00Z`) : new Date(normalized);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' }).format(date);
}

export function formatRelative(value?: string | null): string {
  if (!value) return '';
  const time = new Date(value).getTime();
  if (Number.isNaN(time)) return '';
  const minutes = Math.round((time - Date.now()) / 60000);
  const absolute = Math.abs(minutes);
  if (absolute < 1) return 'just now';
  if (absolute < 60) return `${absolute}m ${minutes < 0 ? 'ago' : 'from now'}`;
  const hours = Math.round(absolute / 60);
  if (hours < 24) return `${hours}h ${minutes < 0 ? 'ago' : 'from now'}`;
  const days = Math.round(hours / 24);
  if (days < 7) return `${days}d ${minutes < 0 ? 'ago' : 'from now'}`;
  return formatDate(value);
}
