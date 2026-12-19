# External alert failure journeys (P33–P36, J21, J22)

Written before the implementation. Run
`python3 test/e2e/external-alerts.py /absolute/path/to/helm .artifacts/overhaul/external-alerts.json`
against a disposable database, real local-auth sessions and the loopback
synthetic provider in that script. No live provider is ever contacted. The
evidence holds counts, states, reason codes, status codes and field names only.
Cookies, passwords, signing keys, delivery identifiers, task text and names
stay in memory.

## Opt-in and destination rules (P33)

* The feature could be on without operator action. With no setting the
  subscription API must report it unavailable, refuse consent and send nothing.
* An intent could be recorded for a person who never subscribed. No
  subscription means no delivery row and no provider request.
* Consent could be implied by an empty or stale request. A missing, false or
  outdated consent must be refused. An agent bearer token must never subscribe.
* The operator could change the destination after consent. A delivery to a
  destination the person did not consent to must be suppressed until they
  consent again.
* A non-HTTPS, credential-bearing or malformed destination could be accepted.
  A bad setting must leave the channel off and the core server running.
* The payload could leak a task title, key, project, name, email, cookie or
  token. It must carry only the documented opaque fields and a link.
* The provider could redirect. A redirect must count as a failure and never be
  followed with the signature.
* A paused subscription or a muted in-app category could still send.

## Durable delivery ownership (P34, J21)

* The inbox item could commit without its delivery intent, or the reverse. Both
  are written by the same transaction as the notification row.
* A broken delivery table could fail the core inbox write.
* Two workers could send the same delivery. Twelve queued deliveries raced by
  two server processes must each reach the provider exactly once.
* A worker could die after the provider accepted the request. A provider that
  honors the delivery key must receive the same key again. Otherwise the
  delivery must become uncertain and must never be resent automatically.
* A worker could die before calling the provider and strand the row forever.
  An expired lease must be recovered.
* A late worker could overwrite the result written by the new lease holder.
* Retries could be unbounded or reset by a restart. Automatic attempts stop at
  five across restarts.
* A provider call could run while a SQLite writer lock is held. A slow provider
  must not delay an unrelated write.
* A provider outage could block or break the in-app inbox.

## Controls and diagnostics (P35, J22)

* Opting out, losing project access, resolving the request or pausing the
  channel could still send. Each must be observed before the provider call and
  recorded as a suppression with its reason.
* The operator switch could discard the queue. Pausing and disabling must keep
  pending deliveries and resume them later.
* A non-administrator could read deliveries, retry or pause the channel.
* Retry could resend a delivered or suppressed item, or resend an uncertain one
  without the operator acknowledging the duplicate risk. Each retry and switch
  change must leave an audit record.
* A deep link could grant access. Opening it must require a real session, the
  original recipient and current project access. Anyone else gets the same 404.
* Diagnostics could expose task text or provider credentials.

## Provider qualification (P36)

* The provider goes offline and comes back. Deliveries wait, then arrive once.
* Rollback: remove the setting and restart. Nothing is sent, the queue and
  subscriptions remain, the inbox works, and re-enabling resumes delivery.

## Producer coverage

The outage and ownership journeys write one `work_requests` row and its
`work.requested` inbox rows in a single transaction on the disposable
database. The notification trigger creates the delivery intent. The companion
`workflow-provider.py` journey uses a real agent session and handoff API,
injects a failed receipt, repeats the successful handoff and checks that
exactly one signed alert reaches the loopback provider.

## Review regressions

- A non-idempotent provider may be unreachable during TCP setup, reject TLS or stall the handshake. Those failures occur before a webhook can be sent and must enter bounded retry. A lost response after the provider has read the signed body must become uncertain with exactly one provider call.
- A queue held by the operator may contain an old grant. Changing the destination, renewing consent or deleting and re-subscribing must never authorize older work. A pause-only request preserves the original subscription ID and grant time. A pause works even when the feature is off or the stored terms are stale. Resuming must still check the current destination and terms.
- A card can move after an intent was recorded. Recheck its current project and its request before sending or opening its link. A stale lease or a consent update between claim and authorization cannot authorize a call.
- The shared listener shutdown budget can expire before a slow successful response. Deliver once to a delayed loopback provider, send SIGTERM and verify the process records the accepted result before closing the database.
- Simulate the TLS peer only on a local socket. Never write identifiers, secrets, accepted request bodies, signatures or user text to evidence.
