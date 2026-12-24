# Run a round with the tools

Use these when the client offers the `sessions_*` tools. [Backlog round two](../examples/backlog-round-2.json) walks through the same calls with fictional data.

**T1 · Read before writing (I1).** Read the session, then the feedback since your last cursor. The shared stream and your own private notes are separate streams with their own cursors. Follow `next_cursor` while it is set; it is `null` on the last page. Then keep the `seq` of the last event you read and pass it as `cursor` next time, so you read only what is new instead of rereading everything.

```json
{"tool": "sessions_get_session", "arguments": {"sid": "audio-guide"}}
```

```json
{"tool": "sessions_read_feedback", "arguments": {"sid": "audio-guide", "scope": "shared", "cursor": 0, "limit": 50}}
```

**T2 · Capture intent (I2).** A choice and its comment go in one call, so they are recorded together or not at all. An anchor quotes the exact text, counted in Unicode code points with the end excluded, on the revision you answer. Only a human owner or reviewer records a choice; an agent comments.

```json
{"tool": "sessions_record_feedback", "arguments": {"sid": "audio-guide", "feedback": {"version": 8, "retry_key": "cleo-e1-r1", "revision": 1, "item_id": "E1", "choice": "change", "comment": "Keep each stop under two minutes, not three.", "anchor": {"field": "scope", "start": 0, "end": 9, "quote": "Six stops"}}}}
```

**T3 · Reply, edit or keep a note private (I2, I3).** Reply to a thread with a plain comment. Only the author edits, archives or shares their own comment, by its `comment_id`. A private note is seen only by you until you share it, which copies it into the shared stream; once shared, the note itself no longer changes (edit its shared copy). Writing a note leaves no trace for anyone else: no new session version, no history entry. To edit, archive or share a note, send `notes_seq`, the number of events in your private stream when you read it (`0` for none); adding a note may omit it. A stale `notes_seq` is refused with a 409: read your notes again first.

```json
{"tool": "sessions_record_feedback", "arguments": {"sid": "audio-guide", "feedback": {"version": 9, "retry_key": "agent-e1-reply", "revision": 1, "item_id": "E1", "comment": "Changed in revision 2: each stop is now under two minutes."}}}
```

**T4 · Revise and publish (I4).** Edit the draft with commands, then publish a new revision. The earlier revision and every answer to it stay in history.

```json
{"tool": "sessions_change_session", "arguments": {"sid": "audio-guide", "version": 10, "retry_key": "agent-e1-acceptance", "command": {"action": "patch_item", "data": {"id": "E1", "acceptance": ["Six stops, each under two minutes."]}}}}
```

```json
{"tool": "sessions_apply_action", "arguments": {"sid": "audio-guide", "action": "publish", "version": 11, "retry_key": "audio-guide-publish-2"}}
```

**T5 · Explain the change in terms of the decision (I4).** Impacts compare each answered decision, and what it cites, with the new revision. Each change carries `before`, `after` and a plain-language `reason`. A long value is clipped and flagged `truncated`; read the whole record with `sessions_get_record`. An impact lists at most 50 changes: when its `changes_omitted` is above zero, read the cited records with `sessions_get_record` for the rest.

```json
{"tool": "sessions_read_impacts", "arguments": {"sid": "audio-guide", "status": "needs_review"}}
```

```json
{"tool": "sessions_get_record", "arguments": {"sid": "audio-guide", "record_id": "E1", "revision": 2}}
```

## Read the impact

| ID | Status | What to do |
| --- | --- | --- |
| M1 | `current` | The answer still applies. Say so and do not ask again. |
| M2 | `needs_review` | Show the earlier answer as history and the `reason`, then ask for this decision only. |
| M3 | `unanswered` | Nobody has decided it yet on any revision. Ask it as new. |
| M4 | `retired` | The answered record is gone. Say what replaced it, if anything. |
| M5 | `unresolved_baseline` | The answered revision is unavailable. Present the current text in full and ask afresh. |

## Check quality before the next request (I5)

| ID | Check | Tool |
| --- | --- | --- |
| Q1 | No decision is left `needs_review` or `unanswered` without a request. | `sessions_read_impacts` |
| Q2 | Every link points at a record in the same revision. | `sessions_read_readiness`, blockers of kind `link` |
| Q3 | Every item has its scope, acceptance and proof evidence. | `sessions_read_readiness`, blockers of kind `quality` |
| Q4 | Each `discuss` or `defer` has an owner and a next check. | `sessions_read_readiness`, blockers of kind `open` and `deferred` |
| Q5 | A rejected write was recovered, not lost. | `sessions_list_recoveries` |

If a write returns a version conflict, read the session again and reapply the same change to the new version under its original `retry_key`: it commits once and settles the copy kept under `sessions_list_recoveries`. If the change now differs, send it with a new `retry_key` and drop the old kept copy with `sessions_dismiss_recovery`. If a write returns "Retry key was used with different input", a write under that key already committed: read the session before any new write, and if your change is there it landed. Resend with the same key only the input exactly as the committed attempt sent it, `version` included; a new `retry_key` is only for a different change. Never resend an old answer to a newer revision: answer the revision you read.
