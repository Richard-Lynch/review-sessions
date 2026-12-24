// One SessionsApi for the page, over the reader's current connection, whose identity never
// changes, so no view re-reads or loses what is typed when the connection does. The server
// refusing the token (401) lapses it: from then on every call is refused here, with nothing sent,
// until the reader gives a token whose read of the open session the page has checked
// (Reconnect.tsx) and `resume` carries on over it.
//
// Answers keep to the connection they were sent on. A 401 from an earlier connection never lapses
// a later one. A read answered while the connection is lapsed is not passed on and is refused
// here at once; one answered by an earlier connection after the switch is asked again over the
// current connection, so nothing the old token read is shown. A write is never sent again: its own answer is passed
// on as it came, because it says whether the write landed.
import type { SessionsApi } from '../ports/SessionsApi.ts';
import { Refusal } from '../ports/SessionsApi.ts';

/** A call refused here, while the connection is lapsed: nothing was sent. */
export class NotConnected extends Refusal {
  override name = 'NotConnected';

  constructor(detail = 'The server did not accept the token, so this was not sent') {
    // The recovery stays true after reconnecting, when the notice may still be in view.
    super(
      401,
      detail,
      'Your text is kept. Nothing is sent again by itself once a token is accepted.',
    );
  }
}

export interface Guard {
  /** The page's API: the same object for as long as the page is connected. */
  readonly api: SessionsApi;
  /** Whether the server has refused the current connection's token. */
  lapsed(): boolean;
  /** Whether the server has ever accepted the current connection's token (answered it with a
   * success, or a 4xx other than 401); a token checked by Reconnect was. */
  accepted(): boolean;
  /** Calls `listener` after every change of `lapsed()`; returns the unsubscribe. */
  subscribe(listener: () => void): () => void;
  /** Carries on over `next`, a connection whose read of the open session the page checked. */
  resume(next: SessionsApi): void;
}

export function guarded(first: SessionsApi): Guard {
  let current = first;
  let lapsed = false;
  let accepted = false;
  const listeners = new Set<() => void>();

  const notify = () => {
    for (const listener of listeners) listener();
  };
  /** Whether an answer that came over `on` may be passed on. */
  const live = (on: SessionsApi) => on === current && !lapsed;
  /** An answer over `on` that shows its token was accepted. */
  function answered(on: SessionsApi, error?: unknown) {
    if (on !== current) return;
    // A success, or a refusal of the request itself (a 4xx other than 401): a server error says
    // nothing about the token.
    if (
      error === undefined ||
      (error instanceof Refusal &&
        error.status >= 400 &&
        error.status < 500 &&
        error.status !== 401)
    )
      accepted = true;
  }
  function lapse(on: SessionsApi, error: unknown) {
    answered(on, error);
    if (!(error instanceof Refusal) || error.status !== 401 || error instanceof NotConnected)
      return;
    if (!live(on)) return;
    lapsed = true;
    notify();
  }
  /** The connection to send on now; refused here while lapsed. */
  function connection(): SessionsApi {
    if (lapsed) throw new NotConnected();
    return current;
  }

  async function read<T>(call: (on: SessionsApi) => Promise<T>): Promise<T> {
    for (;;) {
      const on = connection();
      try {
        const value = await call(on);
        answered(on);
        if (live(on)) return value;
      } catch (error) {
        lapse(on, error);
        if (live(on) || on === current) throw error;
      }
      // Answered over a connection that has lapsed or been replaced. While lapsed it is refused
      // here at once (nothing waits for a token that may never come, so the writer is not held);
      // once replaced it is asked again over the current connection.
      // It was sent, and answered: what is true is that its answer is not used.
      if (lapsed)
        throw new NotConnected('The server did not accept the token, so this answer was not used');
    }
  }

  async function write<T>(call: (on: SessionsApi) => Promise<T>): Promise<T> {
    const on = connection();
    try {
      const value = await call(on);
      answered(on);
      return value;
    } catch (error) {
      lapse(on, error);
      throw error;
    }
  }

  const api: SessionsApi = {
    list: (cursor) => read((on) => on.list(cursor)),
    create: (content, retryKey) => write((on) => on.create(content, retryKey)),
    read: (id) => read((on) => on.read(id)),
    change: (id, stamp, command) => write((on) => on.change(id, stamp, command)),
    feedback: (id, stamp, input) => write((on) => on.feedback(id, stamp, input)),
    sign: (id, stamp, revision, exceptions) =>
      write((on) => on.sign(id, stamp, revision, exceptions)),
    history: (id, cursor) => read((on) => on.history(id, cursor)),
    revision: (id, number) => read((on) => on.revision(id, number)),
    record: (id, recordId, revision) => read((on) => on.record(id, recordId, revision)),
    impacts: (id, revision) => read((on) => on.impacts(id, revision)),
    readiness: (id, revision) => read((on) => on.readiness(id, revision)),
    exportRevision: (id, format, revision) => read((on) => on.exportRevision(id, format, revision)),
    exportPackage: (id) => read((on) => on.exportPackage(id)),
    importPackage: (text, retryKey) => write((on) => on.importPackage(text, retryKey)),
  };

  return {
    api,
    lapsed: () => lapsed,
    accepted: () => accepted,
    subscribe(listener) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    resume(next) {
      current = next;
      lapsed = false;
      accepted = true;
      notify();
    },
  };
}
