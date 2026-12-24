// The sessions module's page: connect with a token (kept in memory only), then the index or one
// session's workspace, with a stable #session=<id> link that a reload restores.
import type { KeyboardEvent } from 'react';
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  useSyncExternalStore,
} from 'react';

import type { Session } from '../domain/schemas.ts';
import { IDENTIFIER } from '../domain/schemas.ts';
import type { Connect, SessionsApi } from '../ports/SessionsApi.ts';
import { Backlog } from './Backlog.tsx';
import { DraftsContext, PlaceContext, useDrafts } from './drafts.ts';
import type { Guard } from './guardedApi.ts';
import { guarded } from './guardedApi.ts';
import { HandoverPanel } from './Handover.tsx';
import { History } from './History.tsx';
import { Review } from './Review.tsx';
import { link, linked } from './links.ts';
import { Reconnect } from './Reconnect.tsx';
import { SessionIndex } from './SessionIndex.tsx';
import type { Outcome, Writer } from './useWriter.ts';
import { useLatest } from './useLatest.ts';
import { useWriter } from './useWriter.ts';

const TABS = ['Review', 'Backlog', 'History', 'Handover'] as const;
type Tab = (typeof TABS)[number];
// Each tab's name, as the place around the forms in it (named in the leave prompt).
const PLACES: Record<Tab, readonly string[]> = {
  Review: ['Review'],
  Backlog: ['Backlog'],
  History: ['History'],
  Handover: ['Handover'],
};

function Status({
  outcome,
  refused,
  dismiss,
  reload,
}: {
  outcome: Outcome;
  refused: string | undefined;
  dismiss: () => void;
  reload: (() => void) | undefined;
}) {
  return (
    <div className="status">
      <p role="status" aria-live="polite">
        {refused ??
          (outcome.kind === 'working'
            ? 'Working…'
            : outcome.kind === 'saved'
              ? outcome.message
              : '')}
      </p>
      {refused && (
        <button type="button" onClick={dismiss}>
          Dismiss
        </button>
      )}
      {(outcome.kind === 'conflict' || outcome.kind === 'failed') && (
        <div role="alert" className="notice">
          <p>{outcome.message}</p>
          <p>{outcome.recovery}</p>
          {outcome.kind === 'conflict' && reload && (
            <button type="button" onClick={reload}>
              Reload the latest version
            </button>
          )}
        </div>
      )}
    </div>
  );
}

function Tabs({ tab, choose }: { tab: Tab; choose: (t: Tab) => void }) {
  const refs = useRef(new Map<Tab, HTMLButtonElement>());
  function key(e: KeyboardEvent, i: number) {
    const step = e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? -1 : 0;
    const next =
      e.key === 'Home'
        ? TABS[0]
        : e.key === 'End'
          ? TABS.at(-1)
          : step
            ? TABS.at((i + step) % TABS.length)
            : undefined;
    if (!next) return;
    e.preventDefault();
    choose(next);
    refs.current.get(next)?.focus();
  }
  return (
    <div role="tablist" aria-label="Workspace" className="tabs">
      {TABS.map((t, i) => (
        <button
          key={t}
          ref={(node) => {
            if (node) refs.current.set(t, node);
          }}
          role="tab"
          type="button"
          id={`tab-${t}`}
          aria-selected={tab === t}
          aria-controls={`panel-${t}`}
          tabIndex={tab === t ? 0 : -1}
          onClick={() => {
            choose(t);
          }}
          onKeyDown={(e) => {
            key(e, i);
          }}
        >
          {t}
        </button>
      ))}
    </div>
  );
}

function SessionView({
  api,
  writer,
  session,
  update,
  loaded,
}: {
  api: SessionsApi;
  writer: Writer;
  session: Session;
  update: (s: Session) => void;
  loaded: number;
}) {
  const [tab, setTab] = useState<Tab>('Review');
  // Handover mounts on its first visit and then stays, so a signer's unsaved exception drafts and
  // approvals survive a tab change.
  const [visited, setVisited] = useState<Tab[]>(['Review']);
  const choose = (next: Tab) => {
    setTab(next);
    setVisited((all) => (all.includes(next) ? all : [...all, next]));
  };
  const ws = { api, session, writer, update, loaded };
  return (
    <div>
      <p className="tag">
        {session.state} · revision {String(session.revision)} · version {String(session.version)} ·{' '}
        {session.role}
      </p>
      <h2>{session.title}</h2>
      <Tabs tab={tab} choose={choose} />
      {TABS.map((t) => (
        <div
          key={t}
          role="tabpanel"
          id={`panel-${t}`}
          aria-labelledby={`tab-${t}`}
          hidden={tab !== t}
        >
          {/* Review, Backlog and a visited Handover stay mounted: their unsaved drafts survive a
              tab change. History is read afresh on each visit. */}
          <PlaceContext value={PLACES[t]}>
            {t === 'Review' && <Review ws={ws} />}
            {t === 'Backlog' && <Backlog ws={ws} />}
            {t === 'History' && tab === t && <History ws={ws} />}
            {/* Per revision: drafts and approvals belong to the revision they were made for; typed text from a revision left behind stays in view (HandoverPanel). */}
            {t === 'Handover' && visited.includes(t) && <HandoverPanel ws={ws} />}
          </PlaceContext>
        </div>
      ))}
    </div>
  );
}

export function Connected({
  guard,
  connect,
  disconnect,
}: {
  /** The page's connection: one API object for as long as the page is connected. */
  guard: Guard;
  /** Builds a connection for a token given in place (Reconnect). */
  connect: Connect;
  /** Back to the Connect form. */
  disconnect: () => void;
}) {
  const api = guard.api;
  const writer = useWriter();
  // A token the server does not accept (401) is asked for again in place: the view, its tabs and
  // everything typed stay (https://github.com/Richard-Lynch/review-sessions/issues/21).
  const subscribe = useCallback((listener: () => void) => guard.subscribe(listener), [guard]);
  const isLapsed = useCallback(() => guard.lapsed(), [guard]);
  const lapsed = useSyncExternalStore(subscribe, isLapsed);
  // The page's status when the reader carried on with a new token: the "connected again" line
  // shows only while that is still the status, so it goes once anything new is said. `next`
  // until the status the resume itself sets has settled. `reread` says the view could not be
  // read again over the new token.
  const [reconnected, setReconnected] = useState<Outcome | 'next'>();
  const [reread, setReread] = useState(true);
  // Adjusted while rendering (not in an effect), once the resume's own read or clear has settled.
  if (reconnected === 'next' && !writer.busy) setReconnected(writer.outcome);
  const refocus = useRef<Element | null>(null);
  // Focus goes back once the view is read again (a control the read disables can't take it
  // before), and only if it is still nowhere in particular: the panel it was in has gone.
  useEffect(() => {
    if (lapsed || writer.busy) return;
    const back = refocus.current;
    refocus.current = null;
    if (!back || (document.activeElement && document.activeElement !== document.body)) return;
    if (back instanceof HTMLElement && back.isConnected) back.focus();
    else document.querySelector<HTMLElement>('[role="tab"][aria-selected="true"]')?.focus();
  }, [lapsed, writer.busy]);
  // Bumped by "All sessions", so the index loads again even when it is already shown. Each index
  // opens a session only while it is still the current one: an answer that returns after the
  // reader chose All sessions again is ignored.
  const [listing, setListing] = useState(0);
  const listed = useRef(0);
  const [wanted, setWanted] = useState(() => linked(window.location.hash));
  // The session the reader is on. An answer for any other (a read or write that returns after the
  // reader went to the index or opened another session) is ignored, never shown.
  const showing = useRef(wanted);
  const onIt = useCallback((id: string) => id === showing.current, []);
  const latest = useLatest(api, onIt);
  const { current, show: setSession } = latest;
  const session = current?.session;

  useEffect(() => {
    if (!wanted) return;
    showing.current = wanted;
    void writer.read(async () => {
      setSession(await api.read(wanted));
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `writer` is a new object each render; open each link once
  }, [api, wanted]);

  // Leaving discards every unsaved draft in view, so while any is typed the reader is asked
  // first: stay, or discard and leave. The guard never saves or sends anything.
  const drafts = useDrafts();
  const [leaving, setLeaving] = useState<{
    go: () => void;
    /** Where Discard and leave goes, as the prompt says it. */
    where: string;
    /** Set once a later request to leave replaced the first destination. */
    changed: boolean;
    back: Element | null;
    /** Each request's own Stay step, in the order they were asked. */
    stays: (() => void)[];
    /** The page's status when the prompt opened: only a later one is said in the prompt. */
    since: Outcome;
    /** Whether the token was already refused when the prompt opened. */
    lapsedAtOpen: boolean;
  }>();
  // The places are read live while the prompt is open: a save that lands, or a sent form that
  // clears, leaves the list at once. The page behind the prompt is inert meanwhile, so nothing
  // new can be typed into it.
  const subscribeDrafts = useCallback(
    (listener: () => void) => drafts.subscribe(listener),
    [drafts],
  );
  const draftsVersion = useCallback(() => drafts.version(), [drafts]);
  useSyncExternalStore(subscribeDrafts, draftsVersion);
  const places = leaving ? drafts.places() : [];
  const stay = useRef<HTMLButtonElement>(null);
  // Whether the prompt is open, read by a request that ends while it is (the index's create or
  // import): it must neither navigate nor ask again.
  const prompted = useRef(false);
  // The page's status as it is now, for a prompt opened by an answer whose own status (a create's
  // "Draft created") was set after the render that made the callback: only a later one is said.
  const outcomeNow = useRef(writer.outcome);
  useLayoutEffect(() => {
    outcomeNow.current = writer.outcome;
  });
  // Counts every leave that went through (confirmed in the prompt, or with nothing typed) and
  // every session opened or index shown: the index acts on a create's or an import's answer only
  // if nothing of the kind happened since it was sent.
  const departed = useRef(0);
  /** A leave goes through: answers still pending for the place left are not acted on, and no
   * prompt stays open over the page that has gone. */
  function depart() {
    departed.current += 1;
    if (prompted.current) {
      prompted.current = false;
      setLeaving(undefined);
    }
  }
  // Where focus goes once the prompt has closed with Stay: only then is the page no longer inert.
  const returnTo = useRef<Element | 'reconnect' | null>(null);
  // A request to leave while the prompt is open (the address changed: browser Back, or an edited
  // address; inert does not stop those) takes the place of the first: Discard and leave goes to
  // the latest destination, and the prompt says so. Focus still returns to where it was before the
  // prompt opened, and every request's Stay step runs on Stay. With nothing typed any more, the
  // prompt closes and the page leaves: no prompt stays open over a page that has gone.
  function leave(go: () => void, where: string, onStay?: () => void) {
    const stays = onStay ? [onStay] : [];
    if (!drafts.any()) {
      depart();
      go();
      return;
    }
    if (prompted.current) {
      setLeaving((now) =>
        now
          ? {
              ...now,
              go,
              where,
              // Marked whenever the destination is replaced, even by one of the same kind.
              changed: true,
              stays: [...now.stays, ...stays],
            }
          : now,
      );
      return;
    }
    prompted.current = true;
    setLeaving({
      go,
      where,
      changed: false,
      back: document.activeElement,
      stays,
      since: outcomeNow.current,
      lapsedAtOpen: guard.lapsed(),
    });
  }
  useEffect(() => {
    if (leaving) {
      stay.current?.focus();
      return;
    }
    const back = returnTo.current;
    returnTo.current = null;
    if (back === 'reconnect') {
      document
        .querySelector<HTMLElement>('form[aria-label="Reconnect with a token"] input[name="token"]')
        ?.focus();
      return;
    }
    if (back instanceof HTMLElement && back.isConnected) back.focus();
  }, [leaving]);
  function stayHere() {
    for (const step of leaving?.stays ?? []) step();
    // A token asked for behind the prompt was never seen: unless the reader was typing, focus
    // goes to its field.
    const back = leaving?.back ?? null;
    const field =
      back instanceof HTMLTextAreaElement ||
      back instanceof HTMLSelectElement ||
      (back instanceof HTMLInputElement && back.type !== 'button' && back.type !== 'submit');
    returnTo.current =
      guard.lapsed() && leaving && !leaving.lapsedAtOpen && !field ? 'reconnect' : back;
    prompted.current = false;
    setLeaving(undefined);
  }
  function discardAndLeave() {
    const go = leaving?.go;
    depart();
    go?.();
  }
  // The browser's own leave (closing or reloading the tab, another address): its standard prompt,
  // only while a draft is typed.
  useEffect(() => {
    const ask = (e: BeforeUnloadEvent) => {
      if (drafts.any()) e.preventDefault();
    };
    window.addEventListener('beforeunload', ask);
    return () => {
      window.removeEventListener('beforeunload', ask);
    };
  }, [drafts]);
  // A link to another session (the address's #session=<id> changed): opened like the index
  // opens one, after asking. Staying puts the address back to the session in view.
  const shownId = session?.id;
  useEffect(() => {
    const follow = () => {
      const next = linked(window.location.hash);
      if (!next || next === showing.current) return;
      const here = shownId;
      leave(
        () => {
          writer.clear();
          latest.forget();
          setWanted(next);
        },
        // Named only when the address holds a valid identifier: anything else is not echoed.
        IDENTIFIER.test(next) ? `the linked session ${next}` : 'the linked session',
        () => {
          window.history.replaceState(null, '', here ? link(here) : '#sessions');
        },
      );
    };
    window.addEventListener('hashchange', follow);
    return () => {
      window.removeEventListener('hashchange', follow);
    };
  });

  function open(next: Session) {
    depart();
    window.history.replaceState(null, '', link(next.id));
    setWanted(undefined);
    showing.current = next.id;
    setSession(next);
  }
  function index() {
    depart();
    listed.current += 1;
    setListing(listed.current);
    window.history.replaceState(null, '', '#sessions');
    writer.clear();
    setWanted(undefined);
    showing.current = undefined;
    latest.forget();
  }
  const reload = session
    ? () =>
        void writer.read(async () => {
          setSession(await api.read(session.id));
        })
    : undefined;
  function resume(next: SessionsApi, back: Element | null) {
    refocus.current = back ?? document.body;
    guard.resume(next);
    setReread(true);
    // Read now, not as of the render that made this function: a request may have settled since.
    const outcome = outcomeNow.current;
    const busy = outcome.kind === 'working';
    const wrote =
      (outcome.kind === 'failed' && !outcome.read) ||
      outcome.kind === 'conflict' ||
      outcome.kind === 'saved';
    if (session && (wrote || busy)) {
      // Read again directly, not through the writer: its status (a write the server refused, or
      // one whose answer was lost) is still true and stays in view until the reader acts again.
      // A request still in flight (a write whose answer is held) settles into its own outcome,
      // which a read queued behind it would overwrite.
      const id = session.id;
      // Busy: the line is measured against whatever the request in flight settles into.
      setReconnected(busy ? 'next' : outcome);
      api.read(id).then(setSession, () => {
        // A 401 asks for a token again (the guard lapses); anything else is said in the line.
        setReread(false);
      });
    } else if (session && reload) {
      // Only a read was refused: reading again through the writer answers its notice.
      setReconnected('next');
      reload();
    } else if (wanted) {
      // A link whose first read was refused: it is opened now, over the new token.
      setReconnected('next');
      void writer.read(async () => {
        setSession(await api.read(wanted));
      });
    } else {
      // The index: only reads were refused here, so their notice goes.
      setReconnected('next');
      writer.clear();
    }
  }

  return (
    <DraftsContext value={drafts}>
      <div aria-busy={writer.busy}>
        {/* While the leave prompt is open only the prompt can be used: the rest is inert. */}
        <div className="line" inert={leaving !== undefined}>
          <button
            type="button"
            onClick={() => {
              leave(index, 'the session list');
            }}
          >
            All sessions
          </button>
          <div className="actions">
            {session && (
              <button type="button" onClick={reload} disabled={writer.busy}>
                Reload
              </button>
            )}
            <button
              type="button"
              onClick={() => {
                leave(() => {
                  disconnect();
                }, 'the connect screen, disconnecting');
              }}
            >
              Disconnect
            </button>
          </div>
        </div>
        {lapsed && (
          // Inert with the rest while the leave prompt is open: only the prompt can be used.
          <div inert={leaving !== undefined}>
            <Reconnect
              connect={connect}
              session={session}
              accepted={guard.accepted()}
              prompting={leaving !== undefined}
              resume={resume}
            />
          </div>
        )}
        {/* Always mounted, so the line is announced when it appears. */}
        <p role="status">
          {reconnected !== undefined &&
            reconnected === writer.outcome &&
            !lapsed &&
            (reread
              ? 'Connected again. What the server refused was not sent: press it again to send it.'
              : 'Connected again, but the session could not be read again: use Reload to see it. What the server refused was not sent: press it again to send it.')}
        </p>
        {leaving && (
          <div
            role="alertdialog"
            aria-labelledby="leave-title"
            aria-describedby="leave-why"
            className="notice"
            onKeyDown={(e) => {
              if (e.key === 'Escape') stayHere();
            }}
          >
            <p id="leave-title">
              <strong>Leave with unsaved input?</strong>
            </p>
            {/* Polite: the reader hears the prompt change while it is open (a save that lands, a
                new destination). The page's own status is inert behind it, so it is said here. */}
            <div id="leave-why" aria-live="polite">
              {lapsed && (
                // The panel that asks for a token is inert behind this prompt: said here.
                <p>
                  Behind this prompt: the server no longer accepts your token; a token is asked for
                  on the page.
                </p>
              )}
              {places.length > 0 ? (
                <>
                  <p>Something typed has not been saved. Leaving discards it; nothing is sent.</p>
                  <p>Unsaved input is in:</p>
                  <ul aria-label="Unsaved input">
                    {places.map((place) => (
                      <li key={place}>{place}</li>
                    ))}
                  </ul>
                </>
              ) : (
                <p>Nothing unsaved is left now: leaving discards nothing.</p>
              )}
              <p>
                {leaving.changed
                  ? `You asked to go somewhere else meanwhile: Discard and leave now goes to ${leaving.where}.`
                  : `Discard and leave goes to ${leaving.where}.`}
              </p>
              {writer.outcome !== leaving.since &&
                (writer.outcome.kind === 'saved' ||
                  writer.outcome.kind === 'failed' ||
                  writer.outcome.kind === 'conflict') && (
                  <p>
                    Behind this prompt: {writer.outcome.message}
                    {writer.outcome.kind !== 'saved' && ` ${writer.outcome.recovery}`}
                  </p>
                )}
            </div>
            <div className="actions">
              <button type="button" ref={stay} onClick={stayHere}>
                Stay
              </button>
              <button type="button" onClick={discardAndLeave}>
                Discard and leave
              </button>
            </div>
          </div>
        )}
        <div inert={leaving !== undefined}>
          <Status
            outcome={writer.outcome}
            refused={writer.refused}
            dismiss={writer.dismiss}
            reload={reload}
          />
          {session ? (
            <SessionView
              key={session.id}
              api={api}
              writer={writer}
              session={session}
              update={setSession}
              loaded={current.loaded}
            />
          ) : wanted && writer.outcome.kind === 'failed' ? (
            // The link did not open: the failure stays in view above, with a way on.
            <p>
              {/* leave-guard: not asked. The linked session never opened: nothing typed is in view. */}
              <button type="button" onClick={index}>
                Open the session list
              </button>
            </p>
          ) : wanted ? (
            <p className="muted">Opening the linked session…</p>
          ) : (
            <SessionIndex
              key={listing}
              api={api}
              writer={writer}
              open={(next) => {
                // leave-guard: asked by the index first when its other form holds text (`ask`).
                if (listing === listed.current) open(next);
              }}
              ask={(go, onStay) => {
                leave(go, 'the session just made', onStay);
              }}
              prompting={() => prompted.current}
              departed={() => departed.current}
              choose={(id, again) => {
                // Leaving the index discards both of its forms' input: ask first.
                leave(() => {
                  // Taken after this leave's own departure: a later one means the reader went
                  // elsewhere, and the read's answer is not acted on.
                  const ticket = departed.current;
                  const still = () => listing === listed.current && departed.current === ticket;
                  void writer
                    .read(async () => {
                      const next = await api.read(id);
                      if (still()) open(next);
                    })
                    .then((ok) => {
                      if (!ok && still()) again();
                    });
                }, 'the session chosen from the list');
              }}
            />
          )}
        </div>
      </div>
    </DraftsContext>
  );
}

export function SessionsPage({ connect }: { connect: Connect }) {
  const [guard, setGuard] = useState<Guard>();
  const disconnect = useCallback(() => {
    setGuard(undefined);
  }, []);
  if (guard) {
    return <Connected guard={guard} connect={connect} disconnect={disconnect} />;
  }
  return (
    <div className="tiles">
      <div>
        <h2>Review a proposal</h2>
        <p>Discuss specific passages, see what changed and sign the exact revision you reviewed.</p>
      </div>
      <form
        className="panel stack"
        aria-label="Connect"
        onSubmit={(e) => {
          e.preventDefault();
          const token = new FormData(e.currentTarget).get('token');
          if (typeof token === 'string' && token.trim()) {
            setGuard(guarded(connect(token.trim())));
          }
        }}
      >
        <label>
          Access token
          <input type="password" autoComplete="off" name="token" required />
        </label>
        <small>The token stays in this page’s memory until you disconnect or reload.</small>
        <button className="primary">Connect</button>
      </form>
    </div>
  );
}
