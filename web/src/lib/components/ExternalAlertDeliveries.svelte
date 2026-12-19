<svelte:options runes={true} />

<script lang="ts">
  // Restricted Operations view of the optional external alert channel. It is
  // absent while the operator has never enabled the channel and nothing is
  // queued. Rows name a card by key only; task text never appears here.
  import { onMount } from 'svelte';
  import { externalAlertsApi, type ExternalAlertDelivery, type ExternalAlertOutcome, type ExternalAlertOverview } from '../api/externalAlerts';
  import { requestConfirm } from '../../app/dialogs';
  import { friendlyError } from '../../app/feedback';

  const outcomes: ExternalAlertOutcome[] = ['pending', 'delayed', 'sending', 'delivered', 'suppressed', 'uncertain', 'exhausted'];
  const stateLabels = { disabled: 'Disabled', misconfigured: 'Misconfigured', active: 'Active', paused: 'Paused' };
  const actions: Record<string, string> = {
    'channel.pause': 'paused sending', 'channel.resume': 'resumed sending', 'delivery.retry': 'retried a delivery',
    'subscription.consent': 'gave consent', 'subscription.remove': 'withdrew consent',
    'subscription.pause': 'paused personal alerts', 'subscription.resume': 'resumed personal alerts'
  };
  const lifetime = new AbortController();
  let overview = $state<ExternalAlertOverview | null>(null);
  let deliveries = $state<ExternalAlertDelivery[]>([]);
  let filter = $state('');
  let reason = $state('');
  let busy = $state(false);
  let error = $state('');
  let requestId = 0;

  const total = $derived(overview ? outcomes.reduce((sum, outcome) => sum + (overview!.counts[outcome] ?? 0), 0) : 0);
  const visible = $derived(Boolean(overview && (overview.channel.state !== 'disabled' || total > 0 || overview.subscriptions > 0)));
  const paused = $derived(overview?.channel.state === 'paused');
  const title = (value: string) => value.charAt(0).toUpperCase() + value.slice(1);
  const when = (value: string) => new Date(value).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });

  async function load() {
    const current = ++requestId;
    try {
      const [nextOverview, page] = await Promise.all([externalAlertsApi.overview(lifetime.signal), externalAlertsApi.deliveries(filter, lifetime.signal)]);
      if (current !== requestId) return;
      overview = nextOverview;
      deliveries = page.data;
      error = '';
    } catch (failure) {
      if (current === requestId && !lifetime.signal.aborted && overview) error = friendlyError(failure, 'Delivery status could not be loaded.');
    }
  }

  async function act(action: () => Promise<unknown>, fallback: string) {
    if (busy) return;
    busy = true;
    error = '';
    try {
      await action();
    } catch (failure) {
      error = friendlyError(failure, fallback);
    } finally {
      busy = false;
      await load();
    }
  }

  async function retry(delivery: ExternalAlertDelivery) {
    if (delivery.duplicate_risk && !await requestConfirm({
      title: 'Send this alert again?',
      message: 'The provider may already have accepted this alert. Sending again can deliver it twice.',
      confirmLabel: 'Send again'
    })) return;
    await act(() => externalAlertsApi.retry(delivery.id, delivery.duplicate_risk), 'The delivery could not be retried.');
  }

  async function toggle() {
    const next = !paused;
    await act(async () => { await externalAlertsApi.setPaused(next, reason.trim()); reason = ''; }, 'The channel could not be changed.');
  }

  onMount(() => {
    void load();
    const timer = setInterval(() => { if (document.visibilityState === 'visible' && !busy) void load(); }, 4000);
    return () => { clearInterval(timer); lifetime.abort(); };
  });
</script>

{#if visible && overview}
  <section class="external-alert-ops" aria-labelledby="external-alert-ops-heading">
    <div class="ops-heading">
      <div>
        <h2 id="external-alert-ops-heading">External alert deliveries</h2>
        <p>Optional outbound alerts for work requests. The in-app inbox does not depend on this channel.</p>
      </div>
      <div class="ops-state">
        <span class={`ops-pill ${overview.channel.state}`}>{stateLabels[overview.channel.state]}</span>
        <button class="button quiet-button compact-button" type="button" disabled={busy} onclick={() => load()}>Refresh</button>
      </div>
    </div>
    {#if error}<div class="inline-alert error" role="alert"><span>!</span>{error}</div>{/if}
    {#if overview.channel.state === 'misconfigured'}
      <div class="inline-alert error" role="alert"><span>!</span>Nothing is being sent: {overview.channel.problem || 'a setting is invalid'}.</div>
    {/if}
    <dl class="ops-facts">
      <div><dt>Destination</dt><dd>{overview.channel.destination || 'Not configured'}{#if overview.channel.synthetic} · Synthetic provider{/if}</dd></div>
      <div><dt>Subscribers</dt><dd>{overview.subscriptions}</dd></div>
      <div><dt>Oldest waiting</dt><dd>{overview.oldest_waiting_seconds ? `${Math.ceil(overview.oldest_waiting_seconds / 60)} min` : 'None'}</dd></div>
      <div><dt>Repeat protection</dt><dd>{overview.channel.provider_idempotent ? 'Provider discards repeats' : 'None: an interrupted send becomes uncertain'}</dd></div>
    </dl>
    <div class="ops-counts" role="group" aria-label="Filter deliveries by outcome">
      <button type="button" class:active={filter === ''} aria-pressed={filter === ''} onclick={() => { filter = ''; void load(); }}>All {total}</button>
      {#each outcomes as outcome}
        <button type="button" class:active={filter === outcome} aria-pressed={filter === outcome} onclick={() => { filter = outcome; void load(); }}>{title(outcome)} {overview.counts[outcome] ?? 0}</button>
      {/each}
    </div>
    {#if deliveries.length}
      <div class="ops-table">
        <table>
          <thead><tr><th scope="col">Outcome</th><th scope="col">Reason</th><th scope="col">Attempts</th><th scope="col">Recipient</th><th scope="col">Card</th><th scope="col">Updated</th><th scope="col"><span class="sr-only">Actions</span></th></tr></thead>
          <tbody>
            {#each deliveries as delivery (delivery.id)}
              <tr>
                <td><span class={`ops-pill ${delivery.outcome}`}>{title(delivery.outcome)}</span></td>
                <td>{#if delivery.reason}<code>{delivery.reason}</code>{:else}—{/if}{#if delivery.last_status} · HTTP {delivery.last_status}{/if}</td>
                <td>{delivery.attempts} of {delivery.max_attempts}</td>
                <td>{delivery.recipient_name || 'Removed'}</td>
                <td>{delivery.task_key || '—'}</td>
                <td>{when(delivery.updated_at)}</td>
                <td>{#if delivery.retryable}<button class="button quiet-button compact-button" type="button" disabled={busy} onclick={() => retry(delivery)}>{delivery.duplicate_risk ? 'Send again' : 'Retry'}</button>{/if}</td>
              </tr>
            {/each}
          </tbody>
        </table>
      </div>
    {:else}
      <p class="ops-empty">No deliveries{filter ? ` are ${filter}` : ' yet'}.</p>
    {/if}
    {#if overview.channel.state === 'active' || paused}
      <form class="ops-switch" onsubmit={(event) => { event.preventDefault(); void toggle(); }}>
        <label>Reason<input type="text" bind:value={reason} maxlength={500} disabled={busy} placeholder={paused ? 'Why sending can resume' : 'Why sending should stop'} /></label>
        <button class={paused ? 'button primary' : 'button danger-button'} type="submit" disabled={busy || !reason.trim()}>{paused ? 'Resume sending' : 'Pause sending'}</button>
      </form>
      <p class="ops-hint">Pausing stops new sends and keeps the queue. A send already in progress cannot be recalled.</p>
    {/if}
    {#if overview.audit.length}
      <h3>Recent changes</h3>
      <ul class="ops-audit">
        {#each overview.audit as entry}
          <li><time datetime={entry.created_at}>{when(entry.created_at)}</time> {entry.actor_name || 'Someone'} {actions[entry.action] || entry.action}{#if entry.detail && entry.action.startsWith('channel.')}: {entry.detail}{/if}</li>
        {/each}
      </ul>
    {/if}
  </section>
{/if}

<style>
  .external-alert-ops { display: grid; gap: 14px; margin-top: 24px; padding: 20px; border: 1px solid var(--border); border-radius: 13px; background: var(--surface); }
  .ops-heading { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; flex-wrap: wrap; }
  .ops-heading h2 { margin: 0; font: 600 var(--text-lg) var(--font-sans); }
  .ops-heading p, .ops-hint, .ops-empty { margin: 4px 0 0; color: var(--muted); font-size: var(--text-xs); line-height: 1.45; }
  .ops-state { display: flex; align-items: center; gap: 8px; }
  .ops-pill { display: inline-block; padding: 2px 8px; border: 1px solid var(--border); border-radius: 999px; color: var(--ink-soft); font-size: var(--text-2xs); font-weight: 600; white-space: nowrap; }
  .ops-pill.active, .ops-pill.delivered { border-color: transparent; color: var(--green, #1f7a4d); background: color-mix(in srgb, var(--green, #1f7a4d) 12%, transparent); }
  .ops-pill.exhausted, .ops-pill.misconfigured, .ops-pill.uncertain { border-color: transparent; color: var(--red); background: var(--red-soft); }
  .ops-facts { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 10px; margin: 0; }
  .ops-facts dt { color: var(--muted); font-size: var(--text-2xs); }
  .ops-facts dd { margin: 2px 0 0; font-size: var(--text-xs); overflow-wrap: anywhere; }
  .ops-counts { display: flex; flex-wrap: wrap; gap: 6px; }
  .ops-counts button { padding: 4px 9px; border: 1px solid var(--border); border-radius: 999px; color: var(--ink-soft); background: transparent; font-size: var(--text-2xs); }
  .ops-counts button.active { border-color: var(--accent); color: var(--ink); }
  .ops-table { overflow-x: auto; }
  table { width: 100%; border-collapse: collapse; font-size: var(--text-xs); }
  th, td { padding: 7px 8px; border-bottom: 1px solid var(--border); text-align: left; white-space: nowrap; }
  th { color: var(--muted); font-size: var(--text-2xs); font-weight: 600; }
  .ops-switch { display: flex; align-items: flex-end; gap: 10px; flex-wrap: wrap; }
  .ops-switch label { display: grid; flex: 1 1 240px; gap: 4px; color: var(--muted); font-size: var(--text-2xs); }
  .ops-switch input { min-height: 34px; padding: 6px 9px; border: 1px solid var(--border); border-radius: 8px; color: var(--ink); background: var(--surface); font-size: var(--text-xs); }
  h3 { margin: 4px 0 0; font-size: var(--text-xs); }
  .ops-audit { display: grid; gap: 4px; margin: 0; padding: 0; list-style: none; color: var(--ink-soft); font-size: var(--text-xs); }
  .ops-audit time { color: var(--muted); }
</style>
