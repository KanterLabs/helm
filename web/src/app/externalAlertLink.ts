// An external alert carries an opaque /alerts/<id> link and nothing about the
// card. After the normal session gate the server re-authorizes the signed-in
// person, and only then is the link exchanged for the card's own route.
import { externalAlertsApi } from '../lib/api/externalAlerts';
import { toast } from './feedback';

const pattern = /^\/alerts\/([0-9a-f]{32})\/?$/;

export function isExternalAlertLocation(): boolean {
  return pattern.test(window.location.pathname);
}

export async function resolveExternalAlertLink(): Promise<void> {
  const match = window.location.pathname.match(pattern);
  if (!match) return;
  let target = '/';
  try {
    const link = await externalAlertsApi.link(match[1]);
    // Only a same-origin application route is ever followed.
    if (/^\/p\/[^/]+\/tasks\/[^/]+$/.test(link.path)) target = link.path;
  } catch {
    // Revoked, resolved-and-removed and foreign links all look the same.
  }
  if (window.location.pathname.match(pattern)?.[1] !== match[1]) return;
  window.history.replaceState({}, '', target);
  if (target === '/') toast('error', 'This alert link is no longer available.');
}
