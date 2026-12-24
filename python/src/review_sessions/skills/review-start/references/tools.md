# Start a review with the tools

Use these when the client offers the `sessions_*` and `review_*` tools. Each call carries your bearer token; the server decides who you are, so never put an actor in the arguments. Every write takes the session `version` you last read and a fresh `retry_key`. After a timeout, resend the same key with the same input exactly as you sent it, `version` included and a free-form value's keys (such as an item's `custom`) in the same order: a retry has one effect.

**T1 · Check for an existing session (S1).** List the sessions you can see before creating one.

```json
{"tool": "sessions_list_sessions", "arguments": {"limit": 20}}
```

**T2 · Create the draft (S3).** Send the content from [the template](../templates/session.json) or [backlog round one](../examples/backlog-round-1.json). The result's `id` and `version` drive every later call.

```json
{"tool": "sessions_create_session", "arguments": {"retry_key": "audio-guide-create", "content": {"title": "Gallery audio guide: first season", "cards": [{"id": "Q1", "title": "Which tour ships first?"}]}}}
```

**T2b · Add the drafted items (S3).** Items are added one command at a time, children before the epic that lists them, so every link resolves. Use [the item template](../templates/items.json).

```json
{"tool": "sessions_change_session", "arguments": {"sid": "audio-guide", "version": 1, "retry_key": "audio-guide-add-i1", "command": {"action": "add_item", "data": {"id": "I1", "kind": "issue", "title": "Record the six stops", "size": "M"}}}}
```

```json
{"tool": "sessions_change_session", "arguments": {"sid": "audio-guide", "version": 2, "retry_key": "audio-guide-add-i2", "command": {"action": "add_item", "data": {"id": "I2", "kind": "issue", "title": "Caption each stop", "size": "M"}}}}
```

```json
{"tool": "sessions_change_session", "arguments": {"sid": "audio-guide", "version": 3, "retry_key": "audio-guide-add-e1", "command": {"action": "add_item", "data": {"id": "E1", "kind": "epic", "title": "Six-stop tour", "scope": "Six stops of three minutes each.", "children": ["I1", "I2"]}}}}
```

**T3 · Add the reviewers (S1).** The session's owner changes membership. When an agent opens the review it is the owner, and it may grant roles only to humans the server knows: never to itself or another agent. It may give a role to a human who has none, raise a reader to reviewer, editor or owner, or raise an editor to owner. It cannot change a reviewer's or an owner's role, and it cannot remove anyone: roles are not a ladder (an editor cannot decide or sign, an owner cannot sign), so those changes need a human owner. Only a human reviewer decides with the owner and signs. Roles are `owner`, `editor`, `reviewer` and `reader`.

```json
{"tool": "sessions_change_session", "arguments": {"sid": "audio-guide", "version": 4, "retry_key": "audio-guide-member-cleo", "command": {"action": "member", "data": {"id": "cleo.reviewer", "role": "reviewer"}}}}
```

```json
{"tool": "sessions_change_session", "arguments": {"sid": "audio-guide", "version": 5, "retry_key": "audio-guide-member-ada", "command": {"action": "member", "data": {"id": "ada.owner", "role": "editor"}}}}
```

**T4 · Fix a draft field (S3).** Content edits are commands. `patch_item` changes the fields you send, and sending `null` clears one.

```json
{"tool": "sessions_change_session", "arguments": {"sid": "audio-guide", "version": 6, "retry_key": "audio-guide-patch-i2", "command": {"action": "patch_item", "data": {"id": "I2", "size": "S"}}}}
```

**T5 · Freeze round one (S5).** Publishing freezes the content as an immutable revision that reviewers answer against. Readiness reads a published revision, so publish first.

```json
{"tool": "sessions_apply_action", "arguments": {"sid": "audio-guide", "action": "publish", "version": 7, "retry_key": "audio-guide-publish-1"}}
```

**T6 · Check quality before inviting (S5).** Readiness lists what would block sign-off of round one: unanswered decisions, broken links and missing quality evidence. Fix broken links and quality gaps in the draft and publish again before you ask anyone to answer. Unanswered decisions are what round one asks for.

```json
{"tool": "sessions_read_readiness", "arguments": {"sid": "audio-guide", "revision": 1}}
```

**T7 · Find the skills (any step).** A client without native skill discovery lists and reads these packs through the fallback tools.

```json
{"tool": "review_list_skills", "arguments": {}}
```

```json
{"tool": "review_read_skill", "arguments": {"name": "review-start", "path": "references/fields.md"}}
```

## If a call is refused

| ID | Refusal | Next step |
| --- | --- | --- |
| X1 | 401: no or unknown token | Ask the operator for a token. Never send an actor field instead. |
| X2 | 403: your role does not allow it | Ask the owner for the role the step needs. |
| X3 | 409: version conflict | Read the session again and reapply the same change to the new version under its original `retry_key`: that commits it once and settles the copy kept for you under `sessions_list_recoveries`. If the change now differs, send it with a new `retry_key` and drop the old kept copy with `sessions_dismiss_recovery`. |
| X4 | 422: invalid input | Fix the field the message names. Nothing was written. |
| X5 | 409: retry key was used with different input | A write under that key already committed. Read the session first (after a create, resend the original create under its key, or list your sessions; after an import, read the package's ID): if your change is there, it landed. Resend with the same key only the input exactly as the committed attempt sent it, `version` included. A new `retry_key` is only for a different change, after reading. |
