---
# Validated frontmatter (a flat YAML subset). Never edit `depends_on` by hand: `make deps-sync`
# writes it from the code's imports, so a new dependency shows up as a reviewed diff here.
name: sessions
summary: "Draft, publish and review versioned sessions"
owner: project
status: active
depends_on: []
interfaces: [rest, mcp]
scaffold: python/feature@v2.1.0
---

# Sessions

Draft, publish and review versioned sessions: a one-question proposal or a whole local backlog of
epics, issues and tasks, with the same history, access checks and concurrency rules for both.

## Shape

- `domain/`: `models.py`, the pydantic schemas every boundary uses; `backlog.py`, the content
  invariants, item commands, preview and quality report. Framework-free.
- `ports/`: `inbound.py`, the use cases the interfaces call (all but `at_version`, which no
  interface serves): `Sessions` (sessions, commands,
  recoveries, packages) and `Reviews` (feedback, sign-off, history, records, impacts, readiness,
  handover, item search); `Target` names the session, the version it was read at and the retry
  key. Neither has a generic write: `Service.write` (the version-checked, idempotent write, its
  history action a constant its caller names) is reachable only from application code.
  `outbound.py`, the `Repository` and the trusted `Directory` of actors.
- `application/`: `service.py`, the `Sessions` use cases (`Service(repo, clock, people)`), its
  access checks and the workspace package; `reviews.py`, the `Reviews` use cases over it; the
  feedback and decision helpers they build on.
- `adapters/`: `db.py`, the repository on Postgres; one file per interface over the use-case port.
- `module.py`: wires the service to its adapters; `registry.py` lists it.

## Lifecycle

`draft` → `publish` (freezes revision *n*) → `published` → `revise` or any edit (a new draft;
revisions stay) → `publish` … `archive` (owners; read-only) → `reopen` (owners; a new draft with
the history kept). Every write names the version it read and a retry key; each committed write
appends one event (actor, time, action, changed fields per record) and one immutable snapshot,
kept at its exact version (see Access for who can read one).

**Fork and impact.** While published, a session's content is exactly its live revision as
exported: any edit an export would show differently (key order, a number's form, presence)
makes a new draft, and `replace` refuses such a change to items. Whether an earlier answer must
be given again is a separate, looser rule: values compare as JSON values (key order ignored, `1`
equals `1.0`, `true` is not `1`), prose up to cosmetic layout, and a change in presence counts.
The event's `changed` names the field either way (with `updated_at`), so history shows every
fork; impacts list only changes of meaning, at most 50 per question in cited order, with the rest
counted in `changes_omitted` (the status counts them all). That field (default 0) is the one
addition to the impact response; no other request or response shape changed with it.
`test_what_forks_and_what_asks_again` holds each row:

| Edit to an answered item | Forks | Earlier answer |
| --- | --- | --- |
| object key order | yes | current |
| `1` to `1.0` | yes | current |
| `1` to `true` | yes | needs review |
| a field from missing to empty | yes | needs review |
| list order | yes | needs review |
| a new value | yes | needs review |

## Access

The actor comes only from the trusted application context, never from a body. Roles per session:

| Operation | owner | editor | reviewer | reader | non-member |
| --- | --- | --- | --- | --- | --- |
| read, list | yes | yes | yes | yes | no |
| read a stored version (port only, see below) | yes | yes | yes | yes | no |
| edit content and items, publish, revise | yes | yes | no | no | no |
| archive, reopen, export a package | yes | no | no | no | no |
| change membership | owner (see below) | no | no | no | no |

Reading a stored version is a use case of the inbound port (`Sessions.at_version`, for a current
member), but no REST route and no MCP tool serves it, so no client can call it today; the owner's
package carries every version, streamed from storage.

Membership is explicit: nobody joins a session without an owner's grant, and nobody changes their
own membership. A human owner grants any role to anyone. An agent owner (an agent that opened the
session) may only add a role for a configured human, or change such a human's role to one that keeps every
capability the old one had (reader to any role, editor to owner; roles are not a ladder: a
reviewer decides and signs, an editor does neither and an owner does not sign), so it can bring in
the human reviewer who decides and signs. It never takes a capability from a human, never changes
a human owner, and never grants to an agent, an
unknown actor or itself: only a human owner revokes or demotes. Whether an actor is human comes from the trusted `Directory`
(`ports/outbound.py`, built from the server's token configuration), never from the request; with
no directory an agent owner grants nothing. A grant is a `member` change command, idempotent per
retry key like every write.

| Held by the human | An agent owner may set |
| --- | --- |
| nothing | reader, reviewer, editor or owner |
| reader | reviewer, editor or owner |
| editor | owner |
| reviewer | no change allowed by an agent owner (an editor cannot decide or sign, an owner cannot sign) |
| owner | no change allowed by an agent owner |

Removing a human, or any other change, takes a human owner.

Every read returns a per-actor view: the shared session plus only the reader's own private notes.
Responses and
sign-off add their own checks on top (only a human reviewer signs). An
import makes the importer its only owner; nothing in a package grants access.

## Private notes

A private note is never in the session log. Each author has one append-only stream of note
events per session (`sessions_notes`), which only that author reads. Writing a note stores no
snapshot: it adds no version, no history event and (but for the exception under Concurrency) no
recovery, and it changes nothing another member can read (session, versions, history, list,
feedback pages, readiness, recoveries or errors). Another member's note ID answers exactly as an unknown one.

- **Concurrency.** A note-only write is not checked against the session's `version`, so a note
  never conflicts with a shared write and a shared write never conflicts with a note, with one
  exception: a note the latest snapshot refuses because the session moved since the caller's
  `version` (its revision closed, its anchor moved) is kept as the author's own recovery and
  answered as `StaleVersionError`, like any write that loses a race. Keeping it, rather than only
  refusing, preserves the author's text; the recovery is readable by the author alone. It is
  checked against `notes_seq`, how many note events the author had read (`0` for none):
  required to share, edit or archive a note, optional to add one. A new note that loses a race with the
  author's own other tab is re-applied (up to 3 times); otherwise a mismatch is a
  `ConflictError` ("Your private notes changed").
- **Retries.** A note-only write's retry key commits once per author and session, like any other.
- **Sharing** copies the note into the shared stream and marks the note shared in one
  transaction, as one shared write.
- **Bounds.** At most 1,000 note events per author and session; each note within the comment
  limit.
- **Removed members, archive, import.** A removed member's notes stay stored and readable by no
  one else. Archiving keeps notes and refuses new ones, like any write. Packages and handovers
  carry no notes, and an import brings none.

## Concurrency and retries

- One snapshot wins each `(session, version)`; a stale write raises `StaleVersionError` and its
  change is kept as a `Recovery` that only its author can read: at most 50 per author and
  session, each up to 2 MB, one per retry key (the latest attempt). A stale write is checked on
  the latest snapshot first: one the actor may not make there is denied and never kept.
  Retrying it under the same retry key after a refresh settles it: the transaction that commits
  the key drops the recovery. One re-applied under a new key is dropped with `dismiss_recovery`.
- A retry key commits once per actor and session, by a shared write or a private note alike: the
  same input returns the same result; other input is a `RetryKeyReusedError` (a
  `ConflictError`). Keys are stored as per-actor digests. An import whose session ID is in use is
  an `IdCollisionError`.
- Their recovery texts never send a client into a new write before it has checked whether its
  first one landed (https://github.com/Richard-Lynch/review-sessions/issues/37). A reused key's
  says: re-read the session (after a create, resend the original create, which returns its
  session, or list your sessions; after an import, read the package's ID); if the change is
  there there is nothing to do, and if not, find your own write in the history (shared changes
  only: a private note is found by reading your own notes, feedback with scope private). Resend, under
  the same key, the input exactly as the attempt that committed sent it, its `version` included
  (after a version conflict, the version it was re-applied at) and a free-form value's keys in
  the order first sent, to get its result; use a new key only for a change meant as a different write, after re-reading.
  A collision's says to read the session: if it is the client's own earlier import it landed;
  if not, a separate session takes a new package ID, which makes a second session. A
  notes-changed refusal is re-applied under the same key with the `notes_seq` read. Every
  interface's retry-key description says a retry resends the input as the committed attempt sent
  it, `version` included.
- "Same input" is the JSON value sent, not its bytes (whitespace between tokens is read away;
  `1` and `1.0` stay different values). Since option O1 of
  https://github.com/Richard-Lynch/review-sessions/issues/37, a write's receipt (`v3:`) hashes
  its canonical input (`application/canonical.py`): every model field in its model's field
  order, and a free-form value exactly as sent. So only a free-form value's key order counts.
  An item command's own fields (over every interface and through the port's `mutate`) and
  every model field of a package reorder freely; before O1 they counted too (pull request
  https://github.com/Richard-Lynch/review-sessions/pull/36). No value is coerced: a number's
  form, a list's order and every free-form key order still differ.
- A receipt holds only a hash, so one written before O1 cannot be compared canonically. A `v2:`
  receipt (from https://github.com/Richard-Lynch/review-sessions/pull/36 on) matches only its input as sent, key order kept: a
  reordered resend of a write committed under one stays refused, as it was, and resending it
  exactly as first sent replays. A bare-hex receipt (before that pull request) matches its
  key-sorted input, so a resend with any keys reordered, free-form ones included, replays, as
  it always did. Both hold also when such a receipt commits between a write's check and its
  append.

| Free-form: key order counts | Typed: key order does not count |
| --- | --- |
| an item's `custom`, a project's `fields`, a form's `definitions` and `answers`, wherever they are sent (an item command, `replace`, a package); in a package, each history event's `changed` and `session_changed` (stored and exported in the order written, so an event with two changed records is resent with them in that order) | the request envelope: a REST body's own keys and an MCP tool's arguments |
| any command's `data` other than `add_item` and `patch_item`'s when a `Command` is passed straight to the port's `mutate` (a field that defaults to `null` sent as `null` is still the field left out); no interface does this, since REST and MCP always parse it through `adapters/commands.py` | an item command's `data` (`add_item`, `patch_item`): the item's own fields, over every interface and through the port's `mutate` alike |
| | a whole package on import: every model field, at every depth |
| | a create's content (cards and references; a create carries no items) |
| | a feedback write, a private note included, with its anchor; a sign-off with its exception records |
| | a command's own keys (`action`, `data`) |
| | over REST and MCP, the `data` of `member`, the lifecycle actions, `replace`, `reorder_items`, `archive_item` and `restore_item`, `toggle_task`, `discuss`, `link` and `unlink`, which `adapters/commands.py` parses into fields; the same through `POST /{sid}/{action}` and `sessions_apply_action`, whose `data` is declared free-form but parsed the same way |

Presence: a typed command keeps only the fields sent, but a field of its own `data` whose
default is `null` (`link` and `unlink`'s `position`, `toggle_task`'s `line`) sent as `null` is
the field left out, the same request. The rule is for those top-level fields only: inside
`replace`'s content, a nested field that defaults to `null` (an item's `form`, an
attachment's `digest`) sent as `null` and left out are other input, and so is any field given
empty against left out (`"cards": []` against no `cards`). A required field sent as `null` (`member`'s `role`) is never the field left out: `null`
there has a meaning of its own, so it is compared as sent. An item
command's `null` is never dropped: in `patch_item` it clears a field, and `add_item` records
which fields were given. A create's content, a feedback write and a sign-off dump every field,
so for them the two are the same request too.

- Creating and importing claim the session ID in the same transaction: a collision writes nothing.
- A create's session ID is a random version-4 UUID, so nobody can work out in advance which ID a
  create will take (https://github.com/Richard-Lynch/review-sessions/issues/19). A retry finds
  its session through the create's receipt, `sessions_creates`: one row per actor-scoped retry
  key, naming the session that key's create made and the digest of its input, written in the
  create's own transaction. Only a create writes one, never an import; receipts exist only for
  creates the service made, before the change or since (the migration recorded every earlier
  create whose ID was its key's derivation, and nothing else). A package keeps its session's ID,
  so a created session's package imports unchanged into a clean database or, once the original
  is gone, back into the same one. A random ID that is already taken (vanishingly rare) gives
  `CreateCollisionError`: nothing was kept, and creating again succeeds.

## Item fields

| Field | Type | Notes |
| --- | --- | --- |
| `id` | local ID | generated, or chosen on `add_item`; never changes |
| `key` | text | editable display key, unique when set |
| `kind`, `custom_kind` | `epic`, `issue`, `task`, `custom`; text | |
| `title`, `body` | text | Markdown stored verbatim (whitespace, Unicode, fences, tables) |
| `author`, `created_at`, `updated_at` | set by the service | protected |
| `owner`, `assignees`, `repository`, `milestone`, `labels` | text | logical names; no remote IDs needed |
| `state`, `reason` | `open`, `closed`; text | issue state, separate from `review_status` |
| `status`, `review_status` | text | |
| `projects` | `[{name, fields}]` | typed project values (any JSON) |
| `form` | `{id, version, definitions, answers}` or null | template answers kept beside the body |
| `custom` | JSON object | round-trips any JSON value, `null` included |
| `attachments` | `[{name, media_type, locator, digest?}]` | descriptors only; nothing is hosted |
| `children` | ordered local IDs | one parent per item; the parent is derived |
| `blockers`, `related`, `evidence` | local IDs | evidence points at references |
| `external` | text | explicit links, kept even when unresolved |
| `archived`, `discussion`, `cleared`, `provided` | managed | through commands only |
| `scope`, `acceptance`, `proof`, `changes`, `files`, `file_count`, `size`, `tokens`, `minutes`, `accounting`, `exceptions` | quality fields | scored by the report |

A patch keeps every absent field, sets a present one, and clears one sent as `null` (back to its
default, and named in `cleared`). `provided` names every field a caller supplied on `add_item` or
`patch_item`, so `backlog.presence(item, name)` tells a missing field (in neither list) from an
empty one (provided, holding its empty value), a set one and a cleared one; both lists are stored
and travel in packages. An event's `changed` names a field whose presence alone changed.

A history event's `changed` names each record and its changed fields; its `session_changed`
names what changed on the session itself: `members` (`"<id>: <role>"` or `"<id>: removed"`),
`title` (the new title) and `order` (the lists reordered). It is left out when empty, so a grant,
a revoke, a title-only replace or a reorder shows whom, which role and what, and every other
event dumps byte-for-byte as before. A package carries no membership, so `export_package`
drops `members` from every event and an import refuses an event that holds it.

Item commands (`change` actions): `add_item`, `patch_item`, `link` and `unlink` (`relation`:
`children`, `blockers`, `related` or `evidence`; optional `position`), `reorder_items`,
`archive_item`, `restore_item`, `toggle_task` (flips one checkbox outside code fences, every other
character kept) and `discuss`. `discuss` stamps its entry with the published revision live at the
time (none on a draft).

No command removes an item: `archive_item` keeps it and its thread, and `replace` keeps the items
and refuses item changes. A handover depends on this to find a revision's discussion in the live
content or a later revision, so a command that removes an item must carry its stamped entries
somewhere first.

## Quality report

`backlog.report(content)` gives, per item, a score out of 100 over criteria `C1` to `C13`
(destination, labels, owner, milestone, status, scope, acceptance, proof, dependencies, change
bullets with a link per file below ten files, size, tokens, minutes), each with its evidence or
what is missing; exceptions apart; the HTML-escaped preview; the derived parent, `blocks` and
`linked_from`; and direct estimates summed once per item (roll-up and excluded items are not
counted), per subtree and per milestone. Diagnostics name links to archived items and unresolved
external links. A passing score never signs anything.

## Workspace package

`export_package` (owners) writes `{format: "review-sessions/workspace", schema_version: 3, id,
version, state, content, revisions, history, past, feedback}`: unpublished drafts included,
private feedback and credentials excluded, no membership. Schema 3 has never shipped, so it still
takes additive changes (a discussion entry's optional `revision` and an event's optional
`session_changed` are two) without a new version: no
older reader of it exists.

- **History.** The session's own history and version: private notes are never in either, so a
  package says nothing about them.
- **Earlier versions.** `past` holds `{version, state, content}` at each public version where
  either changed (the first always, the last equal to the current state and content). Import
  restores every public version `1..n` from it, with the revisions published by then and only
  the importer's ownership and no feedback, so each is readable at its version through the
  port's `at_version` after a clean import; the import itself is version `n + 1`.
- **Symmetric bounds.** Export applies import's bounds (the package's size and the size of the
  versions an import rebuilds, which grows with the square of the history): what this server
  exports, it imports, and a session with too long a history is refused at export ("Session too
  large to export as one package") instead of producing a package no server can import.
- **Practical limit.** The bound is bytes, not writes. `past` carries the whole content of every
  version whose state or content changed, so a package holds roughly the content's size once per
  content-changing write (a discussion entry included), and export is refused past 32,000,000
  bytes; an import rebuild is refused past 64,000,000. A session therefore stops exporting after
  roughly 32,000,000 divided by its content's size in such writes, while that size holds still.
  Writes that make the content larger do not fit that rule: each discussion write adds to the
  content every later version carries, so the package grows with the square of the writes.
  Measured on Postgres, a one-item session with N discussion writes exported in 0.19 s at 50
  writes (0.23 MB), 1.03 s at 100 (0.77 MB), 1.71 s at 200 (2.78 MB) and 4.02 s at 300
  (6.05 MB); those sizes fit 6.27e-5 x N^2 + 1.37e-3 x N MB, which, extrapolated and not
  measured, passes the bound at about 700 writes (and 64 MB at about 1,000). Calculated, not
  measured: nine items of 190,000 characters each (about 1.71 MB of content) pass it after
  about two dozen writes, such as the create, the nine additions (whose versions already total
  about 8.55 MB, growing the same way) and then 14 title edits at about 1.71 MB each, which the
  simple rule describes. Lifting this is
  https://github.com/Richard-Lynch/review-sessions/issues/18.
- **Import** rejects other schema versions, unknown fields (a claimed role or member list among
  them), items without their `id`, `created_at` and `updated_at`, broken
  revision, event or earlier-version order, packages over
  32,000,000 bytes of compact UTF-8 JSON and ID collisions, all without partial writes; it records the importer and a new local
  time as an `import` event. Imported history events, revisions and discussion entries are
  marked `imported`: inert provenance, never this server's record or an actionable approval.
- **Compatibility.** Only schema 3 is read. Schema 2 (placeholder events for private notes, no
  earlier versions) and schema 1 are refused with a 422: re-export from the source server.

This is not the signed handover. Schema (JSON Schema, kept current by a test):
`python/tests/modules/sessions/fixtures/package.schema.json`; example:
`python/tests/modules/sessions/fixtures/museum_package.json`.

## Limits and errors

| Limit | Value |
| --- | --- |
| identifiers | 1 to 128 characters; no whitespace, NUL, `/`, `?`, `#`, `%` or `\` (a plain path segment); anything else is refused, and a session ID that breaks the rule answers as unknown without a lookup |
| short text (titles, keys, labels) | 500 characters |
| long text (bodies, excerpts, links) | 200,000 characters |
| content of one version | 2 MB of JSON |
| whole session with its revisions | 16 MB of JSON (archive and start a new session) |
| list page | 1 to 200 rows |
| versions of one session | 1,000,000 |
| private-note events per author and session | 1,000, and 4 MB of JSON in all |
| recoveries per author and session | 50, each up to 2 MB |
| one comment (feedback, private note) | 50,000 characters |
| feedback and history page | 1 to 200 events |
| one before/after value in a change record | 2,000 characters (the whole record is served by `get_record`) |
| changes listed per impact | 50, in cited order; the rest are counted in `changes_omitted` |
| quote and list markers read on one prose line | 32; a line with a further marker is compared exactly, as code is |
| one search criterion | 200 characters |
| workspace package | 32,000,000 bytes of compact UTF-8 JSON (the form the server exports and a client sends), on export and on import |
| versions an import rebuilds | 64 MB of JSON in all; export refuses a session whose package could not import under it |

Errors (`domain/errors.py`, `domain/models.py`), the only ones an interface reports to the caller:
`DeniedError`, `UnknownError` (session, item or note; an unknown version only from the port's
`at_version`, which no interface serves), `InvalidError` (invalid input,
pydantic's validation errors included), `ConflictError` (reused retry key, collision, a
revision no longer open) with its `StaleVersionError` (lost race, change kept) and
`NotesChangedError` (the author's own notes moved). Anything else is a server fault.

Known limit, create receipts across a downgrade: downgrading past the revision that added
`sessions_creates` drops every create receipt. A create made since that revision has a random
ID, so a retry of it after the downgrade, and also after upgrading again (the upgrade records
only creates whose ID is their key's derivation, and counts the rest it skips), makes a second
session; nothing is lost or changed, and the first session stays under its ID. A downgrade is
an operator's deliberate act, never something the service does.

Known limit, an old server across the upgrade: stop the old server before upgrading. A server
still on the old code after the upgrade has run keeps creating at derived IDs with no receipt,
so once the new code serves, a retry of such a create makes a second session. Stop, migrate,
start: nothing goes wrong.

## Rules

`make lint` enforces them: domain < ports < application < adapters inside the module; no framework
in `domain` or `application`; other modules only through their `ports` and only as declared in
`depends_on`; `common` freely.

## Sign-off digests

A sign-off stores its manifest and `sha256:<hex>` of the manifest's canonical form, so anyone
holding the handover can check it. The manifest's `format` names the rules: `review-manifest/2`
uses the JSON Canonicalization Scheme (RFC 8785), which every client can reproduce.

- D1 No whitespace; strings are UTF-8 with only the escapes JSON requires.
- D2 Object keys are sorted by their UTF-16 code units, as JavaScript sorts them; this differs
  from code point order for characters beyond U+FFFF.
- D3 Numbers are written as ECMAScript writes them: `1.0` is `1`, `1e21` is `1e+21`, `-0.0`
  is `0`.
- D4 What a client could not reproduce is refused with a 422: NaN and infinities, integers
  beyond ±(2^53 - 1) (store them as text), and non-text keys.
- D5 A shared test vector (`test_the_extended_digest_vector`) holds these rules; clients run
  the same vector.

`review-manifest/2` is the first published format: no published release signed anything
before it. A handover always exports each signature's stored digest, as signed.
