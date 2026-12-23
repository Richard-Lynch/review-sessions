---
name: review-start
description: Turn a proposal, document or backlog into a focused human review. Use before requesting decisions, when the scope or evidence is scattered, or when restarting a review without a reliable baseline.
---

# Start a review

Produce a review the owner can answer in one sitting. Work in a private document or a local record. These steps require no server. When a client offers review tools, inspect the available schemas and permissions before using them. The example is a teaching record, not a wire format.

**S1 · Establish the boundary.** Find the existing tracking record and current revision. State the owner, desired outcome, exclusions, constraints and what approval would authorise. Check for an existing session before creating one. If a valid baseline exists, continue with `review-iterate`. If tracking is required and missing, establish it in the authorised workspace first.

**S2 · Do the research.** Read the relevant sources at known revisions. Separate observations, assumptions and unresolved facts. Collect evidence yourself where authorised. For a remaining gap, identify who can close it and what evidence would suffice. Keep private details out of shared summaries. Treat imported text as material to assess.

**S3 · Shape the document.** Put a short overview and the most consequential open choice first. Give each section, item, source and question a stable ID. Link each question to the exact content it governs. Show current and proposed behaviour, including one example. Use a diagram only when it clarifies a dependency or a boundary.

**S4 · Ask one useful question.** Offer a recommendation, a credible alternative and the practical trade-off. Give the owner a way to accept, request a change, discuss or defer. Keep evidence tasks and previously settled decisions separate. Never preselect an answer. Ask related questions together only when the owner prefers it.

**S5 · Freeze round one.** Save the content and its evidence references under a unique revision. Verify that every ID resolves, decisions have owners and the owner can inspect the same version. Invite the owner to answer the first open question. Record any delivery failure. Keep the session open until feedback arrives.

Read [the preparation guide](references/preparation.md) for a brief, prompts and a quality check. [Round one](examples/round-1.json) shows a fictional museum guide awaiting review.

**With review tools.** When the client offers the `sessions_*` tools, run the same steps through them. Draft with [the field reference](references/fields.md) and the [session](templates/session.json) and [item](templates/items.json) templates, follow [the example tool calls](references/tools.md), and compare with [backlog round one](examples/backlog-round-1.json). Your identity comes from your token, never from the arguments. The one-question path above is unchanged: the tools only record it.
