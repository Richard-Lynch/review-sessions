// One review card, read-only, with its feedback beside it (or below it on a narrow screen).
import { useId, useRef } from 'react';

import type { Row } from '../domain/review.ts';
import { Blocks } from './Blocks.tsx';
import type { Workspace } from './context.ts';
import { FeedbackPanel } from './FeedbackPanel.tsx';
import type { Keep } from './KeptText.tsx';
import { ImpactChanges } from './ImpactChanges.tsx';

const STATUS: Record<Row['status'], string> = {
  current: 'Answered',
  needs_review: 'Changed: review again',
  unresolved_baseline: 'Changed: earlier answer unresolved',
  retired: 'Retired',
  unanswered: 'Unanswered',
  no_decision: 'For reference: no decision',
};

export function CardView({ row, ws, keep }: { row: Row; ws: Workspace; keep?: Keep | undefined }) {
  const { card, impact, status } = row;
  const { session } = ws;
  const body = useRef<HTMLDivElement>(null);
  const ids = useId();
  const references = session.content.references.filter((r) => card.evidence.includes(r.id));

  return (
    <div className="group">
      <article
        className={status === 'needs_review' ? 'card changed' : 'card'}
        aria-labelledby={`${ids}-t`}
        // Focusable from script only: the unsent-text notice moves focus to the card it shows.
        tabIndex={-1}
      >
        <div className="line">
          <span className="tag">{card.id}</span>
          <span className="counter">{STATUS[status]}</span>
        </div>
        <h3 id={`${ids}-t`}>{card.title}</h3>
        {impact && <ImpactChanges impact={impact} name={card.id} ws={ws} />}
        <div ref={body} className="body">
          <Blocks source={card.body} />
        </div>
        {card.recommendation && (
          <p>
            <b>Recommended:</b> {card.recommendation}
          </p>
        )}
        {card.alternatives.map((a, i) => (
          <p key={i}>
            <b>Alternative:</b> {a}
          </p>
        ))}
        {card.depends_on.length > 0 && <p>Depends on {card.depends_on.join(', ')}</p>}
        {references.map((r) => (
          <details key={r.id}>
            <summary>
              {r.id} · {r.title}
            </summary>
            <p>{r.excerpt}</p>
            <small>
              {r.locator} · {r.version}
            </small>
          </details>
        ))}
      </article>
      <FeedbackPanel
        target={{ id: card.id, name: card.id, body: card.body, decides: card.kind === 'question' }}
        impact={impact}
        status={status}
        ws={ws}
        source={body}
        keep={keep}
      />
    </div>
  );
}
