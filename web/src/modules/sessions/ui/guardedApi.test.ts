// The request guard alone: it lapses on a rejected token, refuses locally while lapsed, and keeps
// every answer to the connection it was sent on.
import { expect, test, vi } from 'vitest';

import type { Session } from '../domain/schemas.ts';
import { Refusal } from '../ports/SessionsApi.ts';
import type { Fake } from '../test/fakeSessionsApi.ts';
import { fakeSessionsApi } from '../test/fakeSessionsApi.ts';
import { museum } from '../test/museum.ts';
import { guarded, NotConnected } from './guardedApi.ts';

const rejected = () => new Refusal(401, 'Not authenticated', 'Send a valid bearer token.');
const stamp = { version: 1, retry_key: 'k1' };
const sent = (api: Fake, method: string) => api.calls.filter((c) => c.method === method).length;

/** `api.read` held until `release`, then answered with `answer` (a session, or an error). */
function holdRead(api: Fake) {
  let release: (answer: Session | Error) => void = () => undefined;
  const answer = new Promise<Session | Error>((resolve) => {
    release = resolve;
  });
  api.read = async (...args) => {
    api.calls.push({ method: 'read', args });
    const value = await answer;
    if (value instanceof Error) throw value;
    return value;
  };
  return (value: Session | Error) => {
    release(value);
  };
}

test('a 401 lapses the connection, and every later call is refused here, unsent', async () => {
  const first = fakeSessionsApi();
  const guard = guarded(first);
  const listener = vi.fn();
  guard.subscribe(listener);
  first.failNext(rejected(), 'read');
  await expect(guard.api.read('G1')).rejects.toMatchObject({ status: 401 });
  expect(guard.lapsed()).toBe(true);
  expect(listener).toHaveBeenCalledTimes(1);
  const before = first.calls.length;
  await expect(
    guard.api.feedback('G1', stamp, { item_id: 'Q1', revision: 1, action: 'add', comment: 'Held' }),
  ).rejects.toBeInstanceOf(NotConnected);
  await expect(guard.api.history('G1', 0)).rejects.toBeInstanceOf(NotConnected);
  expect(first.calls.length).toBe(before);
  // Refused here as a refusal (a 4xx), not a lost answer, so no write is left as possibly landed.
  await expect(guard.api.list(0)).rejects.toMatchObject({ status: 401 });
  expect(guard.lapsed()).toBe(true);
});

test('after resume every call goes over the new connection, and the API object stays the same', async () => {
  const first = fakeSessionsApi();
  const guard = guarded(first);
  const api = guard.api;
  first.failNext(rejected(), 'list');
  await expect(api.list(0)).rejects.toMatchObject({ status: 401 });
  const next = fakeSessionsApi();
  const listener = vi.fn();
  guard.subscribe(listener);
  guard.resume(next);
  expect(listener).toHaveBeenCalledTimes(1);
  expect(guard.lapsed()).toBe(false);
  expect(guard.api).toBe(api);
  await api.read('G1');
  expect(sent(next, 'read')).toBe(1);
  expect(sent(first, 'read')).toBe(0);
});

test('a 401 from a request made before the resume never lapses the new connection', async () => {
  const first = fakeSessionsApi();
  const guard = guarded(first);
  const release = holdRead(first);
  const late = guard.api.read('G1');
  first.failNext(rejected(), 'list');
  await expect(guard.api.list(0)).rejects.toMatchObject({ status: 401 });
  const next = fakeSessionsApi();
  guard.resume(next);
  release(rejected());
  // The old answer is not passed on: the read is asked again over the new connection.
  await expect(late).resolves.toMatchObject({ id: 'G1' });
  expect(guard.lapsed()).toBe(false);
  expect(sent(next, 'read')).toBe(1);
});

test('a read the old connection answers after the resume is asked again over the new one', async () => {
  const first = fakeSessionsApi();
  const guard = guarded(first);
  const release = holdRead(first);
  const late = guard.api.read('G1');
  first.failNext(rejected(), 'list');
  await expect(guard.api.list(0)).rejects.toMatchObject({ status: 401 });
  const next = fakeSessionsApi(museum({ title: 'Read with the new token' }));
  guard.resume(next);
  release(museum({ title: 'Read with the old token' }));
  await expect(late).resolves.toMatchObject({ title: 'Read with the new token' });
});

test('a read answered while the connection is lapsed is refused here at once, as not connected', async () => {
  const first = fakeSessionsApi();
  const guard = guarded(first);
  const release = holdRead(first);
  const late = guard.api.read('G1');
  first.failNext(rejected(), 'list');
  await expect(guard.api.list(0)).rejects.toMatchObject({ status: 401 });
  release(museum({ title: 'Read with the old token' }));
  // Not passed on, and not held until a token comes: it settles now, refused here. It was sent,
  // so the reader is told its answer was not used, not that it was not sent.
  await expect(late).rejects.toBeInstanceOf(NotConnected);
  await expect(late).rejects.toMatchObject({
    detail: 'The server did not accept the token, so this answer was not used',
  });
  expect(sent(first, 'read')).toBe(1);
});

test('a write is never sent again: its own answer is passed on as it came', async () => {
  const first = fakeSessionsApi();
  const guard = guarded(first);
  let land: () => void = () => undefined;
  const landed = new Promise<void>((resolve) => {
    land = resolve;
  });
  const real = first.feedback.bind(first);
  first.feedback = async (...args) => {
    await landed;
    return real(...args);
  };
  const { version } = await first.read('G1');
  const write = guard.api.feedback(
    'G1',
    { version, retry_key: 'k1' },
    {
      item_id: 'Q1',
      revision: 1,
      action: 'add',
      comment: 'Sent once',
    },
  );
  first.failNext(rejected(), 'list');
  await expect(guard.api.list(0)).rejects.toMatchObject({ status: 401 });
  const next = fakeSessionsApi();
  guard.resume(next);
  land();
  await expect(write).resolves.toMatchObject({ id: 'G1' });
  expect(sent(next, 'feedback')).toBe(0);
  expect(sent(first, 'feedback')).toBe(1);
});

test('only a success or a refusal of the request shows the token was accepted', async () => {
  const first = fakeSessionsApi();
  const guard = guarded(first);
  // A server error says nothing about the token.
  first.failNext(new Refusal(502, 'Bad gateway', 'Try again.'), 'read');
  await expect(guard.api.read('G1')).rejects.toMatchObject({ status: 502 });
  expect(guard.accepted()).toBe(false);
  first.failNext(new Refusal(404, 'Not found', 'Check the ID.'), 'read');
  await expect(guard.api.read('G1')).rejects.toMatchObject({ status: 404 });
  expect(guard.accepted()).toBe(true);
});
