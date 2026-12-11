# Agent admission failure inventory

The synthetic acceptance tests exercise the HTTP API on temporary loopback
servers. The upgrade scenario uses the same isolated SQLite database with the
pre-change and candidate binaries. No network account or fixture token is saved.

| Failure | Evidence in `result.json` |
| --- | --- |
| Two agents race for the fifth slot and both win, or valid work is denied | Concurrent responses resolve to one admission and one capacity conflict, with Active increasing from four to five. |
| A denial leaves a task, work snapshot, comment, or event behind | Exactly one new task appears in the race. A subsequent full-capacity denial preserves project task rows and associated event, comment, checklist, and work counts. |
| An idempotent retry creates another task, republishes events, or returns inconsistent admission data | The winning admission replays the same data and the database counts remain unchanged. |
| Two sessions of one agent cannot start or resume distinct tasks in the same project | Both live assignments remain independently addressable, including the first while the second is selected, resumed and completed. |
| A session can take a second task, mutate another session's task, or recover a live card | The API denies session reuse, duplicate ownership, cross-session completion and a credential without read access learning details. Refusals preserve all project rows. |
| Concurrency breaks the project limit, leaks another project's work or prevents a project from reopening | Five sessions of one agent fill the board. A sixth is refused, the other project is unchanged and the archived project can be restored with its cards intact. |
| Recovering a stale Active card consumes a sixth slot or leaves the prior session in control | Recovery admits the original card at five of five, creates no new task and fences subsequent renewals from the prior session. |
| A pre-change project loses or rewrites data when the new server starts over capacity | Six existing Active cards remain visible, and task, claim, comment, progress, checklist and event rows match across the restart. |
| Capacity blocks reordering or exit, or a normal human board operation bypasses the cap | A same-column reorder succeeds at six. Reorders into Active fail above and at capacity. Creating or updating into Active also fails at capacity. Normal transitions reopen a slot. |

```bash
python3 test/e2e/agent-admission.py \
  --baseline-binary /path/to/pre-change/helm \
  --binary /path/to/candidate/helm \
  --output .artifacts/agent-admission
```

Build the binaries separately from the corresponding revisions. Use a fresh
output directory. The test writes only sanitized assertions, counters,
response statuses and codes, and binary checksums to `result.json`.
