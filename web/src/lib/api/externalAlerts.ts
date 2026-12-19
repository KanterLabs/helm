// Optional external alerts. Kept apart from the in-app notification client:
// the channel is off by default and nothing else depends on it.
import type { Collection } from '../types';
import { key, pathWithQuery, request } from './client';

export type ExternalAlertChannel = {
  state: 'disabled' | 'misconfigured' | 'active' | 'paused';
  destination: string;
  consent_version: number;
  payload_fields: string[];
  synthetic: boolean;
  provider_idempotent?: boolean;
  max_attempts?: number;
  problem?: string;
};

export type ExternalAlertSubscriptionStatus = {
  available: boolean;
  channel: ExternalAlertChannel;
  subscription: null | {
    id: string;
    state: 'active' | 'paused';
    consent_version: number;
    consented_at: string;
    updated_at: string;
    destination_current: boolean;
  };
};

export type ExternalAlertOutcome = 'pending' | 'delayed' | 'sending' | 'delivered' | 'suppressed' | 'uncertain' | 'exhausted';

export type ExternalAlertDelivery = {
  id: string;
  outcome: ExternalAlertOutcome;
  reason: string;
  attempts: number;
  max_attempts: number;
  next_attempt_at?: string;
  last_status?: number;
  recipient_name: string;
  task_key?: string;
  retryable: boolean;
  duplicate_risk: boolean;
  created_at: string;
  updated_at: string;
  finished_at?: string;
};

export type ExternalAlertOverview = {
  channel: ExternalAlertChannel;
  counts: Record<ExternalAlertOutcome, number>;
  subscriptions: number;
  oldest_waiting_seconds: number;
  audit: Array<{ action: string; actor_name: string; delivery_id?: string; detail: string; created_at: string }>;
};

const subscription = '/external-alerts/subscription';
const operations = '/admin/external-alerts';
// These reads are optional chrome and must never mark the app offline.
const quiet = { suppressNetworkUnavailable: true, preserveOfflineSnapshotsOnError: true };

export const externalAlertsApi = {
  subscription: (signal?: AbortSignal) => request<ExternalAlertSubscriptionStatus>(subscription, { signal, ...quiet }),
  consent: (consentVersion: number) => request<ExternalAlertSubscriptionStatus>(subscription, {
    method: 'PUT', body: { consent: true, consent_version: consentVersion }, idempotencyKey: key()
  }),
  setSubscriptionPaused: (paused: boolean) => request<ExternalAlertSubscriptionStatus>(subscription, {
    method: 'PUT', body: { paused }, idempotencyKey: key()
  }),
  optOut: () => request<ExternalAlertSubscriptionStatus>(subscription, { method: 'DELETE', idempotencyKey: key() }),
  link: (id: string) => request<{ path: string; request_state: string }>(`/external-alerts/links/${encodeURIComponent(id)}`, quiet),
  overview: (signal?: AbortSignal) => request<ExternalAlertOverview>(operations, { signal, ...quiet }),
  deliveries: (outcome: string, signal?: AbortSignal) =>
    request<Collection<ExternalAlertDelivery>>(pathWithQuery(`${operations}/deliveries`, { outcome, limit: 50 }), { signal, ...quiet }),
  setPaused: (paused: boolean, reason: string) => request<ExternalAlertOverview>(`${operations}/channel`, {
    method: 'PUT', body: { paused, reason }, idempotencyKey: key()
  }),
  retry: (id: string, acknowledgeDuplicateRisk: boolean) =>
    request<ExternalAlertDelivery>(`${operations}/deliveries/${encodeURIComponent(id)}/retry`, {
      method: 'POST', body: { acknowledge_duplicate_risk: acknowledgeDuplicateRisk }, idempotencyKey: key()
    })
};
