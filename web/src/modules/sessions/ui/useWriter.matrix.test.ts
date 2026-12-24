// The kept-stamp invariants (useWriter.ts) over every interleaving of: how the first write ends
// × what it is × what happens before the reader sends it again. A small model of the server
// stands behind it: receipts by retry key (a replay answers with the first result, other input
// under a used key is refused), a version check (a stale write is refused and kept for recovery
// under its key) and a log of what was applied.
import { act, renderHook } from '@testing-library/react';
import { describe, expect, test } from 'vitest';

import { NetworkError } from '../../../common/errors.ts';
import type { Write } from '../ports/SessionsApi.ts';
import { Refusal } from '../ports/SessionsApi.ts';
import { backlogSlot } from './slots.ts';
import { useWriter } from './useWriter.ts';

type Outcome = 'answered' | 'lost, committed' | 'lost, not committed';
type Between = 'nothing' | 'reload' | 'other target' | 'same target' | 'another client';

/**
 * A write the reader can make: its slot, its input, and the input that undoes or replaces it (sent
 * to `otherSlot`, the slot the client gives that input, when it is another command).
 */
interface Intent {
  slot: string;
  first: string;
  other: string;
  otherSlot?: string;
}

const child = (parent: string) => ({ id: parent, relation: 'children', target: 'C1' });

const intents: Record<string, Intent> = {
  'feedback decision': { slot: 'Q1:draft', first: 'accept Q1', other: 'reject Q1' },
  'private note': { slot: 'Q1:draft', first: 'note on Q1', other: 'another note on Q1' },
  'shared comment made private': {
    slot: 'Q1:draft',
    first: 'shared comment on Q1',
    other: 'the same as a private note',
  },
  'publish / revise': { slot: 'lifecycle', first: 'publish', other: 'revise' },
  'archive / restore': {
    slot: backlogSlot('archive_item', { id: 'I1' }),
    otherSlot: backlogSlot('restore_item', { id: 'I1' }),
    first: 'archive I1',
    other: 'restore I1',
  },
  'backlog change': {
    slot: backlogSlot('patch_item', { id: 'I1', title: 'A' }),
    first: 'title A',
    other: 'title B',
  },
  // A, B, A by destination: each move sets the child's parent, whichever parent it names.
  'move a child': {
    slot: backlogSlot('link', child('A')),
    otherSlot: backlogSlot('link', child('B')),
    first: 'move C1 under A',
    other: 'move C1 under B',
  },
  // A body edit, a task tick on that body, the same body edit again.
  'body edit / task tick': {
    slot: backlogSlot('patch_item', { id: 'I1', body: '- [ ] X' }),
    otherSlot: backlogSlot('toggle_task', { id: 'I1', index: 0 }),
    first: 'body of I1 set to X',
    other: 'tick task 0 of I1',
  },
};
const outcomes: Outcome[] = ['answered', 'lost, committed', 'lost, not committed'];
const betweens: Between[] = ['nothing', 'reload', 'other target', 'same target', 'another client'];

class Server {
  version = 1;
  applied: { input: string; key: string }[] = [];
  kept = new Set<string>();
  receipts = new Map<string, { input: string; version: number; answer: number }>();
  sends: { input: string; key: string }[] = [];
  /** How the next send of each input ends: lost before or after it commits. */
  lose = new Map<string, 'before' | 'after'>();

  send(input: string, w: Write): { version: number } {
    this.sends.push({ input, key: w.retry_key });
    const fate = this.lose.get(input);
    this.lose.delete(input);
    if (fate === 'before') throw new NetworkError('/api', new Error('never arrived'));
    const answer = this.commit(input, w);
    if (fate === 'after') throw new NetworkError('/api', new Error('answer lost'));
    return { version: answer };
  }

  private commit(input: string, w: Write): number {
    // As the server: a replay is checked before anything else.
    const receipt = this.receipts.get(w.retry_key);
    if (receipt) {
      if (receipt.input !== input || receipt.version !== w.version)
        throw new Refusal(
          409,
          'Retry key was used with different input',
          'A write under this retry key already committed. Re-read the session before any new write.',
        );
      return receipt.answer;
    }
    // As the server: a private note is checked against the note stream, not the version.
    const note = input.includes('note');
    if (!note && w.version !== this.version) {
      this.kept.add(w.retry_key);
      throw new Refusal(409, 'Version conflict: your change was kept for recovery.', 'Reload.');
    }
    this.version += 1;
    this.applied.push({ input, key: w.retry_key });
    this.kept.delete(w.retry_key);
    this.receipts.set(w.retry_key, { input, version: w.version, answer: this.version });
    return this.version;
  }

  count(input: string): number {
    return this.applied.filter((a) => a.input === input).length;
  }
}

function setup() {
  let n = 0;
  const hook = renderHook(() => useWriter(() => `key-${String(++n)}`));
  const server = new Server();
  let shown = server.version;
  const write = async (slot: string, input: string): Promise<boolean> => {
    let ok = false;
    await act(async () => {
      ok = await hook.result.current.write(slot, { id: 'S', version: shown }, input, (w) => {
        const answer = server.send(input, w);
        shown = Math.max(shown, answer.version); // (c): useLatest never moves backwards
        return Promise.resolve(answer);
      });
    });
    return ok;
  };
  const reload = () => {
    shown = server.version;
  };
  /** Send `input` until the server has answered it, reloading after a stale version (d). */
  const until = async (slot: string, input: string) => {
    for (let i = 0; i < 4; i++) {
      if (await write(slot, input)) return;
      reload();
    }
    throw new Error(`${input} never landed`);
  };
  return { server, write, reload, until };
}

describe.each(Object.entries(intents))('%s', (_, intent) => {
  test.each(outcomes.flatMap((o) => betweens.map((b) => [o, b] as const)))(
    '%s, then %s, then sent again',
    async (outcome, between) => {
      const { server, write, reload, until } = setup();
      const { slot, first, other } = intent;
      const otherSlot = intent.otherSlot ?? slot;
      if (outcome === 'lost, committed') server.lose.set(first, 'after');
      if (outcome === 'lost, not committed') server.lose.set(first, 'before');
      await write(slot, first);
      const unknown = outcome !== 'answered';
      const firstKey = server.sends[0]?.key ?? '';

      if (between === 'reload') reload();
      if (between === 'other target') await until('Q9:draft', 'accept Q9');
      if (between === 'same target') await until(otherSlot, other);
      if (between === 'another client') server.version += 1;

      // The reader sends the first input again (the kept draft, or the same choice again).
      await until(slot, first);

      // (a) While its outcome was unknown, the first write only ever went under its own key.
      const known = server.sends.findIndex(
        (s, i) => i > 0 && s.input === first && s.key !== firstKey,
      );
      const before = known === -1 ? server.sends : server.sends.slice(0, known);
      expect(before.filter((s) => s.input === first).every((s) => s.key === firstKey)).toBe(true);

      // Stored once: a kept draft sent again is the same answer. After an answered write, or
      // after other input to the same slot replaced the draft, sending the first input again is
      // the reader's new action (and the replaced write was never sent again: it may have been
      // withdrawn).
      const replaced = unknown && between === 'same target';
      const landed = outcome === 'lost, not committed' ? 0 : 1;
      expect(server.count(first)).toBe(replaced ? landed + 1 : unknown ? 1 : 2);
      if (between === 'same target') expect(server.count(other)).toBe(1);
      if (replaced) {
        const after = server.sends.findIndex((s) => s.input === other);
        const resent = server.sends.slice(after).filter((s) => s.key === firstKey);
        expect(resent).toEqual([]);
      }
      // Nothing is applied twice under one key, and nothing is left kept for recovery.
      const keys = server.applied.map((a) => a.key);
      expect(new Set(keys).size).toBe(keys.length);
      expect([...server.kept]).toEqual([]);

      // (b) A new action is never sent under an earlier action's key, even with identical input:
      // the other input (revise, restore...), then the first again.
      reload();
      await until(otherSlot, other);
      reload();
      const used = new Set(server.sends.map((s) => s.key));
      const sends = server.sends.length;
      await until(slot, first);
      const latest = server.sends.slice(sends);
      expect(latest.every((s) => !used.has(s.key))).toBe(true);
      expect(server.count(first)).toBe((replaced ? landed + 1 : unknown ? 1 : 2) + 1);
    },
  );
});

test('the matrix is 3 outcomes × 8 intents × 5 interleavings', () => {
  expect(outcomes.length * Object.keys(intents).length * betweens.length).toBe(120);
});
