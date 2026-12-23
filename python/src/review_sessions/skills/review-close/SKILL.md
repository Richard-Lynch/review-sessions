---
name: review-close
description: Verify review completeness, obtain explicit sign-off on a specific revision and prepare a read-only handoff. Use when a review appears settled or a partially reviewed effort must transfer to another owner.
---

# Close or hand over a review

Use the current draft, original answers, change history, evidence and authority boundaries. A private document is enough. The illustrative record requires no API.

**F1 · Reconcile the record.** Check every in-scope item against the current revision. Trace answers, conditions, edited or archived comments, unresolved objections and evidence. Give each deferred item a durable reference, owner, impact and revisit point. Required gaps block sign-off. Identify the smallest next action for each blocker.

**F2 · Challenge the result.** Ask an independent reviewer from another model family to compare the source, last revision, feedback and proposed handoff. Request specific failures, including omitted scope and overclaimed authority. Resolve findings with evidence. If a required check cannot run, record the gap and keep the affected scope pending.

**F3 · Request precise approval.** Show the outcome, revision, exact scope, exclusions, evidence and remaining risks. Accept an explicit owner decision in the authorised channel and record its source once. Never infer approval from completed questions, silence or an agent's recommendation. If approval already covers that exact version and scope, reuse the record.

**F4 · Check for intervening edits.** Confirm the approved revision is still current. Preserve historical approvals if a new revision exists and return to `review-iterate` to assess impact. Any operational change still requires its own applicable authorisation.

**F5 · Leave a usable handoff.** Save a dated, read-only snapshot for the intended audience. Link the authoritative version, approval record and open follow-ups. Give the next actor a concrete first check and stop condition. Verify references and access. If blocked, label the handoff pending and keep the session open. Closing a review does not execute its proposal.

Use [the handoff checklist](references/handoff.md) and [the approved example](examples/handoff.json).

**With review tools.** When the client offers the `sessions_*` tools, [the example tool calls](references/tools.md) cover readiness, owned exceptions, signing a specific revision and the portable handover. [The backlog sign-off](examples/backlog-signoff.json) closes the backlog example. A sign-off is a local approval of one revision. Publishing to a tracker, a website or an app is a separate decision with its own authorisation.
