# Review walkthrough: one session, three clients, two rounds

This is a reproducible walk through the worked example: a fictional museum's visitor guide reviewed
in two rounds, then a backlog. A drafting agent opens the session and brings the people in. The
owner works over REST, the reviewer over MCP, and anyone may use the optional web reviewer. They
all edit the same session. Each step names what you send and what you should see. The same
journeys run unattended as tests:

- `python/tests/test_review_journey.py`: over REST and MCP on one service. It runs the two review
  rounds with a restart, a retried write, a stale write, sign-off, exports and a package round
  trip, then the backlog journey (J1 to J11 below). The backlog journey runs once over memory and
  once over Postgres.
- `web/src/modules/sessions/ui/reviewJourney.test.tsx` and `backlogJourney.test.tsx`: the web
  reviewer, which resumes, answers by keyboard, recovers from a conflict, works the backlog and
  hands over.

Run them with `make test`. Everything below uses fictional people and data only.

## Setup

The service starts only with a list of bearer tokens, each mapped to an actor. Clients never name
an actor themselves: the server works it out from the token. A plain `make serve` therefore
refuses to start without `REVIEW_SESSIONS_ACTOR_TOKENS`.

You need these on the host:

- A git clone of the repository (not an unpacked archive), with `git` and `make`: the make
  bridge asks git where the checkout's git directory is, and `make setup` sets its hooks path.
- Docker with Compose, the devcontainer CLI (or `npx`) and `python3`: `make` runs most targets
  in this checkout's devcontainer through them (a few, such as `make urls` and `make clean`, run
  on the host).
- `curl` and `jq`: the shell steps below run on the host.
- A browser, for the web reviewer.
- An MCP client that speaks streamable HTTP and can send a header (below).

Make throwaway tokens for the demo people, then start the service with them. `make demo` stays in
the foreground, so give it a terminal of its own (A):

```sh
make demo-tokens   # writes logs/demo-tokens.json: fresh random tokens for ada, cleo, dev and an agent
make demo          # `make serve` with REVIEW_SESSIONS_ACTOR_TOKENS read from that file
```

Run everything else in a second terminal (B), from the same checkout:

```sh
make urls          # this checkout's addresses: the app (REST, /docs, MCP) and the web reviewer
```

The tokens file is in the gitignored `logs/`, readable only by you, and the targets never print a
token. `make demo` supplies the mapping, and does not relax the rule. For the shell steps below,
set `APP` to the app address `make urls` prints and `API` to `$APP/api/sessions/v1`. Then read the
tokens from the file:

```sh
ADA=$(jq -r '.[] | select(.id == "ada") | .token' logs/demo-tokens.json)
CLEO=$(jq -r '.[] | select(.id == "cleo") | .token' logs/demo-tokens.json)
AGENT=$(jq -r '.[] | select(.id == "drafting-agent") | .token' logs/demo-tokens.json)
```

The people are ada, cleo and dev (humans) and drafting-agent (an agent). The agent opens the
session, so it owns it. An agent owner may grant roles only to the humans the token list names,
never to an agent (itself included). An agent never answers or signs: the humans decide. Only a
human reviewer signs.

### Reaching the MCP tools with a demo token

The repository's `.mcp.json` bridge is for development: it connects your editor to this
checkout's server, but sends no `Authorization` header, so through it every sessions tool call
fails with a tool error: "No valid bearer token was sent, so the request has no actor. Next: Send
Authorization: Bearer <token> with a token this server issued."
(https://github.com/Richard-Lynch/template-core/issues/280). Over REST the same refusal is a
`401`. To act as a demo person, point an
MCP client that speaks streamable HTTP at `$APP/mcp` and give it that person's header. For example,
for Claude Code:

```sh
claude mcp add --transport http review-demo-cleo "$APP/mcp" --header "Authorization: Bearer $CLEO"
```

That stores the token in your client's configuration. Remove the entry
(`claude mcp remove review-demo-cleo`) when you are done. Another client has its own way to add a
streamable HTTP server with a header and to remove it again: see its documentation. The tokens
stay valid until you replace the file and start `make demo` again: `make demo` reads the file
once when it starts, so a restart with the same file, or an automatic reload on a code change,
keeps them. To retire them, stop `make demo`, run `make demo-tokens`, then start `make demo`
again if you go on.

### The content

The round-1 guide is [`docs/examples/visitor-guide-r1.json`](examples/visitor-guide-r1.json). It
holds card Q1, the route ("Take the stairs to level two and turn left. A map is available at the
desk."), and card Q2 (opening hours), with their evidence E1 and E2. Round 2's
[`visitor-guide-r2.json`](examples/visitor-guide-r2.json) changes only Q1's route, to go through
the lift. A test keeps both files identical to what the journey test sends.

## Round 1

1. **Open (agent, MCP).** As drafting-agent, call
   `sessions_create_session {"content": <visitor-guide-r1.json>, "retry_key": "create"}`. Expect
   `state: "draft"`, `revision: 0`, `version: 1` and `members: {"drafting-agent": "owner"}`. The
   same call again returns the same session. Keep its `id` as `SID`.
2. **Bring the people in and publish (agent, MCP).** Call `sessions_change_session` once per
   person:
   `{"sid": SID, "version": 1, "retry_key": "grant-ada", "command": {"action": "member", "data": {"id": "ada", "role": "owner"}}}`.
   Then do the same for cleo as `reviewer` and dev as `reader`, raising `version` by one each
   time. Granting a role to `drafting-agent` itself is refused. Then
   `sessions_apply_action {"sid": SID, "action": "publish", "version": 4, "retry_key": "publish-1"}`
   makes revision 1. Every write returns the whole session, with a `version` one higher.
3. **The same over REST (owner).** Every MCP write has a REST twin. One literal call:

   ```sh
   curl -s "$API/$SID" -H "Authorization: Bearer $ADA"     # read: note "version"
   curl -s -X POST "$API/$SID/change" -H "Authorization: Bearer $ADA" \
     -H 'content-type: application/json' \
     -d '{"version": 5, "retry_key": "grant-dev-again", "command": {"action": "member", "data": {"id": "dev", "role": "reader"}}}'
   ```

   `POST $API/{id}/publish`, `/revise`, `/archive` and `/reopen` take `{"version", "retry_key"}`.
   Use the version you read: a stale one gets 409 (below).
4. **Answer (reviewer, MCP).** As cleo, call `sessions_record_feedback` with:

   ```json
   {"sid": "SID", "feedback": {"version": 6, "retry_key": "q1-r1", "revision": 1, "item_id": "Q1",
     "choice": "change", "comment": "Give directions visitors can follow without stairs.",
     "anchor": {"field": "body", "start": 0, "end": 15, "quote": "Take the stairs"}}}
   ```

   Anchors count Unicode code points, and the end is exclusive. Call it again with the same
   `retry_key`: the version doesn't move. Then accept Q2 with a new call of its own, with no
   comment and no anchor (Q1's anchor quotes Q1's text, so Q2 would refuse it):

   ```json
   {"sid": "SID", "feedback": {"version": 7, "retry_key": "q2-r1", "revision": 1, "item_id": "Q2",
     "choice": "accept"}}
   ```

   A comment with `"private": true` is a note only cleo can read. A note-only
   write leaves the session `version` alone. Sharing, editing or archiving a note sends `notes_seq`, the
   number of events in your own note stream as you read it, and a stale value gets 409.
5. **Look in the web reviewer.** Open the web address `make urls` gives, paste cleo's token and
   open the session. Q1 shows "change" with the quoted text highlighted in its thread, and Q2
   shows "accept". The status filters ("Unresolved", "Changed", "Answered") are alternatives:
   choosing a second one widens the list to the cards that match either. Search then narrows that
   list, and so does the card graph, which appears only when cards depend on each other; this
   guide's two cards do not, so its session shows none. "Reset filters" clears them all. A
   reader sees the answers but is offered no decision. A decision needs a human owner or reviewer.

## Restart

Stop `make demo` (Ctrl-C in terminal A) and start it again. Reload the web reviewer. It keeps the
token only until a reload, so paste cleo's token and connect again; the page's link opens the same
session, and the answers are still there. Storage is Postgres, so a restart loses nothing.

## A stale write

Resend step 4's Q2 answer with an **old** `version` and a new `retry_key`. Over MCP the tool
call fails with an error that reads "Version conflict: … Next: Reload the session …". The same
write over REST (`POST $API/$SID/feedback` with cleo's token, the `feedback` object as the body)
gets `409` and `{"detail": "Version conflict…", "recovery": "Reload the session…"}`. Either way
nothing changes, and the change is kept for you (`GET $API/{id}/recoveries`). Read the session and send the same answer at
the version you read under that same `retry_key`: it is applied once and the kept copy is gone.
A different change takes a new `retry_key`; then `DELETE $API/{id}/recoveries/{recovery_id}`
drops the old kept copy. In the web
reviewer the same thing shows as an alert ending "Your input is kept below". Your comment stays in
the form, "Reload the latest version" picks up the new version, and choosing again saves it.

## Round 2

1. **Revise (agent or owner).** Call `revise`. Then call `change` with
   `{"action": "replace", "data": <visitor-guide-r2.json>}`, then `publish`. Revision 2 exists
   now.
2. **See what changed.** `GET $API/{id}/impacts?revision=2` returns Q1 `needs_review` with the
   exact before and after of its body, and Q2 `current`. A value over 2,000 characters comes back
   clipped (`truncated: true`); `GET $API/{id}/records/Q1?revision=2` has it whole. The web
   reviewer marks Q1 "Changed" and shows the before and after above the card.
3. **Re-answer only what changed.** Accept Q1 for revision 2. Q2's revision-1 answer still
   stands.
4. **Sign off (human reviewer).** `GET $API/{id}/readiness?revision=2` reports `ready: true`. In
   cleo's Handover tab, "Sign revision 2" calls `POST $API/{id}/sign` with
   `{"version", "retry_key", "revision": 2, "exceptions": []}`. Over MCP the same sign-off is
   `sessions_sign_revision {"sid": SID, "signoff": {"version", "retry_key", "revision": 2, "exceptions": []}}`.
   The owner is not offered
   Sign; only a reviewer signs. Once signed, revision 2's decisions are final, though comments stay
   open.
5. **Hand over.** `GET $API/{id}/export?format=html&revision=2` returns a read-only page (its
   `content-type` is `text/html`) that carries the signature's digest. `format=json` returns the
   same snapshot as an attachment.

## Package and import

`GET $API/{id}/package` (owner only) returns
`{"format": "review-sessions/workspace", "schema_version": 3, …}`. `POST $API/import` with
`{"package": …, "retry_key"}` makes a session owned by whoever imports it. The import keeps the
package's ID and state, so give a copy a new `"id"`; the same ID in the same store is 409 "Session
ID collision". Every event in it is marked `imported`, and it grants no one else access. Private
notes are never exported.

## The backlog (J1 to J11)

The same people work a backlog: the shared fixture
`python/tests/modules/sessions/fixtures/museum_package.json` (the "Spring opening backlog": epic
GUIDE with GUIDE-1, and GUIDE-2 blocked by GUIDE-1). Item commands go through `change`
(`POST $API/{id}/change` or `sessions_change_session`) as `{"action", "data"}`.

1. **J1 Import (owner).** `POST $API/import` with the fixture as `package`. The session arrives
   published at revision 2, owned by ada. Grant cleo `reviewer`, the agent `editor` and dev
   `reader`, then `revise` to get a draft.
2. **J2 Add a child (owner, REST).**
   `{"action": "add_item", "data": {"id": "task-signs", "key": "GUIDE-3", "kind": "task", "title": "Signs for the east wing", "body": "- [ ] Draft the sign text\n- [ ] Print the signs\n", "labels": ["signage, print", "east wing"], "scope": "Entrance and room 3\nnot the shop", "acceptance": ["Signs match the audio guide"]}}`,
   then `{"action": "link", "data": {"id": "epic-guide", "relation": "children", "target": "task-signs"}}`.
   In the web reviewer this is "New item" and "Move item" in the Backlog tab.
3. **J3 Edit from another client (agent, MCP).** Use `patch_item` with only
   `{"id": "task-signs", "title": "…", "owner": "ada"}`. Every other field is kept as it was,
   including a label that holds a comma. The web editor likewise sends only the fields you
   changed.
4. **J4 Reparent.** Link GUIDE-3 under GUIDE-1 (`"id": "task-record"`): an item has one parent, so
   it leaves the epic.
5. **J5 Tick a task.** Send
   `{"action": "toggle_task", "data": {"id": "task-signs", "index": 1, "line": "- [ ] Print the signs"}}`.
   `line` is the task's whole line as you saw it, without its newline (keep a trailing `\r`). If
   it no longer matches, nothing changes and you get 422 "Task line does not match: refresh and
   toggle again". The web reviewer sends it for every checkbox.
6. **J6 Publish and review.** Publish. Cleo keeps a private note on GUIDE-1 and accepts GUIDE-3.
   An owner or editor may also post a shared discussion (`discuss`) while it is published: the
   session stays published, and reviewers can keep responding.
7. **J7 Sign with exceptions (cleo).** `GET $API/{id}/readiness?revision=3` lists what blocks
   signing (quality gaps, open answers). Sign with one exception per blocked item:
   `{"item_id", "owner": <a member>, "reason", "date": "YYYY-MM-DD", "scope"}`. The Handover tab
   offers one form per blocked item.
   **J7b A second reviewer (dev).** Ada changes dev's role from `reader` to `reviewer`. Dev's
   readiness now reads `ready: true`, because it applies cleo's exceptions and lists them under
   `exceptions` with who approved each. A signature still covers only what its signer approves, so
   dev signing with `"exceptions": []` gets 422. In dev's Handover tab the earlier exceptions are
   shown with their reason and approver, all unapproved, and the page says how many are left. Sign
   stays disabled, with the reason stated, until dev ticks "I approve this exception" for each one
   (or resolves the blocker). The request then carries exactly the exceptions dev approved. An
   approval is bound to the revision and the terms shown, so a change in either clears it.
8. **J8 A new revision is unsigned.** Revise, patch GUIDE-3's scope, and publish revision 4. It
   has no signature yet. `GET $API/{id}/impacts?revision=4` marks GUIDE-3 `needs_review` against
   baseline 3, with the scope before and after. The Backlog tab shows the same thing above the
   item.
9. **J9 Restart.** Stop and start `make demo`: the session reads back as you left it.
10. **J10 Package round trip.** The owner's package keeps the items, their order, edges, scores
    and shared discussion. It imports whole into another server, or under a new ID.
11. **J11 Private notes stay private.** Cleo's note is in no one else's view or history, in no
    package and in no export. `GET $API/{id}/feedback?scope=private` returns only your own notes.

## Recovery

| ID | You see | Do |
| --- | --- | --- |
| RC1 | `401`: no token, one the server didn't issue, or more than one `Authorization` header | Check the token, and send exactly one `Authorization` header: a request with more is refused unread, on every path, whatever tokens it carries. The web reviewer asks for a token in place: the view, its tabs and everything typed stay. It carries on with a new token only for the same reader, as the server names them, and sends nothing again by itself: press again any write the server refused. Over MCP the same refusal is a tool error ending "Next: Send Authorization: Bearer <token> …"; through the `.mcp.json` bridge every sessions tool gets it: use a client with your header (Setup). |
| RC2 | `403` | Your role doesn't allow this (readers can't answer, agents can't sign, only the owner reopens, archives or packages); ask the owner. |
| RC3 | `409` version conflict | Reload and reapply the same change under its original retry key, which settles the kept copy; a different change takes a new key and the old copy is dismissed. Your draft is kept in the web reviewer. For a private note, the conflict names your notes: reload and re-apply under the same retry key with the new `notes_seq`. |
| RC4 | `409` "Retry key was used with different input" | A write under that key already committed: find out whether it was this one before any new write. Re-read the session (after a create, resend the original create under its key, which returns the session, or list your sessions; after an import, read the package's ID). If your change is there, it landed. If not, find your own write in the session's history, which lists shared changes only: a private note is not there, so read your own notes (feedback with scope `private`). To get its result, resend under that key the input exactly as the attempt that committed sent it, its `version` included (after a version conflict, the version you re-applied it at), and any free-form value (such as an item's `custom`) with its keys in the order first sent. A new retry key is only for a change meant as a different write, after re-reading. |
| RC5 | `422` with `recovery` | Fix the input the detail names: for example blockers before signing, a stale task `line`, or an unknown `action` or `data` field in a command ("Invalid request: …"). |
| RC6 | A network error | Retry: the web reviewer resends with the same key, so the write happens only once. |
| RC7 | `500` with a generic `detail` ending "Error id: …" | An unexpected server failure. The cause is in the server log under that ID, never in the response; report the ID. |

## Cleanup

Stop `make demo`. `make db-reset` empties this checkout's database. Setup also left files that
the database reset does not touch: the demo tokens in `logs/`, the `.env` file the make bridge
writes at the checkout's root, the dependencies installed in this checkout's devcontainer, and
any export or package you downloaded. `make setup` also wrote `web/node_modules` into the
checkout and set git's hooks path for this clone to `.githooks` (`git config --unset
core.hooksPath` undoes it). Remove any MCP client entry you added, and run
`make demo-tokens` to retire the tokens: a running server keeps accepting the tokens it started
with, so retire them only once `make demo` has stopped. To remove this checkout's containers and
volumes, use the `template-clean` skill (`make clean`); it touches only what this checkout
created, and keeps the `uv-cache` and `pnpm-store` Docker volumes that every checkout shares.
