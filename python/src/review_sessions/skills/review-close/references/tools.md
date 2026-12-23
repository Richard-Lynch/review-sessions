# Close a review with the tools

Use these when the client offers the `sessions_*` tools. [The backlog sign-off](../examples/backlog-signoff.json) finishes the fictional audio-guide review from the earlier rounds.

**T1 · Reconcile the record (F1).** Readiness lists every blocker on a revision, the latest by default: decisions not current, open discussions, deferrals, broken links and missing quality evidence.

```json
{"tool": "sessions_read_readiness", "arguments": {"sid": "audio-guide", "revision": 2}}
```

**T2 · Check for intervening edits (F4).** Sign-off binds to one published revision. If a newer revision exists, it is not covered: return to `review-iterate` for it.

```json
{"tool": "sessions_read_history", "arguments": {"sid": "audio-guide", "cursor": 0, "limit": 50}}
```

**T2b · Answer what is still open (F1).** A decision that changed, or was never answered, is not signed around: the reviewer answers it on the revision being closed.

```json
{"tool": "sessions_record_feedback", "arguments": {"sid": "audio-guide", "feedback": {"version": 12, "retry_key": "cleo-q1-r2", "revision": 2, "item_id": "Q1", "choice": "accept"}}}
```

```json
{"tool": "sessions_record_feedback", "arguments": {"sid": "audio-guide", "feedback": {"version": 13, "retry_key": "cleo-e1-r2", "revision": 2, "item_id": "E1", "choice": "accept", "comment": "Two-minute stops read well."}}}
```

**T3 · Record the owner's approval (F3).** Only a human reviewer signs (the owner grants that role), only the latest published revision, and only when every blocker is resolved or carries an approved exception. The server records who signed from their token, when, and a sha256 digest of the manifest of what they signed.

```json
{"tool": "sessions_sign_revision", "arguments": {"sid": "audio-guide", "signoff": {"version": 14, "retry_key": "cleo-sign-r2", "revision": 2, "exceptions": [{"item_id": "E1", "owner": "ada.owner", "reason": "Tracking fields are filled in at kickoff.", "date": "2026-04-30", "scope": "Tracking fields only; the scope is agreed."}, {"item_id": "I1", "owner": "ada.owner", "reason": "Estimates come with the studio booking.", "date": "2026-04-30", "scope": "Tracking fields only."}, {"item_id": "I2", "owner": "ada.owner", "reason": "Captions wait for the accessibility review.", "date": "2026-04-30", "scope": "Captions only; the tour ships without them."}]}}}
```

**T4 · Leave a usable handoff (F5).** Export the signed revision, exactly as signed (feedback written later stays in the live session), as read-only JSON for the next agent, or as one inert HTML page for a person. Both carry the decisions, exceptions, each signature with its own manifest, discussion, quality report and the manifest digest, and list what they omit (private notes).

```json
{"tool": "sessions_export_handover", "arguments": {"sid": "audio-guide", "format": "json", "revision": 2}}
```

```json
{"tool": "sessions_export_handover", "arguments": {"sid": "audio-guide", "format": "html", "revision": 2}}
```

**T5 · Move the workspace (F5).** The workspace package carries the content, published revisions, history and shared feedback to another server. It carries no private notes, no members and no sign-offs: a sign-off stays with the server and revision it was made on (its handover, T4, is the signed record). Imported answers are provenance only: the receiving server never counts them as approval, so the revision is reviewed and signed there again.

```json
{"tool": "sessions_export_package", "arguments": {"sid": "audio-guide"}}
```

## Exceptions

| ID | Rule | Why |
| --- | --- | --- |
| E1 | One exception per blocker you accept, naming the item, an owner who is a session member, a reason, a revisit date and the scope it covers. | The open work keeps an owner after sign-off. |
| E2 | An exception only covers a blocker that really exists on that revision. | An exception cannot pre-approve future gaps. |
| E3 | Decisions not current (`needs_review`, `unanswered`) are re-asked, not excepted, unless the owner explicitly accepts the gap. | A changed decision needs a fresh answer. |
| E4 | List every exception in the handoff with its revisit point. | The receiving owner must see what was knowingly left open. |

## Local approval is not publication

| ID | This review records | It does not |
| --- | --- | --- |
| L1 | The owner's decision on one revision and its exact scope. | Publish the content anywhere, open tracker issues, or change any outside system. |
| L2 | A digest that proves which content was approved. | Authorise a later revision, or any scope outside the manifest. |
| L3 | A read-only handoff for the next owner. | Replace the authorisation the next step needs. Publishing to a tracker, a website or an app is a separate decision with its own approval, made in that system. |

Say this in the sign-off request (prompt P2 of [the handoff checklist](handoff.md)), and give the receiving agent an explicit stop before publication.
