// The review page: progress, a search, combinable filters, the dependency graph and the cards.
// Filter totals, the graph selection and the rows shown come from one `view`, so they agree.
import { useState } from 'react';

import type { Filter } from '../domain/review.ts';
import { cardGraph, FILTERS, isDecision, rows, view } from '../domain/review.ts';
import { CardView } from './CardView.tsx';
import type { Workspace } from './context.ts';
import { useDraft } from './drafts.ts';
import { Graph } from './Graph.tsx';
import { KeptText, NOT_SENT } from './KeptText.tsx';

export function Review({ ws }: { ws: Workspace }) {
  const [query, setQuery] = useState('');
  const [chosen, setChosen] = useState<Filter[]>([]);
  const [selected, setSelected] = useState<string>();
  // Text typed on a card the session no longer has stays in view, read-only, until dismissed.
  const [gone, setGone] = useState<{ label: string; text: string }[]>([]);
  useDraft(gone.length > 0);
  const all = rows(ws.session);
  const { visible, totals } = view(all, query, chosen, selected);
  const graph = cardGraph(all);
  const decisions = all.filter(isDecision);
  const answered = decisions.filter((r) => r.status === 'current').length;
  const filtered = query !== '' || chosen.length > 0 || selected !== undefined;

  const keptList = gone.map((g, i) => (
    <KeptText
      key={`${g.label}:${String(i)}`}
      label={g.label}
      text={g.text}
      reason={`That card is no longer in this session, so this can no longer be posted. ${NOT_SENT}`}
      dismiss={() => {
        setGone((all) => all.filter((x) => x !== g));
      }}
    />
  ));
  if (!all.length) {
    // Text typed on cards the session no longer has stays in view here too.
    return (
      <div className="stack">
        {keptList}
        <p className="muted">
          This proposal has no review cards. Its items, and feedback on each, are in Backlog;
          Handover has readiness, signing and the exports.
        </p>
      </div>
    );
  }
  return (
    <div className="stack">
      {decisions.length > 0 ? (
        <p>
          <progress value={answered} max={decisions.length} aria-label="Answered questions" />{' '}
          {String(answered)} of {String(decisions.length)} questions answered
        </p>
      ) : (
        <p className="muted">No questions to answer: these cards take comments only.</p>
      )}
      <div className="filters" role="search">
        <label>
          Find a card
          <input
            type="search"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
            }}
          />
        </label>
        <fieldset>
          <legend>Show</legend>
          <div className="actions">
            {FILTERS.map((name) => (
              <button
                key={name}
                type="button"
                aria-pressed={name === 'All' ? !chosen.length : chosen.includes(name)}
                onClick={() => {
                  // Filters combine: each toggles on its own; All clears them.
                  if (name === 'All') setChosen([]);
                  else if (chosen.includes(name)) setChosen(chosen.filter((f) => f !== name));
                  else setChosen([...chosen, name]);
                }}
              >
                {name} ({String(totals[name])})
              </button>
            ))}
            <button
              type="button"
              disabled={!filtered}
              onClick={() => {
                setQuery('');
                setChosen([]);
                setSelected(undefined);
              }}
            >
              Reset filters
            </button>
          </div>
        </fieldset>
      </div>
      {graph.edges.length > 0 && (
        <Graph
          label="Card dependencies"
          verb="depends on"
          nodes={graph.nodes}
          edges={graph.edges}
          selected={selected}
          onSelect={setSelected}
        />
      )}
      <p role="status" className="muted">
        Showing {String(visible.length)} of {String(all.length)} cards
        {selected ? ` near ${selected}` : ''}.
      </p>
      {keptList}
      {/* Hidden, not unmounted: a filtered-out card keeps its unsaved draft. */}
      {all.map((r) => (
        <div key={r.card.id} hidden={!visible.includes(r)}>
          <CardView
            row={r}
            ws={ws}
            keep={(label, text) => {
              setGone((all) => [...all, { label, text }]);
            }}
          />
        </div>
      ))}
    </div>
  );
}
