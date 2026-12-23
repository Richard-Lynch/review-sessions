import { act, renderHook } from '@testing-library/react';
import { expect, test } from 'vitest';

import { NetworkError } from '../../../common/errors.ts';
import type { Write } from '../ports/SessionsApi.ts';
import { Refusal } from '../ports/SessionsApi.ts';
import { BUSY, useWriter } from './useWriter.ts';

function writer() {
  let n = 0;
  return renderHook(() => useWriter(() => `key-${String(++n)}`));
}

test('a lost answer keeps its stamp for that session only, never for another', async () => {
  const { result } = writer();
  const sent: Write[] = [];
  const lose = async (w: Write) => {
    sent.push(w);
    await Promise.reject(new NetworkError('/api', new Error('answer lost')));
  };
  const land = async (w: Write) => {
    sent.push(w);
    await Promise.resolve();
  };
  await act(() => result.current.write('act:publish', { id: 'A', version: 3 }, 'publish', lose));
  // Another session, same action and input: its own version and a new key.
  await act(() => result.current.write('act:publish', { id: 'B', version: 9 }, 'publish', land));
  // Back in A, after a reload moved its version on: the original request, unchanged.
  await act(() => result.current.write('act:publish', { id: 'A', version: 5 }, 'publish', land));
  // Once answered, the stamp is dropped: a later write is a new attempt.
  await act(() => result.current.write('act:publish', { id: 'A', version: 6 }, 'publish', land));
  expect(sent).toEqual([
    { version: 3, retry_key: 'key-1' },
    { version: 9, retry_key: 'key-2' },
    { version: 3, retry_key: 'key-1' },
    { version: 6, retry_key: 'key-3' },
  ]);
});

test('other input to a slot replaces its kept draft: the earlier write is never sent again', async () => {
  const { result } = writer();
  const sent: [string, Write][] = [];
  const lose = (what: string) => async (w: Write) => {
    sent.push([what, w]);
    await Promise.reject(new NetworkError('/api', new Error('answer lost')));
  };
  const land = (what: string) => async (w: Write) => {
    sent.push([what, w]);
    await Promise.resolve();
  };
  // A shared comment is lost; the reader makes it private instead, then sends that.
  await act(() => result.current.write('Q1:draft', { id: 'A', version: 1 }, 'shared', lose('s')));
  await act(() => result.current.write('Q1:draft', { id: 'A', version: 1 }, 'private', land('p')));
  // Going back to the first input later is a new action under a new key.
  await act(() => result.current.write('Q1:draft', { id: 'A', version: 2 }, 'shared', land('s')));
  expect(sent).toEqual([
    ['s', { version: 1, retry_key: 'key-1' }],
    ['p', { version: 1, retry_key: 'key-2' }],
    ['s', { version: 2, retry_key: 'key-3' }],
  ]);
});

test('a success that replaced an unknown write says the earlier one may have landed', async () => {
  const { result } = writer();
  const lose = () => Promise.reject(new NetworkError('/api', new Error('answer lost')));
  const land = () => Promise.resolve();
  await act(() => result.current.write('Q1:draft', { id: 'A', version: 1 }, 'shared', lose));
  await act(() =>
    result.current.write('Q1:draft', { id: 'A', version: 1 }, 'private', land, 'Comment posted'),
  );
  expect(result.current.outcome).toEqual({
    kind: 'saved',
    message: 'Comment posted. Your earlier attempt here may also have been saved: reload to check.',
  });
  // Only once: the next success is plain.
  await act(() =>
    result.current.write('Q1:draft', { id: 'A', version: 2 }, 'more', land, 'Comment posted'),
  );
  expect(result.current.outcome).toEqual({ kind: 'saved', message: 'Comment posted' });
});

test('a refusal (4xx) ends the stamp: the same input again is a new attempt', async () => {
  const { result } = writer();
  const sent: Write[] = [];
  const refuse = async (w: Write) => {
    sent.push(w);
    await Promise.reject(new Refusal(403, 'No', 'Ask.'));
  };
  await act(() => result.current.write('sign', { id: 'A', version: 1 }, ['x'], refuse));
  await act(() => result.current.write('sign', { id: 'A', version: 1 }, ['x'], refuse));
  expect(sent.map((w) => w.retry_key)).toEqual(['key-1', 'key-2']);
});

test('a read waits for the request in flight; a second write is refused', async () => {
  const { result } = writer();
  const order: string[] = [];
  let release = (): void => undefined;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  let first: Promise<boolean> = Promise.resolve(false);
  let read: Promise<boolean> = Promise.resolve(false);
  let second: Promise<boolean> = Promise.resolve(false);
  act(() => {
    first = result.current.write('a', { id: 'A', version: 1 }, 1, async () => {
      await gate;
      order.push('write');
    });
    read = result.current.read(async () => {
      order.push('read');
      await Promise.resolve();
    });
    second = result.current.write('b', { id: 'A', version: 1 }, 2, async () => {
      order.push('second write');
      await Promise.resolve();
    });
  });
  release();
  await act(async () => {
    expect(await first).toBe(true);
    expect(await read).toBe(true);
    expect(await second).toBe(false);
  });
  expect(order).toEqual(['write', 'read']);
});

test('writes to other slots and sessions never touch a kept stamp', async () => {
  const { result } = writer();
  const sent: Write[] = [];
  const lose = async (w: Write) => {
    sent.push(w);
    await Promise.reject(new NetworkError('/api', new Error('answer lost')));
  };
  const land = async (w: Write) => {
    sent.push(w);
    await Promise.resolve();
  };
  await act(() => result.current.write('Q1', { id: 'A', version: 3 }, 'accept', lose));
  await act(() => result.current.write('Q1', { id: 'B', version: 1 }, 'accept', lose));
  // A private note on Q2 in A succeeds: neither Q1 stamp goes.
  await act(() => result.current.write('Q2:note', { id: 'A', version: 5 }, 'note', land));
  await act(() => result.current.write('Q1', { id: 'A', version: 8 }, 'accept', land));
  await act(() => result.current.write('Q1', { id: 'B', version: 4 }, 'accept', land));
  expect(sent).toEqual([
    { version: 3, retry_key: 'key-1' },
    { version: 1, retry_key: 'key-2' },
    { version: 5, retry_key: 'key-3' },
    { version: 3, retry_key: 'key-1' },
    { version: 1, retry_key: 'key-2' },
  ]);
});

test('a write refused by the lock sends nothing and keeps no stamp', async () => {
  const { result } = writer();
  const sent: Write[] = [];
  let release = (): void => undefined;
  const slow = async (w: Write) => {
    sent.push(w);
    await new Promise<void>((resolve) => {
      release = resolve;
    });
  };
  const land = async (w: Write) => {
    sent.push(w);
    await Promise.resolve();
  };
  let first: Promise<boolean> = Promise.resolve(true);
  act(() => {
    first = result.current.write('a', { id: 'A', version: 3 }, 'x', slow);
  });
  let refused = true;
  await act(async () => {
    refused = await result.current.write('b', { id: 'A', version: 3 }, 'y', land);
  });
  expect(refused).toBe(false);
  // It says so, and the request in flight is still the one shown as working.
  expect(result.current.outcome).toEqual({ kind: 'working', refused: BUSY });
  expect(result.current.busy).toBe(true);
  await act(async () => {
    release();
    await first;
  });
  // A later click on the refused write uses the version as read now, not the one it saw then.
  await act(() => result.current.write('b', { id: 'A', version: 4 }, 'y', land));
  expect(sent).toEqual([
    { version: 3, retry_key: 'key-1' },
    { version: 4, retry_key: 'key-2' },
  ]);
});

test('a 5xx keeps the stamp and shows the server detail, with its error id, and recovery', async () => {
  const { result } = writer();
  const sent: Write[] = [];
  const fail = async (w: Write) => {
    sent.push(w);
    await Promise.reject(
      new Refusal(
        500,
        'Unexpected error. Error id: 7c1e',
        'Try again; if it persists, give the error id to the operator.',
      ),
    );
  };
  await act(() => result.current.write('a', { id: 'A', version: 3 }, 'x', fail));
  expect(result.current.outcome).toEqual({
    kind: 'failed',
    message: 'Not saved: Unexpected error. Error id: 7c1e.',
    recovery:
      'Try again; if it persists, give the error id to the operator. Your input is kept. Try again; a retry is applied once.',
    status: 500,
  });
  await act(() => result.current.write('a', { id: 'A', version: 5 }, 'x', fail));
  expect(sent[1]).toEqual(sent[0]);
});

test('a refusal reads as one sentence whether or not the server ended it with a full stop', async () => {
  const { result } = writer();
  const refuse = (detail: string) => async () => {
    await Promise.reject(new Refusal(422, detail, 'Fix it.'));
  };
  await act(() => result.current.write('a', { id: 'A', version: 3 }, 'x', refuse('Bad title.')));
  expect(result.current.outcome).toMatchObject({ message: 'Not saved: Bad title.' });
  await act(() => result.current.write('a', { id: 'A', version: 3 }, 'x', refuse('Bad title')));
  expect(result.current.outcome).toMatchObject({ message: 'Not saved: Bad title.' });
});

test('after a stale version the same input is re-applied under the same key, at the new version', async () => {
  const { result } = writer();
  const sent: Write[] = [];
  const refuse = (detail: string) => async (w: Write) => {
    sent.push(w);
    await Promise.reject(new Refusal(409, detail, 'Refresh and re-apply it.'));
  };
  const land = async (w: Write) => {
    sent.push(w);
    await Promise.resolve();
  };
  const stale = refuse(
    'Version conflict: your change was kept for recovery. Refresh and re-apply it.',
  );
  await act(() => result.current.write('a', { id: 'A', version: 3 }, 'x', stale));
  // After a refresh: the version read now, and the key the server kept the change under.
  await act(() => result.current.write('a', { id: 'A', version: 5 }, 'x', land));
  // A key the server refused as reused with other input is never sent again.
  const reused = refuse('Retry key was used with different input');
  await act(() => result.current.write('b', { id: 'A', version: 6 }, 'y', reused));
  await act(() => result.current.write('b', { id: 'A', version: 6 }, 'y', land));
  // Other input after a stale version is a new change: a new key.
  await act(() => result.current.write('c', { id: 'A', version: 7 }, 'z', stale));
  await act(() => result.current.write('c', { id: 'A', version: 8 }, 'other', land));
  expect(sent).toEqual([
    { version: 3, retry_key: 'key-1' },
    { version: 5, retry_key: 'key-1' },
    { version: 6, retry_key: 'key-2' },
    { version: 6, retry_key: 'key-3' },
    { version: 7, retry_key: 'key-4' },
    { version: 8, retry_key: 'key-5' },
  ]);
});
