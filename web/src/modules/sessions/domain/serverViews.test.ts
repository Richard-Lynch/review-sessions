// The client's schemas and its test fake against views the server itself built (written by
// python/tests/modules/sessions/test_server_views.py, which fails when the file is stale): each
// view parses, parsing drops nothing the server sent, and the fake answers with the same keys.
import { expect, test } from 'vitest';

import views from '../test/server-views.json';
import { fakeSessionsApi } from '../test/fakeSessionsApi.ts';
import { museumRound2 } from '../test/museum.ts';
import { feedbackPage, historyPage, impacts, readiness, session } from './schemas.ts';

/** Every path in `given` (objects at any depth) that `parsed` no longer has. */
function dropped(given: unknown, parsed: unknown, at = ''): string[] {
  if (Array.isArray(given)) {
    return Array.isArray(parsed)
      ? given.flatMap((g, i) => dropped(g, parsed[i], `${at}[${String(i)}]`))
      : [at];
  }
  if (given && typeof given === 'object') {
    if (!parsed || typeof parsed !== 'object') return [at];
    const out: Record<string, unknown> = { ...parsed };
    return Object.entries(given).flatMap(([k, v]) =>
      k in out ? dropped(v, out[k], `${at}.${k}`) : [`${at}.${k}`],
    );
  }
  return [];
}

const cases = [
  ['session (owner)', session, views.session],
  ['session (reviewer)', session, views.session_reviewer],
  ['readiness', readiness, views.readiness],
  ['impacts', impacts, views.impacts],
  ['history page', historyPage, views.history],
  ['feedback page', feedbackPage, views.feedback],
] as const;

test.each(cases)(
  'the server’s %s parses with the client schema and loses nothing',
  (_, schema, view) => {
    const parsed = schema.safeParse(view);
    expect(parsed.error?.issues ?? []).toEqual([]);
    expect(dropped(view, parsed.data)).toEqual([]);
  },
);

test('the views hold what the checks rely on', () => {
  expect(views.impacts.items.some((i) => i.status === 'needs_review' && i.changes.length > 0)).toBe(
    true,
  );
  expect(Object.keys(views.readiness.counts).sort()).toEqual([
    'changed',
    'deferred',
    'excepted',
    'open',
  ]);
  expect(views.session.role).toBe('owner');
  expect(views.session_reviewer.role).toBe('reviewer');
});

test('the fake answers with the keys the server sends', async () => {
  const api = fakeSessionsApi(museumRound2());
  const keys = (v: object) => Object.keys(v).sort();
  const read = await api.read('G1');
  expect(keys(read)).toEqual(keys(views.session));
  expect(keys(read.content)).toEqual(keys(views.session.content));
  expect(keys(read.feedback)).toEqual(keys(views.session.feedback));
  expect(keys(read.report)).toEqual(keys(views.session.report));
  const ready = await api.readiness('G1', read.revision);
  expect(keys(ready)).toEqual(keys(views.readiness));
  expect(keys(ready.counts)).toEqual(keys(views.readiness.counts));
  const impact = await api.impacts('G1', read.revision);
  expect(keys(impact)).toEqual(keys(views.impacts));
  const history = await api.history('G1', 0);
  expect(keys(history)).toEqual(keys(views.history));
  const event = history.events[0];
  const served = views.history.events[0];
  if (event && served) expect(keys(event)).toEqual(keys({ session_changed: {}, ...served }));
});
