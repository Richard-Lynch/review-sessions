// What changed in a record since the revision its answer was given on (the impact's baseline),
// before and after, for a review card and a backlog item alike. A change the server clipped can be
// compared in full from the two revisions' records. The server lists at most 50 changes: any it
// left out are counted in a notice, with where the reader can see them, so nobody decides or signs
// believing the list is complete.
import { useState } from 'react';

import { own } from '../domain/review.ts';
import type { Change, Impact } from '../domain/schemas.ts';
import type { Workspace } from './context.ts';

function show(value: unknown): string {
  return typeof value === 'string' ? value : JSON.stringify(value);
}

/** A clipped change in full: the field from the baseline revision's record and the current one. */
function FullCompare({
  change,
  baseline,
  ws,
}: {
  change: Change;
  baseline: number;
  ws: Workspace;
}) {
  const [pair, setPair] = useState<{ before: string; after: string }>();
  const { api, session, writer } = ws;
  if (pair) {
    return (
      <div role="group" aria-label={`Full ${change.field} of ${change.record}`}>
        <dd>
          <del>
            Before (R{String(baseline)}): {pair.before}
          </del>
        </dd>
        <dd>
          <ins>
            Now (R{String(session.revision)}): {pair.after}
          </ins>
        </dd>
      </div>
    );
  }
  return (
    <dd>
      <span className="muted">Clipped by the server. </span>
      <button
        type="button"
        disabled={writer.busy}
        onClick={() =>
          void writer.read(async () => {
            const [a, b] = await Promise.all([
              api.record(session.id, change.record, baseline),
              api.record(session.id, change.record, session.revision),
            ]);
            setPair({
              before: show(own(a.record, change.field)),
              after: show(own(b.record, change.field)),
            });
          })
        }
      >
        Compare the full {change.field}
      </button>
    </dd>
  );
}

export function ImpactChanges({
  impact,
  name,
  ws,
}: {
  impact: Impact;
  name: string;
  ws: Workspace;
}) {
  const { session } = ws;
  const baseline = impact.baseline ?? 0;
  const omitted = impact.changes_omitted;
  // The revision Backlog's own Compare uses (Backlog.tsx `base`).
  const compare = session.state === 'draft' ? session.revision : session.revision - 1;
  if (!impact.changes.length && omitted === 0) return null;
  return (
    <div className="notice" role="group" aria-label={`What changed in ${name}`}>
      <strong>What changed since R{String(baseline)}</strong>
      {omitted > 0 && (
        <p role="status">
          <strong>
            {String(omitted)} further {omitted === 1 ? 'change is' : 'changes are'} not shown here.
          </strong>{' '}
          The list stops at {String(impact.changes.length)}. Every record of this revision, in full,
          is in Download handover on the Handover tab
          {compare >= 1 &&
            `; Compare with revision ${String(compare)} on the Backlog tab lists each backlog item that changed since revision ${String(compare)}`}
          .
        </p>
      )}
      {impact.changes.map((c, i) => (
        <dl key={i}>
          <dt>
            {c.record} · {c.field} · {c.reason}
          </dt>
          <dd>
            <del>Before: {show(c.before)}</del>
          </dd>
          <dd>
            <ins>Now: {show(c.after)}</ins>
          </dd>
          {c.truncated && baseline > 0 && (
            <FullCompare
              key={`${c.record}:${c.field}:${String(baseline)}:${String(session.revision)}`}
              change={c}
              baseline={baseline}
              ws={ws}
            />
          )}
        </dl>
      ))}
    </div>
  );
}
