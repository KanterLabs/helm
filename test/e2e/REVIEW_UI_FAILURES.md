# Review interaction failure journeys

Written before the review UI. Covers P16, P17 and the browser half of J06, J09, J10, J11, J12 plus administrator recovery.

Run `test/e2e/review-ui.sh` against a disposable local-auth server with `HELM_AGENT_WORKFLOW_V2=true`. The journeys are in `web/e2e/review-workflow.spec.ts`. Every human is a separately authenticated synthetic member. The agent is a real token admitted through the public API and then discarded. Save only reason codes, action lists, versions, counts and synthetic screenshots. Passwords, cookies, bearer values, sessions and fences stay in memory and are fingerprinted for the final scrub.

## Reaching the request (J06, P16)

* The bell item could open a generic drawer, a different card, a card the member may no longer read, or nothing on a phone. A deep link could expand the wrong row or lose the request after sign-in.
* A stopped worker could leave a live claim, so the reviewer sees "claimed by" and no decision. The queue could offer a generic claim or pickup beside the decision.
* Evidence could be hidden, rendered as a link the reviewer cannot copy, or silently absent. Missing evidence must be stated.
* The browser could invent the reason or the buttons from old `agent_work` data and disagree with `work_status`. An older server without `work_status` must still show the legacy controls.

## Deciding (J09)

* Accept could complete without naming the reviewer, or name the assignee or the agent. A bug could be accepted without a resolution.
* Request changes could send blank feedback, block without the feedback, or post feedback without blocking.
* Return to Ready, Backlog, Continue and Cancel could be offered when the server did not permit them, or go without a required reason.
* A required open checklist item or unmet prerequisite could still be acceptable from the browser, or be refused with no explanation of what to fix.
* The row could vanish before the server confirms, or stay after it did. Focus could fall to the page body after the row leaves.

## Conflicts and drafts (J10)

* Two reviewers decide at once. The loser's click could overwrite the outcome, show a raw error, or discard typed feedback. The loser must see who decided and what.
* The task is edited during review. The stale version could be accepted without a conscious recheck. The draft could be cleared by the background refresh, a reload, or the refresh action.
* A reply is lost after commit. A retry could mint a new key and decide twice. An edited draft must not reuse the old key. After bounded retries the reviewer needs a way to check what was saved.
* Access is revoked mid-review. The decision must not be recorded and the draft must not be shown to the next person who signs in on that browser.
* A bulk move could bypass the open request and leave the queue showing a request that no longer applies.

## Queue, bell and history (J11, P17)

* A card with a blocker, a question and an expired claim could appear three times. The primary reason could differ between the queue, the board badge and the drawer.
* Muting work requests could still deliver, or could hide the row from the queue. Unmuting must not replay old occurrences. A second request on the same card must alert again exactly once.
* A decision made elsewhere could leave a stale row until manual refresh.
* Estimated acceptances could be presented as recorded decisions, or the recorded count could be merged into the estimate.

## Waiting, legacy and recovery (J12)

* Answering a question could take the claim, or require one. The answer box could accept a blank answer.
* A held legacy handoff could look like a normal review and offer Accept, or be invisible. Conversion and recovery must need a reason and the expected claim generation.
* An ordinary member could see or use the administrator recovery controls. A renewed claim must defeat an outdated intervention and keep the administrator's typed reason.
* On a 390 px phone the decision controls could overflow, sit under the navigation, or be unreachable by keyboard.

## Interrupted decisions and account changes (J06, J10, J12 integration)

* A direct Accept, Ready or Backlog click has no editor of its own. A lost reply could replay the action of a different open editor, use a newer version or silently generate a second key. Compare the key, If-Match and exact request body in memory against the first attempt.
* A network drop before the server receives feedback leaves the request open. A read of that unchanged request proves nothing about the pending write. Changing the action, editing feedback, reloading or exhausting retries could lose the operation or send a different one. Recheck must be read-only, then the same attempt can be retried.
* A dropped response after a commit can remove the card from the queue. A reload on the same link must recover the pending decision even when the live request ID or claim generation has disappeared. Only attribute a matching request or generation, action, actor and feedback to this reviewer.
* A second reviewer might record the same action while the first has an ambiguous outcome. A stale retry could show a false confirmation, discard the first person's text, or overwrite the winning decision. Show the recorded reviewer and keep the losing draft.
* An administrator could mistake an earlier recovery for the current one. Confirm a lost recovery reply against the exact original claim generation, including after a reload.
* A signed-out visitor opening a review link must see no task data before local authentication and reach the requested row afterwards. The external alert resolver still owns opaque alert links. Explicit sign-out must erase every review draft and retry from this tab, including closed rows, before another person signs in.
