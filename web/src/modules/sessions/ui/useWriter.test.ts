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
  expect(result.current.outcome).toEqual({ kind: 'working' });
  expect(result.current.refused).toBe(BUSY);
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

/** Whether the writer, as the page reads it, still says a press was refused as busy. */
const saysBusy = (w: unknown) => JSON.stringify(w).includes('Busy: ');

/** A read that runs until `release` is called; `fail` makes it end in an error. */
function heldRead() {
  let release: (fail?: boolean) => void = () => undefined;
  const work = () =>
    new Promise<void>((resolve, reject) => {
      release = (fail) => {
        if (fail) reject(new NetworkError('/sessions', new TypeError('Failed to fetch')));
        else resolve();
      };
    });
  return {
    work,
    release: (fail?: boolean) => {
      release(fail);
    },
  };
}

const land = async () => {
  await Promise.resolve();
};

test('a busy note outlives a clear during the read and a second read queued behind it', async () => {
  const { result } = writer();
  const a = heldRead();
  let first: Promise<boolean> = Promise.resolve(false);
  let second: Promise<boolean> = Promise.resolve(false);
  act(() => {
    first = result.current.read(a.work);
  });
  act(() => {
    result.current.clear(); // the index moved on while the read held the writer
    second = result.current.read(land);
  });
  await act(async () => {
    await result.current.write('import', { id: '', version: 0 }, 'pack', land);
  });
  await act(async () => {
    a.release();
    await first;
    await second;
  });
  expect(saysBusy(result.current)).toBe(true);
});

test('a busy note outlives a queued read that begins after the note was set', async () => {
  const { result } = writer();
  const a = heldRead();
  let first: Promise<boolean> = Promise.resolve(false);
  let second: Promise<boolean> = Promise.resolve(false);
  act(() => {
    first = result.current.read(a.work);
    second = result.current.read(land); // StrictMode's doubled effect queues this one
  });
  await act(async () => {
    await result.current.write('import', { id: '', version: 0 }, 'pack', land);
  });
  await act(async () => {
    a.release();
    await first;
    await second;
  });
  expect(saysBusy(result.current)).toBe(true);
});

test('a busy note outlives a held read that fails', async () => {
  const { result } = writer();
  const a = heldRead();
  let first: Promise<boolean> = Promise.resolve(true);
  act(() => {
    first = result.current.read(a.work);
  });
  await act(async () => {
    await result.current.write('import', { id: '', version: 0 }, 'pack', land);
  });
  await act(async () => {
    a.release(true);
    expect(await first).toBe(false);
  });
  expect(saysBusy(result.current)).toBe(true);
  expect(result.current.outcome.kind).toBe('failed');
});

test('a busy note goes with the next write that is sent', async () => {
  const { result } = writer();
  const a = heldRead();
  let first: Promise<boolean> = Promise.resolve(false);
  act(() => {
    first = result.current.read(a.work);
  });
  await act(async () => {
    await result.current.write('import', { id: '', version: 0 }, 'pack', land);
  });
  await act(async () => {
    a.release();
    await first;
  });
  expect(saysBusy(result.current)).toBe(true);
  await act(() => result.current.write('import', { id: '', version: 0 }, 'pack', land));
  expect(saysBusy(result.current)).toBe(false);
});

test('a busy note made during a held read survives a clear made after it, then the read', async () => {
  const { result } = writer();
  const a = heldRead();
  let first: Promise<boolean> = Promise.resolve(false);
  act(() => {
    first = result.current.read(a.work);
  });
  await act(async () => {
    await result.current.write('import', { id: '', version: 0 }, 'pack', land);
  });
  act(() => {
    result.current.clear(); // the index moves on while the read still holds the writer
  });
  expect(saysBusy(result.current)).toBe(true);
  await act(async () => {
    a.release();
    await first;
  });
  expect(saysBusy(result.current)).toBe(true);
});

test.each([
  ['landed', 'saved', () => Promise.resolve()],
  [
    'sent with no answer',
    'unknown',
    () => Promise.reject(new NetworkError('/s', new TypeError('x'))),
  ],
  [
    'refused as a stale version',
    'refused',
    () => Promise.reject(new Refusal(409, 'Version conflict: moved on.', 'Reload.')),
  ],
  ['refused as invalid', 'refused', () => Promise.reject(new Refusal(422, 'Invalid', 'Fix it.'))],
] as const)('a write that was %s is reported as %s', async (_row, expected, work) => {
  const { result } = writer();
  let sent = '';
  await act(async () => {
    sent = await result.current.send('a', { id: 'A', version: 1 }, 'x', work);
  });
  expect(sent).toBe(expected);
});

test('a write never sent because the writer was busy is reported as busy', async () => {
  const { result } = writer();
  const a = heldRead();
  let first: Promise<boolean> = Promise.resolve(false);
  act(() => {
    first = result.current.read(a.work);
  });
  let sent = '';
  await act(async () => {
    sent = await result.current.send('a', { id: 'A', version: 1 }, 'x', land);
  });
  expect(sent).toBe('busy');
  await act(async () => {
    a.release();
    await first;
  });
});

/** A write's work that records its stamp, then answers as `answer` says. */
function recorded(sent: Write[], answer: () => Promise<void>) {
  return async (w: Write) => {
    sent.push(w);
    await answer();
  };
}
const lost = () => Promise.reject(new NetworkError('/api', new Error('answer lost')));
const landed = () => Promise.resolve();

test('a press refused here while the connection is lapsed leaves the kept stamp as it was', async () => {
  const { result } = writer();
  const sent: Write[] = [];
  await act(() =>
    result.current.write('Q1:draft', { id: 'A', version: 1 }, 'c', recorded(sent, lost)),
  );
  // Lapsed: refused here, nothing sent (the guard's own refusal, a 401).
  const local = () =>
    Promise.reject(new Refusal(401, 'Not connected', 'Reconnect with a token to carry on.'));
  await act(() =>
    result.current.write('Q1:draft', { id: 'A', version: 2 }, 'c', async () => {
      await local();
    }),
  );
  await act(() =>
    result.current.write('Q1:draft', { id: 'A', version: 2 }, 'c', recorded(sent, landed)),
  );
  // The kept write is sent again under its own key: if the first landed, it is not written twice.
  expect(sent).toEqual([
    { version: 1, retry_key: 'key-1' },
    { version: 1, retry_key: 'key-1' },
  ]);
});

test('a retry of a kept write that the server answers 401 keeps the stamp for after reconnecting', async () => {
  const { result } = writer();
  const sent: Write[] = [];
  const rejected = () =>
    Promise.reject(new Refusal(401, 'Not authenticated', 'Send a valid bearer token.'));
  await act(() =>
    result.current.write('Q1:draft', { id: 'A', version: 1 }, 'c', recorded(sent, lost)),
  );
  await act(() =>
    result.current.write('Q1:draft', { id: 'A', version: 2 }, 'c', recorded(sent, rejected)),
  );
  await act(() =>
    result.current.write('Q1:draft', { id: 'A', version: 2 }, 'c', recorded(sent, landed)),
  );
  expect(sent.map((w) => w.retry_key)).toEqual(['key-1', 'key-1', 'key-1']);
  expect(sent[2]).toEqual({ version: 1, retry_key: 'key-1' });
});

test('a 401 with nothing kept keeps nothing: the next press is a new attempt', async () => {
  const { result } = writer();
  const sent: Write[] = [];
  const rejected = () =>
    Promise.reject(new Refusal(401, 'Not authenticated', 'Send a valid bearer token.'));
  await act(() =>
    result.current.write('Q1:draft', { id: 'A', version: 1 }, 'c', recorded(sent, rejected)),
  );
  await act(() =>
    result.current.write('Q1:draft', { id: 'A', version: 1 }, 'c', recorded(sent, landed)),
  );
  expect(sent).toEqual([
    { version: 1, retry_key: 'key-1' },
    { version: 1, retry_key: 'key-2' },
  ]);
});
