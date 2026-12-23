// managed by template-core: common/http.ts's contract.
import { describe as group, expect, test, vi } from 'vitest';
import { z } from 'zod';

import { HttpError, NetworkError, ResponseShapeError, describe } from './errors.ts';
import { createHttpClient } from './http.ts';

const Thing = z.object({ id: z.number() });

function answering(response: Response) {
  return vi.fn<typeof fetch>(() => Promise.resolve(response));
}

group('get', () => {
  test('parses the answer with the schema', async () => {
    const send = answering(Response.json({ id: 1 }));
    await expect(createHttpClient(send).get('/api/x', Thing, { q: 'a b' })).resolves.toEqual({
      id: 1,
    });
    expect(send).toHaveBeenCalledWith('/api/x?q=a+b', {
      headers: { accept: 'application/json' },
    });
  });

  test('without a query', async () => {
    const send = answering(Response.json({ id: 2 }));
    await createHttpClient(send).get('/api/x', Thing);
    expect(send.mock.calls[0]?.[0]).toBe('/api/x');
  });

  test('a failure status is an HttpError', async () => {
    const client = createHttpClient(answering(new Response('no', { status: 503 })));
    const error = await client.get('/api/x', Thing).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(HttpError);
    expect(error).toMatchObject({ status: 503, url: '/api/x' });
  });

  test('the wrong shape is a ResponseShapeError', async () => {
    const client = createHttpClient(answering(Response.json({ id: 'one' })));
    await expect(client.get('/api/x', Thing)).rejects.toBeInstanceOf(ResponseShapeError);
  });

  test('a body that is not JSON is a ResponseShapeError', async () => {
    const client = createHttpClient(answering(new Response('<html>')));
    await expect(client.get('/api/x', Thing)).rejects.toBeInstanceOf(ResponseShapeError);
  });

  test('no answer is a NetworkError', async () => {
    const down = vi.fn<typeof fetch>(() => Promise.reject(new TypeError('fetch failed')));
    await expect(createHttpClient(down).get('/api/x', Thing)).rejects.toBeInstanceOf(NetworkError);
  });

  test('the default client uses the global fetch', async () => {
    const send = answering(Response.json({ id: 3 }));
    vi.stubGlobal('fetch', send);
    await expect(createHttpClient().get('/api/x', Thing)).resolves.toEqual({ id: 3 });
  });
});

test('post sends JSON', async () => {
  const send = answering(Response.json({ id: 4 }));
  await createHttpClient(send).post('/api/x', { name: 'n' }, Thing);
  expect(send).toHaveBeenCalledWith('/api/x', {
    method: 'POST',
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    body: '{"name":"n"}',
  });
});

test.each([
  [new HttpError('/u', 404), 'The server refused the request (HTTP 404).'],
  [new ResponseShapeError('/u', 'x'), 'The server answered with something unexpected.'],
  [new NetworkError('/u', null), 'The server could not be reached.'],
  [new Error('x'), 'Something went wrong.'],
])('describe(%s)', (error, said) => {
  expect(describe(error)).toBe(said);
});
