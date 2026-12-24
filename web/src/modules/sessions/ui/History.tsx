// The session's history, oldest first and page by page, and what the latest revision did to
// earlier answers. The two load on their own, so one failing never hides the other, and impacts
// wait for a first published revision.
import { useEffect, useRef, useState } from 'react';

import type { HistoryPage, Impacts } from '../domain/schemas.ts';
import type { Workspace } from './context.ts';

export function History({ ws }: { ws: Workspace }) {
  const { api, session } = ws;
  const [events, setEvents] = useState<HistoryPage['events']>([]);
  const [next, setNext] = useState<number | null>(null);
  const [impacts, setImpacts] = useState<Impacts>();
  const [error, setError] = useState('');
  const [impactError, setImpactError] = useState('');
  // The later page being loaded (its cursor) and the cursor already asked for. Reads are serial,
  // so a reload never overtakes a later page; a reload starts the paging again.
  const [loadingFrom, setLoadingFrom] = useState<number | null>(null);
  const asked = useRef<number | null>(null);
  // The later-page request whose end may clear `asked` and `loadingFrom`: a request that ends
  // after a newer one began (a reload came between them) touches neither.
  const pending = useRef<object | null>(null);
  const published = session.revision > 0;
  // Which load of the first page the list is built on. A later page joins the list only if no
  // reload began after it was asked for (else its cursor belongs to the old list: a gap), and
  // while the first page is re-read Load later says so and asks for nothing.
  const load = `${session.id}:${String(session.version)}:${String(ws.loaded)}`;
  const current = useRef(load);
  const [settled, setSettled] = useState<string>();
  const rereading = settled !== load;

  useEffect(() => {
    let live = true;
    asked.current = null;
    current.current = load;
    api.history(session.id, 0).then(
      (page) => {
        if (!live) return;
        setError('');
        setEvents(page.events);
        setNext(page.next_cursor);
        setSettled(load);
      },
      () => {
        if (!live) return;
        setError('History could not be loaded. Reload the session to try again.');
        setSettled(load);
      },
    );
    return () => {
      live = false;
    };
    // `ws.loaded` too: a reload retries a failed load even when the version has not moved.
  }, [api, session.id, session.version, ws.loaded, load]);

  useEffect(() => {
    if (!published) return;
    let live = true;
    api.impacts(session.id, session.revision).then(
      (found) => {
        if (!live) return;
        setImpactError('');
        setImpacts(found);
      },
      () => {
        if (!live) return;
        // Never leave an older answer standing as this revision's impact.
        setImpacts(undefined);
        setImpactError('The impact of this revision could not be loaded. Reload to try again.');
      },
    );
    return () => {
      live = false;
    };
  }, [api, published, session.id, session.revision, session.version, ws.loaded]);

  return (
    <div className="stack">
      {error && <p role="alert">{error}</p>}
      <section aria-label="Impact of this revision">
        {!published ? (
          <p className="muted">Not published yet: nothing has been answered.</p>
        ) : impacts?.revision === session.revision ? (
          <>
            <h3>Impact of revision {String(impacts.revision)}</h3>
            <p>
              {Object.entries(impacts.counts)
                .filter(([, n]) => n > 0)
                .map(([status, n]) => `${status.replace('_', ' ')}: ${String(n)}`)
                .join(' · ') || 'No answers yet.'}
            </p>
            {impacts.document_changes.length > 0 && (
              <ul>
                {impacts.document_changes.map((c, i) => (
                  <li key={i}>
                    {c.record} · {c.field}: {c.reason}
                  </li>
                ))}
              </ul>
            )}
          </>
        ) : (
          impactError && <p role="alert">{impactError}</p>
        )}
      </section>
      <h3>History</h3>
      {events.length ? (
        <ol aria-label="History, oldest first">
          {events.map((e, i) => (
            <li key={i}>
              v{String(e.version)} · {e.action}
              {e.actor ? ` by ${e.actor.id}` : ''}
              {e.at ? ` at ${e.at}` : ''}
              {e.imported ? ' · imported' : ''}
              {Object.entries(e.session_changed).map(([what, values]) => (
                <span key={what}>
                  {' · '}
                  {what === 'order' ? 'reordered' : what}: {values.join(', ')}
                </span>
              ))}
            </li>
          ))}
        </ol>
      ) : (
        !error && <p className="muted">No history yet.</p>
      )}
      {next !== null && (
        <button
          type="button"
          // One request per cursor: disabled while it runs, and a cursor already asked for is
          // never asked again (two presses would append the same page twice).
          disabled={loadingFrom === next}
          aria-disabled={rereading || undefined}
          aria-describedby={rereading ? 'history-rereading' : undefined}
          onClick={() => {
            if (rereading || asked.current === next) return;
            asked.current = next;
            setLoadingFrom(next);
            const from = load;
            const mine = {};
            pending.current = mine;
            void ws.writer
              .read(async () => {
                const page = await api.history(session.id, next);
                if (current.current !== from) return; // a reload began: its list starts afresh
                setEvents((before) => [...before, ...page.events]);
                setNext(page.next_cursor);
              })
              .then((ok) => {
                if (pending.current !== mine) return;
                pending.current = null;
                // A failed read may be tried again for the same cursor.
                if (!ok) asked.current = null;
                setLoadingFrom(null);
              });
          }}
        >
          Load later history
        </button>
      )}
      {next !== null && rereading && (
        <p className="muted" id="history-rereading" role="status">
          Reloading the first page of history: later pages can be loaded once it is back.
        </p>
      )}
    </div>
  );
}
