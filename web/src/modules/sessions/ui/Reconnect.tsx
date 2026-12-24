// Asks for a token in place when the server stops accepting the reader's: the session view, its
// tabs and everything typed stay on screen and reachable (the panel is not modal). A new token is
// tried with one read of the open session; only the same reader carries on, by the actor the
// server names in that answer, never by anything typed or kept here. Nothing is sent again:
// whatever was refused is sent by the reader pressing it again.
import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';

import type { Session } from '../domain/schemas.ts';
import type { Connect, SessionsApi } from '../ports/SessionsApi.ts';
import { ResponseShapeError } from '../../../common/errors.ts';
import { Refusal } from '../ports/SessionsApi.ts';

const KEPT = 'Your text is kept on this page, and nothing was sent.';
const SESSION_OPENED = `A session opened while the token was offered, so it was not used. ${KEPT} Enter it again to check it for this session's reader.`;

/** Why a token tried here was not taken, as the reader is told. */
function why(error: unknown): string {
  if (error instanceof Refusal && error.status === 401)
    return `The server did not accept that token either. ${KEPT}`;
  if (error instanceof Refusal && (error.status === 403 || error.status === 404))
    return `That token cannot open this session. ${KEPT}`;
  // An answer that is an error on the server's side is not "no answer": say which it was.
  if (error instanceof Refusal && error.status >= 500)
    return `The token could not be checked: the server answered with an error of its own. ${KEPT} Try again.`;
  if (error instanceof Refusal)
    return `The token could not be checked: the server refused the check. ${KEPT}`;
  if (error instanceof ResponseShapeError)
    return `The token could not be checked: the server answered with something this page cannot read. ${KEPT} Try again.`;
  return `The token could not be checked: the server did not answer. ${KEPT} Try again.`;
}

/** Whether the reader is typing in a field: focus is then left where it is. */
function typing(): boolean {
  const el = document.activeElement;
  return (
    el instanceof HTMLTextAreaElement ||
    el instanceof HTMLSelectElement ||
    (el instanceof HTMLInputElement && el.type !== 'button' && el.type !== 'submit')
  );
}

export function Reconnect({
  connect,
  session,
  accepted,
  prompting,
  resume,
}: {
  connect: Connect;
  /** Whether the server ever accepted the token now refused (a link opened with a wrong token
   * was never accepted: it did not stop being accepted). */
  accepted: boolean;
  /** Whether the page's leave prompt is open as the panel appears: focus then stays on it. */
  prompting: boolean;
  /** The session in view, if any: a new token must open it as the same reader. */
  session: Session | undefined;
  /** Carry on over `next`; `back` is where focus was when the panel appeared. */
  resume: (next: SessionsApi, back: Element | null) => void;
}) {
  const field = useRef<HTMLInputElement>(null);
  const carryOn = useRef<HTMLButtonElement>(null);
  const offeredText = useId();
  const back = useRef<Element | null>(null);
  // Set once: under StrictMode the mount effect runs twice, and the second run would find focus
  // already moved into this panel.
  const recorded = useRef(false);
  // A check that ends after the panel has gone (the reader disconnected, or carried on another
  // way) changes nothing.
  const alive = useRef(true);
  // The page as it is now, not as it was when a token was submitted: a check that answers later
  // acts on the current session and the current resume, and drops an answer for a session no
  // longer in view.
  const now = useRef({ session, resume });
  useLayoutEffect(() => {
    now.current = { session, resume };
  });
  // Read once, as the panel appears: a prompt opened later makes the panel inert anyway.
  const quiet = useRef(prompting);
  const [problem, setProblem] = useState('');
  const [checking, setChecking] = useState(false);
  // On the index no reader is known yet: a token that lists sessions is offered, not taken.
  const [offered, setOffered] = useState<SessionsApi>();

  useEffect(() => {
    alive.current = true;
    if (!recorded.current) {
      recorded.current = true;
      back.current = document.activeElement;
      if (!typing() && !quiet.current) field.current?.focus();
    }
    return () => {
      alive.current = false;
    };
  }, []);
  // The accepted step's question is said politely, and focus moves to its first button unless the
  // reader is typing elsewhere (the next key would otherwise confirm it); going back from it ("Not
  // this token") puts focus in the token field again.
  const shownOffer = useRef(false);
  useEffect(() => {
    if (offered && !typing()) carryOn.current?.focus();
    else if (shownOffer.current) field.current?.focus();
    shownOffer.current = offered !== undefined;
  }, [offered]);

  async function check(token: string) {
    const next = connect(token);
    setChecking(true);
    setProblem('');
    try {
      if (!session) {
        await next.list(0);
        if (!alive.current) return;
        // A session came into view meanwhile (a create or import answered): a token for it must
        // be checked against its reader, so it is not offered.
        if (now.current.session) setProblem(SESSION_OPENED);
        else setOffered(next);
        return;
      }
      const read = await next.read(session.id);
      if (!alive.current) return;
      if (now.current.session?.id !== session.id) {
        setProblem(
          `The page moved on while the token was checked, so it was not used. ${KEPT} Enter it again to carry on.`,
        );
        return;
      }
      if (read.actor.id !== session.actor.id || read.actor.kind !== session.actor.kind) {
        setProblem(
          `That token is for someone else, so it was not used. ${KEPT} To carry on, enter your own token, or copy your text and disconnect.`,
        );
        return;
      }
      now.current.resume(next, back.current);
    } catch (error) {
      if (alive.current) setProblem(why(error));
    } finally {
      if (alive.current) setChecking(false);
    }
  }

  return (
    <section className="notice stack" aria-label="Reconnect">
      <p role="alert">
        <strong>
          {accepted
            ? 'The server no longer accepts your token.'
            : 'The server did not accept your token.'}
        </strong>{' '}
        {KEPT} Enter a token to carry on.
      </p>
      {/* Always mounted, so the question is announced when it appears. */}
      <p id={offeredText} role="status">
        {offered &&
          'That token was accepted. Nothing has been sent with it; carry on with it for the rest of this page?'}
      </p>
      {offered ? (
        <div className="stack">
          <div className="actions">
            <button
              type="button"
              ref={carryOn}
              aria-describedby={offeredText}
              onClick={() => {
                // Offered with no reader known; one is in view now, so ask again for its check.
                if (now.current.session) {
                  setOffered(undefined);
                  setProblem(SESSION_OPENED);
                  return;
                }
                now.current.resume(offered, back.current);
              }}
            >
              Carry on with this token
            </button>
            <button
              type="button"
              onClick={() => {
                setOffered(undefined);
              }}
            >
              Not this token
            </button>
          </div>
        </div>
      ) : (
        <form
          className="stack"
          aria-label="Reconnect with a token"
          onSubmit={(e) => {
            e.preventDefault();
            const form = e.currentTarget;
            const token = new FormData(form).get('token');
            // Cleared at once, whether or not the token is taken: it is held only in this call.
            form.reset();
            if (typeof token === 'string' && token.trim()) void check(token.trim());
          }}
        >
          {problem && <p role="alert">{problem}</p>}
          <label>
            Access token
            <input ref={field} type="password" autoComplete="off" name="token" required />
          </label>
          <small>The token stays in this page’s memory until you disconnect or reload.</small>
          <button className="primary" disabled={checking}>
            {checking ? 'Checking…' : 'Reconnect'}
          </button>
        </form>
      )}
    </section>
  );
}
