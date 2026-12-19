<svelte:options runes={true} />

<script lang="ts">
  // Personal opt-in to the operator's external alert channel. The section
  // stays hidden unless the operator enabled the channel or this person still
  // has a subscription to withdraw.
  import { onMount } from 'svelte';
  import { externalAlertsApi, type ExternalAlertSubscriptionStatus } from '../../../lib/api/externalAlerts';
  import { friendlyError } from '../../feedback';

  const lifetime = new AbortController();
  let status = $state<ExternalAlertSubscriptionStatus | null>(null);
  let agreed = $state(false);
  let busy = $state(false);
  let error = $state('');

  const subscription = $derived(status?.subscription ?? null);
  const current = $derived(Boolean(subscription?.destination_current));
  const label = $derived(!subscription ? 'Off' : subscription.state === 'paused' ? 'Paused' : !status?.available ? 'Unavailable' : !current ? 'Needs review' : 'On');

  onMount(() => {
    externalAlertsApi.subscription(lifetime.signal).then((result) => { status = result; }).catch(() => { status = null; });
    return () => lifetime.abort();
  });

  async function run(action: () => Promise<ExternalAlertSubscriptionStatus>) {
    if (busy) return;
    busy = true;
    error = '';
    try {
      status = await action();
      agreed = false;
    } catch (failure) {
      error = friendlyError(failure, 'External alerts could not be updated.');
    } finally {
      busy = false;
    }
  }
</script>

{#if status && (status.available || subscription)}
  <section class="settings-section external-alerts" aria-labelledby="external-alerts-heading">
    <div class="settings-section-heading">
      <div>
        <span class="eyebrow">Optional</span>
        <h2 id="external-alerts-heading">External alerts</h2>
        <p>Get a short alert outside Helm when your review or answer is requested. Your inbox keeps working either way.</p>
      </div>
      <span class="external-alerts-state" class:on={label === 'On'}>{label}</span>
    </div>
    {#if error}<div class="inline-alert error" role="alert"><span>!</span>{error}</div>{/if}
    {#if status.available}
      <ul class="external-alerts-terms">
        <li>Alerts go to the destination your administrator configured: <strong>{status.channel.destination}</strong>{status.channel.synthetic ? ' (synthetic test provider)' : ''}.</li>
        <li>An alert says only that work was requested and carries a sign-in link. It never includes the task, project, your name or any attachment.</li>
        <li>Opening the link checks your access again. Alerts stop when you turn this off, mute work requests, or lose access to the project.</li>
        <li>Delivery outside Helm is best effort. An alert can occasionally arrive late, twice or not at all.</li>
      </ul>
    {:else}
      <p class="external-alerts-note">External alerts are switched off on this installation. Nothing is being sent. You can still pause alerts or withdraw your consent.</p>
    {/if}
    {#if subscription && status.available && !current}
      <p class="external-alerts-note" role="status">The destination or terms changed after you agreed. Nothing is sent until you agree again.</p>
    {/if}
    {#if status.available && (!subscription || !current)}
      <label class="external-alerts-consent"><input type="checkbox" bind:checked={agreed} disabled={busy} /><span>I agree to receive these alerts at this destination.</span></label>
    {/if}
    <div class="form-actions">
      {#if subscription}
        <button class="button danger-button" type="button" disabled={busy} onclick={() => run(() => externalAlertsApi.optOut())}>Turn off external alerts</button>
        {#if subscription.state !== 'paused' || (status.available && current)}
          <button class="button quiet-button" type="button" disabled={busy} onclick={() => run(() => externalAlertsApi.setSubscriptionPaused(subscription!.state !== 'paused'))}>{subscription.state === 'paused' ? 'Resume my alerts' : 'Pause my alerts'}</button>
        {/if}
      {/if}
      {#if status.available && (!subscription || !current)}
        <button class="button primary" type="button" disabled={busy || !agreed} onclick={() => run(() => externalAlertsApi.consent(status!.channel.consent_version))}>{subscription ? 'Agree again' : 'Turn on external alerts'}</button>
      {/if}
    </div>
  </section>
{/if}

<style>
  .external-alerts-state { padding: 3px 9px; border: 1px solid var(--border); border-radius: 999px; color: var(--muted); font-size: var(--text-2xs); font-weight: 600; white-space: nowrap; }
  .external-alerts-state.on { border-color: transparent; color: var(--green, #1f7a4d); background: color-mix(in srgb, var(--green, #1f7a4d) 12%, transparent); }
  .external-alerts-terms { display: grid; gap: 6px; margin: 0 0 14px; padding-left: 18px; color: var(--ink-soft); font-size: var(--text-xs); line-height: 1.5; }
  .external-alerts-note { margin: 0 0 14px; color: var(--ink-soft); font-size: var(--text-xs); line-height: 1.5; }
  .external-alerts-consent { display: flex; align-items: flex-start; gap: 8px; margin-bottom: 14px; font-size: var(--text-xs); line-height: 1.45; }
  .external-alerts-consent input { margin-top: 2px; accent-color: var(--accent, #6558d8); }
  .external-alerts .form-actions { flex-wrap: wrap; }
</style>
