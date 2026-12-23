# Draft fields

What a review session's content holds when you draft it for the review tools. Every block is optional except the title. Unknown fields are refused, so a misspelt field fails loudly instead of disappearing.

## Content

| ID | Field | Holds |
| --- | --- | --- |
| F1 | `title` | One line naming the review (required, up to 500 characters). |
| F2 | `cards` | Ordered blocks the owner reads: questions, sections and checklists. |
| F3 | `references` | Sources cited by cards and items, each recorded at a known version. |
| F4 | `items` | A drafted backlog: epics, issues and tasks with their links and quality fields. Add each with an `add_item` command after creating the session. |

## Card

| ID | Field | Holds |
| --- | --- | --- |
| K1 | `id` | A stable ID such as `Q1` or `S1`. Keep it through renames and reordering. |
| K2 | `kind` | `question` (takes a decision), `section` or `checklist`. |
| K3 | `title`, `body` | The question or heading, and its text. Anchored comments quote a card's or item's `title`, `body`, `recommendation` or `scope`, or a reference's `excerpt`. |
| K4 | `recommendation`, `alternatives` | Your recommended answer and the credible alternatives. Never preselect a choice. |
| K5 | `evidence` | Reference IDs supporting the card. Each must exist in `references`. |
| K6 | `depends_on` | Card IDs this card depends on. A change there marks this card for another look. |

## Reference

| ID | Field | Holds |
| --- | --- | --- |
| R1 | `id`, `title` | A stable ID and a readable name. |
| R2 | `locator` | Where a reader finds the source. It is recorded as given and never fetched. |
| R3 | `version` | The source version the claim relies on (required). An editable page alone is not enough. |
| R4 | `excerpt` | The exact passage relied on, so the next round can reconstruct the claim. |

## Item

| ID | Field | Holds |
| --- | --- | --- |
| I1 | `id`, `key` | `id` is local and immutable. `key` is an editable label, such as a tracker number once one exists. |
| I2 | `kind`, `custom_kind` | `epic`, `issue`, `task` or `custom` (named by `custom_kind`). Every item takes a decision. |
| I3 | `title`, `body` | The summary and description. A `- [ ]` line in `body` is a task the tools can toggle. |
| I4 | `children`, `blockers`, `related` | Item IDs. Each must exist in the same revision, or readiness reports a broken link. |
| I5 | `evidence`, `external` | Reference IDs, and plain links to outside material. |
| I6 | `scope`, `acceptance`, `proof` | What is in and out, the checks that prove it done, and how to show the proof. |
| I7 | `owner`, `assignees`, `labels`, `milestone`, `status` | Tracker-style fields, kept as drafted. Nothing is written to a tracker. |
| I7b | `repository`, `projects`, `review_status` | The destination repository (quality check Q1 needs it), project boards with their typed fields, and a review status label. |
| I7c | `state`, `reason` | `open` or `closed`, and why it was closed. |
| I8 | `size`, `tokens`, `minutes`, `file_count`, `files`, `accounting` | The estimate and its basis. `accounting` is `direct`, `rollup` or `excluded`. |
| I8b | `changes`, `exceptions` | The change bullets (quality check Q4 needs them), and any quality criteria the drafter notes as excepted, in words, shown with the item's score. A sign-off exception is separate. |
| I9 | `form`, `custom`, `attachments` | A structured template's answers, typed extra fields, and attachment descriptors (nothing is uploaded). |

## Quality checks

Readiness reports an item as a `quality` blocker until it has every one of these. Add them while drafting rather than leaving them to sign-off.

| ID | Check | Field |
| --- | --- | --- |
| Q1 | Destination, labels, owner, milestone and status | `repository`, `labels`, `owner`, `milestone`, `status` |
| Q2 | Scope, acceptance criteria and completion proof | `scope`, `acceptance`, `proof` |
| Q3 | No archived blocker | `blockers` |
| Q4 | Change bullets, and a link for each file when fewer than ten | `changes`, `file_count`, `files` (each an `https://` link) |
| Q5 | A size and an estimate | `size`, `tokens`, `minutes` |

Start from [the template](../templates/session.json) and [the item template](../templates/items.json). [Backlog round one](../examples/backlog-round-1.json) shows a filled draft.
