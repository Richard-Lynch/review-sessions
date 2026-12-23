import { expect, test, vi } from 'vitest';

import { NetworkError, ResponseShapeError } from '../../../common/errors.ts';
import { museum } from '../test/museum.ts';
import { Refusal } from '../ports/SessionsApi.ts';
import { BASE, httpSessionsApi } from './httpSessionsApi.ts';

const W = { version: 3, retry_key: 'k1' };

function stub(answer: () => Response | Promise<Response>) {
  const send = vi.fn<typeof fetch>(() => Promise.resolve(answer()));
  return { send, api: httpSessionsApi(send)('token-1') };
}

function sent(send: ReturnType<typeof stub>['send'], call = 0) {
  const [url, init] = send.mock.calls[call] ?? [];
  const headers = new Headers(init?.headers);
  const body: unknown = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined;
  return { url, method: init?.method ?? 'GET', auth: headers.get('authorization'), body };
}

test('every request carries the Bearer token and never an actor', async () => {
  const { send, api } = stub(() => Response.json(museum()));
  await api.read('G+1');
  await api.feedback('G1', W, { item_id: 'Q1', revision: 1, action: 'add', choice: 'accept' });
  expect(sent(send, 0)).toMatchObject({ url: `${BASE}/G%2B1`, auth: 'Bearer token-1' });
  const post = sent(send, 1);
  expect(post).toMatchObject({
    url: `${BASE}/G1/feedback`,
    method: 'POST',
    auth: 'Bearer token-1',
  });
  expect(post.body).toEqual({
    version: 3,
    retry_key: 'k1',
    item_id: 'Q1',
    revision: 1,
    action: 'add',
    choice: 'accept',
  });
  expect(JSON.stringify(post.body)).not.toContain('actor');
});

test('each write goes to its contract I route with version and retry key', async () => {
  const { send, api } = stub(() => Response.json(museum()));
  const content = { title: 'New' };
  await api.create(content, 'k0');
  await api.change('G1', W, { action: 'publish', data: {} });
  await api.sign('G1', W, 2, []);
  await api.importPackage('{"schema_version":2}', 'k2');
  expect([0, 1, 2, 3].map((i) => [sent(send, i).url, sent(send, i).body])).toEqual([
    [BASE, { content, retry_key: 'k0' }],
    [`${BASE}/G1/change`, { ...W, command: { action: 'publish', data: {} } }],
    [`${BASE}/G1/sign`, { ...W, revision: 2, exceptions: [] }],
    [`${BASE}/import`, { package: { schema_version: 2 }, retry_key: 'k2' }],
  ]);
});

test('reads page by cursor and parse their answers', async () => {
  const answers: Record<string, unknown> = {
    [`${BASE}?cursor=2`]: {
      sessions: [{ id: 'G1', title: 'T', version: 1, state: 'draft' }],
      next_cursor: null,
    },
    [`${BASE}/G1/history?cursor=0`]: { events: [], next_cursor: null },
    [`${BASE}/G1/revisions/2`]: {
      number: 2,
      at: 'now',
      actor: { id: 'editor', kind: 'human' },
      content: { title: 'T' },
    },
    [`${BASE}/G1/impacts?revision=2`]: { revision: 2, items: [], counts: {}, document_changes: [] },
    [`${BASE}/G1/readiness?revision=2`]: {
      revision: 2,
      ready: true,
      blockers: [],
      counts: { open: 0, deferred: 0, changed: 0, excepted: 0 },
      signed: false,
    },
    [`${BASE}/G1/records/a%2Bb%26c?revision=2`]: {
      revision: 2,
      record: { id: 'a+b&c', kind: 'card', title: 'T', body: 'B' },
    },
    [`${BASE}/G1/package`]: { format: 'review-sessions/workspace', schema_version: 2 },
  };
  const send = vi.fn<typeof fetch>((url) =>
    Promise.resolve(Response.json(answers[typeof url === 'string' ? url : ''])),
  );
  const api = httpSessionsApi(send)('t');
  expect((await api.list(2)).sessions).toHaveLength(1);
  expect((await api.history('G1', 0)).next_cursor).toBeNull();
  expect((await api.revision('G1', 2)).number).toBe(2);
  expect((await api.impacts('G1', 2)).revision).toBe(2);
  expect((await api.readiness('G1', 2)).ready).toBe(true);
  expect(JSON.parse(await api.exportPackage('G1'))).toMatchObject({ schema_version: 2 });
  expect((await api.record('G1', 'a+b&c', 2)).record['body']).toBe('B');
});

test('no ID reaches another route: an ID the server would refuse is refused before sending', async () => {
  const { send, api } = stub(() => Response.json({}));
  const refused = [
    '..',
    '.',
    '',
    'G1/package',
    'G1%2Fpackage',
    'a\\b',
    'a?b',
    'a#b',
    'a b',
    'a\u0000b',
    'x'.repeat(129),
  ];
  for (const id of refused) {
    await expect(api.record('G1', id, 1)).rejects.toBeInstanceOf(Refusal);
    await expect(api.read(id)).rejects.toBeInstanceOf(Refusal);
  }
  expect(send).not.toHaveBeenCalled();
});

test('a refusal keeps the server’s detail and recovery', async () => {
  const { api } = stub(() =>
    Response.json({ detail: 'Stale version', recovery: 'Reload and compare.' }, { status: 409 }),
  );
  const error = await api
    .feedback('G1', W, { item_id: 'Q1', revision: 1, action: 'add' })
    .catch((e: unknown) => e);
  expect(error).toBeInstanceOf(Refusal);
  expect(error).toMatchObject({
    status: 409,
    detail: 'Stale version',
    recovery: 'Reload and compare.',
    conflict: true,
  });
  const read = await api.read('G1').catch((e: unknown) => e);
  expect(read).toBeInstanceOf(Refusal);
});

test('a refusal without contract I’s body still says its status', async () => {
  const { api } = stub(() => new Response('upstream down', { status: 502 }));
  await expect(api.list(0)).rejects.toMatchObject({
    status: 502,
    detail: 'HTTP 502',
    conflict: false,
  });
});

test('a network failure stays a NetworkError', async () => {
  const send = vi.fn<typeof fetch>(() => Promise.reject(new TypeError('offline')));
  const api = httpSessionsApi(send)('t');
  await expect(api.read('G1')).rejects.toBeInstanceOf(NetworkError);
  await expect(api.exportRevision('G1', 'html', 1)).rejects.toBeInstanceOf(NetworkError);
});

test('exports are typed by the MIME type the server sent', async () => {
  const html = stub(
    () =>
      new Response('<h1>Guide</h1>', {
        headers: {
          'content-type': 'text/html; charset=utf-8',
          'content-disposition': 'attachment; filename="G1-r2.html"',
        },
      }),
  );
  const got = await html.api.exportRevision('G1', 'html', 2);
  expect(got).toMatchObject({ mediaType: 'text/html', filename: 'G1-r2.html' });
  expect(await got.blob.text()).toBe('<h1>Guide</h1>');
  expect(sent(html.send).url).toBe(`${BASE}/G1/export?format=html&revision=2`);

  const json = stub(() => new Response('{}', { headers: { 'content-type': 'application/json' } }));
  expect((await json.api.exportRevision('G1', 'json', 1)).filename).toBe('G1-r1.json');

  const wrong = stub(() => new Response('{}', { headers: { 'content-type': 'application/json' } }));
  await expect(wrong.api.exportRevision('G1', 'html', 1)).rejects.toBeInstanceOf(
    ResponseShapeError,
  );
  const untyped = stub(() => new Response('x', { headers: { 'content-type': '' } }));
  await expect(untyped.api.exportRevision('G1', 'html', 1)).rejects.toThrow('no type');

  const refused = stub(() =>
    Response.json({ detail: 'Not signed', recovery: 'Sign first.' }, { status: 409 }),
  );
  await expect(refused.api.exportRevision('G1', 'html', 1)).rejects.toBeInstanceOf(Refusal);
});

test('an answer of the wrong shape is a ResponseShapeError', async () => {
  const { api } = stub(() => Response.json({ id: 'G1' }));
  await expect(api.read('G1')).rejects.toBeInstanceOf(ResponseShapeError);
});

test('the default fetcher is the global fetch', async () => {
  const global = vi.fn<typeof fetch>(() => Promise.resolve(Response.json(museum())));
  vi.stubGlobal('fetch', global);
  await httpSessionsApi()('t').read('G1');
  expect(global).toHaveBeenCalledOnce();
});

const EXACT = '{"content":{"items":[{"custom":{"n":9007199254740993,"f":1.0,"2":"b","1":"a"}}]}}';

test('an exported package is the exact text the server sent', async () => {
  const { api } = stub(
    () => new Response(EXACT, { headers: { 'content-type': 'application/json' } }),
  );
  expect(await api.exportPackage('G1')).toBe(EXACT);
});

test('an imported package is sent byte for byte as pasted', async () => {
  const { send, api } = stub(() => Response.json(museum()));
  await api.importPackage(EXACT, 'k9');
  expect(send.mock.calls[0]?.[1]?.body).toBe(`{"package":${EXACT},"retry_key":"k9"}`);
});

test('a package exported then imported reaches the server unchanged', async () => {
  const { send, api } = stub(() =>
    send.mock.calls.length === 1
      ? new Response(EXACT, { headers: { 'content-type': 'application/json' } })
      : Response.json(museum()),
  );
  await api.importPackage(await api.exportPackage('G1'), 'k10');
  expect(send.mock.calls[1]?.[1]?.body).toBe(`{"package":${EXACT},"retry_key":"k10"}`);
});

test('text that is not one JSON object is never exported or sent', async () => {
  const bad = stub(() => new Response('[1]', { headers: { 'content-type': 'application/json' } }));
  await expect(bad.api.exportPackage('G1')).rejects.toBeInstanceOf(ResponseShapeError);
  const { send, api } = stub(() => Response.json(museum()));
  await expect(api.importPackage('1},"retry_key":"x', 'k')).rejects.toBeInstanceOf(Refusal);
  expect(send).not.toHaveBeenCalled();
  const odd = stub(() => Response.json({ not: 'a session' }));
  await expect(odd.api.importPackage('{}', 'k')).rejects.toBeInstanceOf(ResponseShapeError);
  const off = httpSessionsApi(() => Promise.reject(new TypeError('offline')))('t');
  await expect(off.exportPackage('G1')).rejects.toBeInstanceOf(NetworkError);
});
