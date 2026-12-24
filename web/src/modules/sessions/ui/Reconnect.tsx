// Asks for a token in place when the server stops accepting the reader's: the session view, its
// tabs and everything typed stay on screen and reachable (the panel is not modal). A new token is
// tried with one read of the open session; only the same reader carries on, by the actor the
// server names in that answer, never by anything typed or kept here. Nothing is sent again:
// whatever was refused is sent by the reader pressing it again.
import { useEffect, useRef, useState } from 'react';

import type { Session } from '../domain/schemas.ts';
import type { Connect, SessionsApi } from '../ports/SessionsApi.ts';
import { Refusal } from '../ports/SessionsApi.ts';

const KEPT = 'Your text is kept on this page, and nothing was sent.';

/** Why a token tried here was not taken, as the reader is told. */
function why(error: unknown): string {
  if (error instanceof Refusal && error.status === 401)
    return `The server did not accept that token either. ${KEPT}`;
  if (error instanceof Refusal && (error.status === 403 || error.status === 404))
    return `That token cannot open this session. ${KEPT}`;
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
  resume,
}: {
  connect: Connect;
  /** The session in view, if any: a new token must open it as the same reader. */
  session: Session | undefined;
  /** Carry on over `next`; `back` is where focus was when the panel appeared. */
  resume: (next: SessionsApi, back: Element | null) => void;
}) {
  const field = useRef<HTMLInputElement>(null);
  const back = useRef<Element | null>(null);
  const [problem, setProblem] = useState('');
  const [checking, setChecking] = useState(false);
  // On the index no reader is known yet: a token that lists sessions is offered, not taken.
  const [offered, setOffered] = useState<SessionsApi>();

  useEffect(() => {
    back.current = document.activeElement;
    if (!typing()) field.current?.focus();
  }, []);

  async function check(token: string) {
    const next = connect(token);
    setChecking(true);
    setProblem('');
    try {
      if (!session) {
        await next.list(0);
        setOffered(next);
        return;
      }
      const read = await next.read(session.id);
      if (read.actor.id !== session.actor.id || read.actor.kind !== session.actor.kind) {
        setProblem(
          `That token is for someone else, so it was not used. ${KEPT} To carry on, enter your own token, or copy your text and disconnect.`,
        );
        return;
      }
      resume(next, back.current);
    } catch (error) {
      setProblem(why(error));
    } finally {
      setChecking(false);
    }
  }

  return (
    <section className="notice stack" aria-label="Reconnect">
      <p role="alert">
        <strong>The server no longer accepts your token.</strong> {KEPT} Enter a token to carry on.
      </p>
      {offered ? (
        <div className="stack">
          <p>
            That token was accepted. Nothing has been sent with it; carry on with it for the rest of
            this page?
          </p>
          <div className="actions">
            <button
              type="button"
              onClick={() => {
                resume(offered, back.current);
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
