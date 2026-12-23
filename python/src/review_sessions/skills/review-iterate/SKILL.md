---
name: review-iterate
description: Process human answers and comments, investigate evidence, revise a draft and explain which decisions need another look. Use whenever feedback arrives or a reviewed source changes.
---

# Run the next round

Start with the exact revision the owner saw, their feedback and the latest draft. Work in a private record when no service exists. The example illustrates the procedure independently of any API.

**I1 · Read before writing.** Match the session, revision, item and actor. Recover earlier decisions, open threads and evidence tasks. If the draft advanced, compare versions before applying feedback. Preserve the earlier answer on the version it addressed. A missing baseline requires a fresh review of the affected scope.

**I2 · Capture intent.** Record the response and accompanying draft comment together as one event. Give it a stable ID so a retry cannot duplicate it. Preserve an exact quote with the section ID, revision and location where available. Append edits, archive and restore events to history. An archived comment can still contain an unresolved requirement.

**I3 · Act on the feedback.** Separate actionable changes, questions and evidence gaps. Investigate what you can. Reply to each thread with the action taken, evidence, remaining uncertainty or reason for disagreement. If an acceptance includes a condition, resolve that condition before treating the decision as settled.

**I4 · Publish a focused revision.** Save a new immutable version with its predecessor. For every affected decision, show the earlier text, new text, practical consequence and why the prior response may no longer fit. Preserve unchanged decisions and say why they still apply. Keep all original responses in history. Do not copy a sign-off to a different revision.

**I5 · Return the smallest useful request.** Lead with one unresolved decision and link its evidence. Distinguish an owner choice from work the team still owes. If the reviewer cannot act yet, state the blocker and the next check. Repeat until the scope is settled, then use `review-close`.

See [change impact and prompts](references/change-impact.md) and [round two](examples/round-2.json).

**With review tools.** When the client offers the `sessions_*` tools, [the example tool calls](references/tools.md) map each step to a call. They cover reading from a cursor, recording a choice with its anchored comment in one write, explaining impact with the server's reasons, and the quality checks before the next request. [Backlog round two](examples/backlog-round-2.json) shows a decision that needs another look beside decisions that still apply.
