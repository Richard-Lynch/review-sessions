// One place for the page's requests: a lock so a double click sends once, a stamp per attempt (the
// version it was based on and its retry key), and the states the page shows: working, saved,
// refused, conflict.
//
// Kept stamps. Every write names its slot: the one thing its input sets (an item's decision, the
// session's lifecycle, an item's archived state, a child's parent, an item's content). Writes that
// set the same thing share a slot (publish and revise, archive and restore, moves of one child to
// any parent, a field edit and a task tick), so the later one always has other input; a slot is
// never keyed by anything else, such as the destination of a move (slots.ts). These
// invariants hold:
//   (a) A write whose outcome is unknown (a network failure or a 5xx) is never sent again under
//       another key while its outcome is unknown. Its stamp is kept for its slot, and the same
//       input to the same slot re-sends it exactly, whatever was written to other slots or
//       reloaded in between. Other input to that slot replaces the draft: the earlier write is
//       then never sent again at all, because the reader may have withdrawn it (a shared
//       comment made private, an exception taken out of a signature). As it may have landed
//       before the answer was lost, the next success here says so.
//   (b) A new action never reuses an earlier action's key. A stamp is kept only while its outcome
//       is unknown or the server kept the change after a stale version, and only for identical
//       input to its own slot. Any answer from the server but a 401 (see (e)), or other input to
//       the slot, ends it.
//   (c) The shown session never moves backwards. That is `useLatest`'s rule, which every
//       write's `work` goes through.
//   (d) After a stale version the server keeps the change under its key and settles it when a
//       write under that key commits, so identical input is re-applied with the version read
//       since and the same key.
//   (e) A 401 says nothing about any write: the token was refused (by the server, or here while
//       the connection is lapsed, with nothing sent). The slot's kept stamp is left exactly as it
//       was before the press, so after reconnecting the same input re-sends the kept write under
//       its own key.
// Writes to other slots never touch a kept stamp. So a lost answer to Q1, then a note on Q2, then
// the kept Q1 answer again is one answer.
import { useCallback, useRef, useState } from 'react';

import { describe } from '../../../common/errors.ts';
import type { Write } from '../ports/SessionsApi.ts';
import { Refusal } from '../ports/SessionsApi.ts';

export type Outcome =
  | { kind: 'idle' }
  | { kind: 'working' }
  | { kind: 'saved'; message: string }
  | { kind: 'conflict'; message: string; recovery: string }
  | {
      kind: 'failed';
      message: string;
      recovery: string;
      status?: number;
      /** Set when a read failed: re-reading answers it, while a write's failure stays true. */
      read?: true;
    };

/**
 * What became of a write: `saved`; `unknown` (no answer came, so it may have landed); `refused`
 * (the server answered no, so it did not land); `busy` (another request held the writer, so it
 * was never sent).
 */
export type Sent = 'saved' | 'unknown' | 'refused' | 'busy';

export interface Writer {
  outcome: Outcome;
  busy: boolean;
  /**
   * Set when a write was refused because another request held the writer, so nothing was sent.
   * Held apart from `outcome`: no read's end, failure or `clear` removes it, only the next write
   * that is sent, or `dismiss`.
   */
  refused: string | undefined;
  dismiss: () => void;
  /** Run a read, after the request in flight if there is one; true if it succeeded. */
  read(work: () => Promise<void>): Promise<boolean>;
  /**
   * Write `input` to `slot` (the one thing it sets; see the invariants above) of `base` (the
   * session as read: its ID and version; for a create or an import, an empty ID and 0). `work`
   * gets the stamp to send. A stamp is never reused for another session or slot.
   */
  write(
    slot: string,
    base: { id: string; version: number },
    input: unknown,
    work: (stamp: Write) => Promise<unknown>,
    saved?: string,
  ): Promise<boolean>;
  /** `write`, saying what became of it: see `Sent`. */
  send(...args: Parameters<Writer['write']>): Promise<Sent>;
  clear(): void;
}

const retried = 'Your input is kept. Try again; a retry is applied once.';
/** What a write asked for while another request runs is told: it was not sent. */
export const BUSY = 'Busy: another request was still running, so that was not sent. Try again.';
/** A kept stamp's re-send the server answered from its earlier receipt: nothing was written now. */
export const ALREADY = 'Already saved earlier; nothing new was sent.';

/** Whether `value` is a session older than `version`. */
function olderThan(value: unknown, version: number): boolean {
  return (
    typeof value === 'object' &&
    value !== null &&
    'version' in value &&
    typeof value.version === 'number' &&
    value.version < version
  );
}

/** `text` as a sentence: one closing full stop, whether or not the server sent one. */
export function sentence(text: string): string {
  const trimmed = text.trim();
  return /[.!?]$/.test(trimmed) ? trimmed : `${trimmed}.`;
}

export function useWriter(newKey: () => string = () => crypto.randomUUID()): Writer {
  const [outcome, setOutcome] = useState<Outcome>({ kind: 'idle' });
  const [refused, setRefused] = useState<string>();
  const lock = useRef(false);
  // Settles when the request in flight does: a read waits on it instead of being dropped.
  const idle = useRef<Promise<void>>(Promise.resolve());
  const kept = useRef(new Map<string, Kept>());

  const begin = useCallback((): (() => void) => {
    lock.current = true;
    let settle = (): void => undefined;
    idle.current = new Promise((resolve) => {
      settle = resolve;
    });
    setOutcome({ kind: 'working' });
    return () => {
      lock.current = false;
      settle();
    };
  }, []);

  const show = useCallback((result: Failed, failed: string, again: string, read = false) => {
    const error = result.error;
    const of = read ? { read: true as const } : {};
    if (result.kind === 'refused' && error instanceof Refusal) {
      setOutcome(
        error.conflict
          ? {
              kind: 'conflict',
              message: `${failed}: ${sentence(error.detail)} Your input is kept below.`,
              recovery: error.recovery,
            }
          : {
              kind: 'failed',
              message: `${failed}: ${sentence(error.detail)}`,
              recovery: error.recovery,
              status: error.status,
              ...of,
            },
      );
    } else if (error instanceof Refusal) {
      // A 5xx may have happened: keep the stamp, but show the server's detail (it carries the
      // error id the operator needs) and its recovery.
      setOutcome({
        kind: 'failed',
        message: `${failed}: ${sentence(error.detail)}`,
        recovery: `${sentence(error.recovery)} ${again}`,
        status: error.status,
        ...of,
      });
    } else {
      setOutcome({ kind: 'failed', message: describe(error), recovery: again, ...of });
    }
  }, []);

  const writer: Omit<Writer, 'write'> = {
    outcome,
    busy: outcome.kind === 'working',
    // A read queues behind the request in flight (opening the index while a reload runs still
    // loads it); a write in flight refuses a second write, so a double click sends once.
    read: async (work) => {
      while (lock.current) await idle.current;
      const end = begin();
      try {
        const result = await attempt(work);
        if (result.kind === 'ok') {
          setOutcome({ kind: 'idle' });
          return true;
        }
        show(result, 'Not loaded', 'Nothing was changed. Try again.', true);
        return false;
      } finally {
        end();
      }
    },
    send: async (slotName, base, input, work, saved = 'Saved') => {
      // Refused by the lock: nothing is sent, so no stamp is made or kept. It says so, rather than
      // doing nothing: every write control is covered here, whichever forgets to disable itself.
      if (lock.current) {
        setRefused(BUSY);
        return 'busy';
      }
      setRefused(undefined); // this write is sent: an earlier refusal is answered by it
      const end = begin();
      try {
        const slot = JSON.stringify([base.id, slotName]);
        const text = JSON.stringify(input);
        const before = kept.current.get(slot);
        let earlier = before;
        // Other input to the slot: the reader has replaced the kept draft. The earlier write is
        // never sent again (it may have been withdrawn: a shared comment made private, an
        // exception taken out of a signature). It may still have landed, and not every write is
        // version-checked (a private note is not), so a success then says so.
        const replaced = earlier !== undefined && earlier.input !== text && earlier.unknown;
        if (earlier && earlier.input !== text) {
          kept.current.delete(slot);
          earlier = undefined;
        }
        const stamp: Write = !earlier
          ? { version: base.version, retry_key: newKey() }
          : earlier.unknown
            ? earlier.stamp
            : { version: base.version, retry_key: earlier.stamp.retry_key };
        const result = await attempt(() => work(stamp));
        if (result.kind === 'ok') {
          kept.current.delete(slot);
          // A kept stamp whose outcome was unknown, answered with a session older than the one
          // this press was made on: the server replayed its earlier receipt and wrote nothing now
          // (someone may have changed it since). The stamp is gone, so the next press is new.
          const replayed = earlier?.unknown === true && olderThan(result.value, base.version);
          setOutcome({
            kind: 'saved',
            message: replayed
              ? ALREADY
              : replaced
                ? `${sentence(saved)} Your earlier attempt here may also have been saved: reload to check.`
                : saved,
          });
          return 'saved';
        }
        if (result.error instanceof Refusal && result.error.status === 401) {
          // (e): put back what was kept before this press, whatever it was.
          if (before) kept.current.set(slot, before);
          else kept.current.delete(slot);
        } else if (result.kind === 'unknown') {
          kept.current.set(slot, { input: text, stamp, unknown: true });
        } else if (result.error instanceof Refusal && result.error.stale) {
          kept.current.set(slot, { input: text, stamp, unknown: false });
        } else {
          kept.current.delete(slot);
        }
        show(result, 'Not saved', retried);
        return result.kind === 'unknown' ? 'unknown' : 'refused';
      } finally {
        end();
      }
    },
    clear: () => {
      setOutcome({ kind: 'idle' });
    },
    refused,
    dismiss: () => {
      setRefused(undefined);
    },
  };
  return { ...writer, write: async (...args) => (await writer.send(...args)) === 'saved' };
}

/** A kept stamp: `unknown` while the outcome is; otherwise the server kept it after a stale
 * version, and identical input is re-applied under its key at the version read since. */
interface Kept {
  input: string;
  stamp: Write;
  unknown: boolean;
}

interface Failed {
  kind: 'refused' | 'unknown';
  error: unknown;
}
type Result = { kind: 'ok'; value: unknown } | Failed;

/** Runs `work`: answered, refused with a 4xx (nothing happened), or unknown (it may have). */
async function attempt(work: () => Promise<unknown>): Promise<Result> {
  try {
    return { kind: 'ok', value: await work() };
  } catch (error) {
    const refused = error instanceof Refusal && error.status < 500;
    return { kind: refused ? 'refused' : 'unknown', error };
  }
}
