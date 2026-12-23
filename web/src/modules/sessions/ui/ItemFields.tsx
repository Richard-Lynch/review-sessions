// Every field of an item that the details do not show in their own rows, read-only, so a field
// the server adds is never invisible; and the backlog report's totals, milestones and diagnostics.
import { Fragment } from 'react';

import type { Item, Session } from '../domain/schemas.ts';

/** The keys the item details show in their own rows (Backlog.tsx `Details`). */
const SHOWN = new Set([
  'key',
  'kind',
  'archived',
  'title',
  'body',
  'owner',
  'repository',
  'labels',
  'milestone',
  'status',
  'file_count',
  'files',
  'size',
  'tokens',
  'minutes',
  'scope',
  'acceptance',
  'changes',
  'proof',
  'discussion',
]);

const NAMES: Partial<Record<string, string>> = {
  id: 'ID',
  blockers: 'Blocked by',
  evidence: 'Evidence',
  external: 'External links',
  custom_kind: 'Custom kind',
  review_status: 'Review status',
  created_at: 'Created',
  updated_at: 'Updated',
  provided: 'Fields provided',
  cleared: 'Fields cleared',
};

function name(key: string): string {
  return NAMES[key] ?? key.charAt(0).toUpperCase() + key.slice(1).replaceAll('_', ' ');
}

function empty(value: unknown): boolean {
  if (value === null || value === undefined || value === '') return true;
  if (Array.isArray(value)) return value.length === 0;
  return typeof value === 'object' && Object.keys(value).length === 0;
}

function Value({ field, value, session }: { field: string; value: unknown; session: Session }) {
  if (empty(value)) return <>—</>;
  // Evidence names references: show what each one is, as a card's references are shown.
  if (field === 'evidence' && Array.isArray(value)) {
    return (
      <ul>
        {value.map((id) => {
          const ref = session.content.references.find((r) => r.id === id);
          return (
            <li key={String(id)}>
              {ref
                ? `${ref.id} · ${ref.title}${ref.version ? ` ${ref.version}` : ''}${ref.locator ? ` · ${ref.locator}` : ''}`
                : String(id)}
              {ref?.excerpt && <blockquote>{ref.excerpt}</blockquote>}
            </li>
          );
        })}
      </ul>
    );
  }
  if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') {
    return <span className="prewrap">{String(value)}</span>;
  }
  if (Array.isArray(value) && value.every((v) => typeof v === 'string')) {
    return (
      <ul>
        {value.map((v, i) => (
          <li key={i}>{v}</li>
        ))}
      </ul>
    );
  }
  return (
    <pre className="prewrap">
      <code>{JSON.stringify(value, null, 2)}</code>
    </pre>
  );
}

/** The item's other fields, in key order. */
export function OtherFields({ item, session }: { item: Item; session: Session }) {
  const rest = Object.entries(item)
    .filter(([k]) => !SHOWN.has(k))
    .sort(([a], [b]) => a.localeCompare(b));
  return (
    <>
      {rest.map(([k, v]) => (
        <Fragment key={k}>
          <dt>{name(k)}</dt>
          <dd>
            <Value field={k} value={v} session={session} />
          </dd>
        </Fragment>
      ))}
    </>
  );
}

function totals(t: { items: number; minutes: number; tokens: number }): string {
  return `${String(t.items)} items · ${String(t.minutes)} minutes · ${String(t.tokens)} tokens`;
}

/** The backlog report: rolled-up totals, per milestone, and the server's diagnostics. */
export function BacklogReport({ session }: { session: Session }) {
  const { report } = session;
  const milestones = Object.entries(report.milestones).sort(([a], [b]) => a.localeCompare(b));
  return (
    <section aria-label="Backlog report" className="stack">
      <dl className="fields">
        <dt>Total</dt>
        <dd>{totals(report.totals)}</dd>
        {milestones.map(([m, t]) => (
          <Fragment key={m}>
            <dt>Milestone {m}</dt>
            <dd>{totals(t)}</dd>
          </Fragment>
        ))}
      </dl>
      {report.diagnostics.length > 0 && (
        <>
          <h4>Diagnostics</h4>
          <ul>
            {report.diagnostics.map((d) => (
              <li key={d}>{d}</li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

/** One item's rolled-up totals (itself and everything under it), as the report gives them. */
export function RolledUp({ of }: { of: { items: number; minutes: number; tokens: number } }) {
  return <>{totals(of)}</>;
}
