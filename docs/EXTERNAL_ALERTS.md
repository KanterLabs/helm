# External alerts

Optional. Off unless an operator turns it on. A person who has agreed can
receive a short alert outside Helm when a review or answer is requested from
them. The in-app inbox and review queue are the record and never depend on
this channel. Nothing here has been used against a live provider. See
[the overhaul plan](HELM_OVERHAUL_RELIABILITY.md#f--let-people-opt-into-one-external-channel)
and the failure inventory in `test/e2e/EXTERNAL_ALERTS_FAILURES.md`.

## Rules

- **One destination.** The operator configures a single HTTPS webhook. People
  cannot supply their own. The only non-HTTPS destination accepted is a
  loopback synthetic provider for testing.
- **Consent.** Each person turns alerts on in **Settings → External alerts**
  after reading where alerts go and what they contain. Agent tokens cannot
  subscribe. Consent covers one destination and one version of the terms. If
  either changes, sending stops for that person until they agree again.
  Each agreement creates a new subscription ID, even at the same destination.
  An older queued request cannot use a renewed grant. Pausing and resuming
  preserve the subscription ID and the time of the original agreement.
- **No subscription, no send.** The delivery intent is written by a database
  trigger in the same transaction as the inbox item, and only for a recipient
  who has a subscription.
- **Minimal payload.** `version`, `event`, `delivery_id`, `occurrence_id`,
  `subscription_id`, `link` and `sent_at`. No task, project, name, email,
  attachment, token or session data. Map `subscription_id` to a person in the
  receiving system. Update that mapping after each new agreement.
- **Checked again before sending.** In the same transaction that marks the
  start of a call, the worker checks the grant ID, destination, terms, pause,
  current project access and work-request inbox preference. The card and
  request must still belong to the recorded project and the request must
  remain open. A failed eligibility check records `suppressed` and a reason.
- **The link grants nothing.** `/alerts/<id>` reaches the normal sign-in
  screen. After sign-in the server confirms the person is the original
  recipient and still has access, then opens the card. Anyone else sees that
  the link is no longer available.

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `HELM_EXTERNAL_ALERTS_ENABLED` | `false` | Master switch. While false no other setting here is read. |
| `HELM_EXTERNAL_ALERTS_WEBHOOK_URL` | none | HTTPS destination. No credentials or fragment in the URL. |
| `HELM_EXTERNAL_ALERTS_SIGNING_KEY_FILE` | none | Owner-only file of 16 to 4096 bytes. Requests carry `X-Helm-Signature: sha256=<HMAC of the body>`. |
| `HELM_EXTERNAL_ALERTS_PROVIDER_IDEMPOTENT` | `false` | Set true only if the provider discards a repeated `Idempotency-Key`. |
| `HELM_EXTERNAL_ALERTS_SYNTHETIC` | `false` | Testing only. Requires an `http` loopback destination. |
| `HELM_EXTERNAL_ALERTS_POLL_INTERVAL` | `15s` | How often the worker looks for due deliveries. |
| `HELM_EXTERNAL_ALERTS_RETRY_BASE` | `30s` | First retry delay. Each later delay is four times longer, up to one hour. |
| `HELM_EXTERNAL_ALERTS_LEASE` | `2m` | How long a worker owns a delivery. At least twice the call timeout. |
| `HELM_EXTERNAL_ALERTS_CALL_TIMEOUT` | `10s` | Limit for one provider request. |

`HELM_PUBLIC_ORIGIN` must be set, because alerts link to it. An invalid setting
leaves the channel off, logs one error and shows **Misconfigured** to
administrators. Helm itself starts normally. The signing key lives outside the
database and is absent from exports, logs and API responses.

## Delivery behavior and limits

- A worker takes a short lease in one transaction, calls the provider with no
  transaction open, then records the result only if it still holds the lease.
  Several Helm processes may share a database. One owns each lease.
- At most five automatic attempts per delivery, counted when the lease is
  taken and kept across restarts. A pass handles at most 25 deliveries.
- `2xx` is delivered. `408`, `425`, `429` and `5xx` are retried. Any other
  status, including a redirect, is a permanent failure. Redirects are never
  followed.
- DNS, connection and TLS failures before the HTTP request can be written
  are safe to retry. Dialing is limited to five seconds or the configured
  call timeout, whichever is shorter.
- A connection handed to HTTP may carry a partial request. A lost response
  or a worker lost after marking a call in flight leaves acceptance unknown.
  With `HELM_EXTERNAL_ALERTS_PROVIDER_IDEMPOTENT=true` Helm retries using
  the same key. Otherwise the result is **Uncertain** and automatic retries
  stop. Check the provider before resending.
- **Cancellation.** Opting out, losing access, resolving the request or
  pausing the channel stops a delivery that has yet to start. A call marked
  in flight can finish and cannot be recalled. Shutdown stops polling and
  drains the worker before closing the database. The worker has its own wait
  budget of the configured call timeout plus eleven seconds, separate from
  listener shutdown. Allow for both when setting a supervisor stop deadline.

## Operations

**Metrics → External alert deliveries** (administrators) shows the channel
state, totals by outcome, each delivery's outcome, reason, attempts, recipient
and card key, and recent audited changes.

- **Pause sending / Resume sending** needs a reason. Pausing keeps the queue.
- **Retry** requeues an exhausted delivery. **Send again** on an uncertain
  delivery asks you to accept that it may arrive twice.
- A person can pause or turn off their own alerts even with the channel off
  or an outdated grant. A personal pause suppresses waiting alerts, including
  alerts queued during the pause. Resume requires a current destination and
  terms on an enabled installation. Agreeing again covers future requests.

## Retention and restore

The overview shows the latest 20 audit entries. Delivery listings default to
50 per page. Those display limits do not expire records. Helm has no automatic
age-based purge for the delivery ledger or alert audit. Protect the database
and backups, monitor their growth and agree on a retention policy with the
provider. Withdrawing consent stops future alerts. It cannot erase provider
copies or change the contents of an existing backup.

1. Before a restore, stop every process using the database and set
   `HELM_EXTERNAL_ALERTS_ENABLED=false` on every instance. Keep the channel
   off while starting the restored copy and verifying the inbox and open work.
2. Set an operator pause with a reason on the restored copy. A backup may
   predate a withdrawal, change of access or accepted call. Reconcile those
   changes, queued deliveries and uncertain sends against the provider's
   records. Preserve delivery keys. Obtain fresh consent for any grant you
   cannot verify. Leave outbound delivery off while any doubt remains.
3. Confirm the destination and terms, then enable the channel with the
   operator pause still in place. Verify **Paused** before resuming. Check
   the first outcomes against the provider and watch for duplicates.

## Rollback drill

1. Pause sending with a reason. Confirm the state reads **Paused** and pending
   counts stop falling.
2. Remove `HELM_EXTERNAL_ALERTS_ENABLED` and restart. No worker starts and no
   request leaves Helm. Subscriptions and queued deliveries remain. The inbox
   and review queue are unaffected.
3. To return, restore the setting and restart, then resume sending. Queued
   deliveries are re-checked and sent.

The rollback floor is a tested build compatible with migrations 046–048.
It must enforce outstanding review decisions, saved Active limits and the
exact subscription grant for each queued send, including with new submissions
disabled. An older writer that ignores these records is unsafe. If no verified
recovery build exists, keep delivery disabled and roll forward. See
[overhaul operations](OVERHAUL_OPERATIONS.md).

## Before any live pilot

Obtain explicit authorization and a named destination. Confirm the provider's
rate limits, payload limit, whether it honors `Idempotency-Key`, and how it
reports an accepted request. Keep the feature off if it cannot support the
behavior above. Run the synthetic journeys first, including the handoff from
a real local agent session to a loopback provider.

```sh
python3 test/e2e/workflow-provider.py /path/to/helm handoff-evidence.json
python3 test/e2e/external-alerts.py /path/to/helm evidence.json
python3 test/e2e/external-alerts-browser.py /path/to/helm artifact-dir
```
