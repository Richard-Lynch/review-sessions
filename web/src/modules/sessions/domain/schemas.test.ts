import { expect, test } from 'vitest';

import { museumRound2 } from '../test/museum.ts';
import {
  anchor,
  catalog,
  feedbackPage,
  historyPage,
  impacts,
  problem,
  readiness,
  recordView,
  revision,
  session,
  signature,
} from './schemas.ts';

test('a full session view round-trips through its schema', () => {
  const view = museumRound2();
  expect(session.parse(JSON.parse(JSON.stringify(view)))).toEqual(view);
});

test('a text-only proposal needs only a title: every list defaults', () => {
  const parsed = session.parse({
    id: 'T1',
    title: 'Plain note',
    version: 1,
    state: 'draft',
    members: {},
    role: 'owner',
    actor: { id: 'editor', kind: 'human' },
    content: { title: 'Plain note' },
    revision: 1,
    feedback: { events: [], impacts: [], signatures: [], blockers: [] },
    report: {},
  });
  expect(parsed.content).toEqual({ title: 'Plain note', cards: [], items: [], references: [] });
  expect(parsed.report.totals).toEqual({ items: 0, minutes: 0, tokens: 0 });
});

test('items and cards keep fields the client does not know (looseObject)', () => {
  const parsed = session.parse({
    ...museumRound2(),
    content: {
      title: 'Epic',
      cards: [{ id: 'C1', title: 'Check', kind: 'checklist', extra: 1 }],
      items: [{ id: 'i1', title: 'Epic', kind: 'epic', projects: [{ name: 'Guide' }] }],
    },
  });
  expect(parsed.content.cards[0]?.['extra']).toBe(1);
  expect(parsed.content.items[0]?.['projects']).toEqual([{ name: 'Guide' }]);
  expect(parsed.content.items[0]?.children).toEqual([]);
});

test('anchors are non-negative and ordered', () => {
  expect(anchor.safeParse({ field: 'body', start: 3, end: 1, quote: 'x' }).success).toBe(false);
  expect(anchor.safeParse({ field: 'body', start: -1, end: 1, quote: 'x' }).success).toBe(false);
  expect(anchor.safeParse({ field: 'body', start: 1, end: 1, quote: '' }).success).toBe(true);
});

test('an unknown choice or impact status is refused, not passed through', () => {
  const bad = { ...museumRound2().feedback.impacts[0], status: 'maybe' };
  expect(
    impacts.safeParse({ revision: 2, items: [bad], counts: {}, document_changes: [] }).success,
  ).toBe(false);
});

test('an impact from a server that does not count left-out changes parses as none left out', () => {
  const older: Record<string, unknown> = { ...museumRound2().feedback.impacts[0] };
  delete older['changes_omitted'];
  expect(older).not.toHaveProperty('changes_omitted');
  const parsed = impacts.parse({ revision: 2, items: [older], counts: {}, document_changes: [] });
  expect(parsed.items[0]?.changes_omitted).toBe(0);
});

test('a signature may name its actor by id only', () => {
  expect(signature.parse({ revision: 2, actor: 'editor', at: 'now', digest: 'd' }).actor).toEqual({
    id: 'editor',
    kind: 'unknown',
  });
});

test('pages, history, revisions, readiness and refusals parse', () => {
  expect(catalog.parse({ sessions: [], next_cursor: null }).next_cursor).toBeNull();
  expect(
    feedbackPage.parse({ events: museumRound2().feedback.events, next_cursor: 2 }).events,
  ).toHaveLength(2);
  const actor = { id: 'editor', kind: 'human' };
  expect(
    historyPage.parse({
      events: [{ actor, at: 'now', action: 'publish', version: 2, changed: { Q1: ['body'] } }],
      next_cursor: null,
    }).events,
  ).toHaveLength(1);
  expect(
    revision.parse({ number: 1, at: 'now', actor, content: { title: 'T' } }).content.cards,
  ).toEqual([]);
  expect(
    readiness.parse({
      revision: 2,
      ready: false,
      blockers: [{ item_id: 'Q1', kind: 'open', reason: 'Q1 needs review' }],
      counts: { open: 1, deferred: 0, changed: 1, excepted: 0 },
      signed: false,
    }).ready,
  ).toBe(false);
  expect(problem.safeParse({ detail: 'Stale' }).success).toBe(false);
});

test('the imported mark on discussion entries and revisions is kept, never stripped', () => {
  const view = museumRound2();
  const items = [
    {
      id: 'T1',
      discussion: [
        {
          actor: { id: 'elsewhere', kind: 'human' },
          at: '2026-01-01',
          text: 'Old',
          imported: true,
        },
      ],
    },
  ];
  const wire: unknown = JSON.parse(
    JSON.stringify({ ...view, content: { ...view.content, items } }),
  );
  const parsed = session.parse(wire);
  expect(parsed.content.items[0]?.discussion[0]?.imported).toBe(true);
  const rev = revision.parse({
    number: 1,
    at: '2026-01-01',
    actor: { id: 'ada', kind: 'human' },
    content: view.content,
    imported: true,
  });
  expect(rev.imported).toBe(true);
});

test('a history event keeps what changed on the session itself, and has none when absent', () => {
  const base = {
    actor: { id: 'ada', kind: 'human' },
    at: null,
    action: 'change',
    version: 2,
    changed: {},
  };
  const page = historyPage.parse({
    events: [{ ...base, session_changed: { members: ['cleo: reviewer'], order: ['cards'] } }, base],
    next_cursor: null,
  });
  expect(page.events[0]?.session_changed).toEqual({
    members: ['cleo: reviewer'],
    order: ['cards'],
  });
  expect(page.events[1]?.session_changed).toEqual({});
});

test('a record read from the live draft has no revision', () => {
  expect(recordView.parse({ revision: null, record: { id: 'Q1' } }).revision).toBeNull();
  expect(recordView.parse({ revision: 2, record: { id: 'Q1' } }).revision).toBe(2);
});
