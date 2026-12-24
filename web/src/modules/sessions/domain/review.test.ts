import { expect, test } from 'vitest';

import type { Row } from './review.ts';
import {
  approvalKey,
  cardGraph,
  diffItems,
  FILTERS,
  itemGraph,
  layers,
  matchesFilter,
  own,
  reapproved,
  rows,
  threads,
  view,
} from './review.ts';
import { museum } from '../test/museum.ts';
import type { Card, FeedbackEvent, Item } from './schemas.ts';

const card = (id: string, depends_on: string[] = []): Card => ({
  id,
  title: `Card ${id}`,
  kind: 'question',
  body: `Body of ${id}`,
  recommendation: '',
  alternatives: [],
  evidence: [],
  depends_on,
});

const row = (id: string, status: Row['status'], depends_on: string[] = []): Row => ({
  card: card(id, depends_on),
  impact: undefined,
  status,
});

const ALL: Row[] = [
  row('Q1', 'needs_review'),
  row('Q2', 'current', ['Q1']),
  row('Q3', 'unanswered', ['Q2']),
  row('Q4', 'retired'),
  row('Q5', 'unresolved_baseline'),
];

test('rows default to unanswered and take the impact status', () => {
  const session = museum();
  session.feedback.impacts = [
    {
      item_id: 'Q2',
      status: 'current',
      choice: 'accept',
      baseline: 1,
      changes: [],
      changes_omitted: 0,
    },
  ];
  expect(rows(session).map((r) => r.status)).toEqual(['unanswered', 'current']);
});

test('each filter selects its rows', () => {
  const pick = (f: (typeof FILTERS)[number]) =>
    ALL.filter((r) => matchesFilter(f, r)).map((r) => r.card.id);
  expect(pick('All')).toEqual(['Q1', 'Q2', 'Q3', 'Q4', 'Q5']);
  expect(pick('Answered')).toEqual(['Q2']);
  expect(pick('Changed')).toEqual(['Q1', 'Q5']);
  expect(pick('Unresolved')).toEqual(['Q1', 'Q3', 'Q5']);
});

test('totals, the graph selection and the visible rows agree', () => {
  const near = view(ALL, '', [], 'Q2');
  expect(near.visible.map((r) => r.card.id)).toEqual(['Q1', 'Q2', 'Q3']);
  expect(near.totals).toEqual({ All: 3, Unresolved: 2, Changed: 1, Answered: 1 });
  const searched = view(ALL, 'body of q3', ['Unresolved']);
  expect(searched.visible.map((r) => r.card.id)).toEqual(['Q3']);
  expect(searched.totals.All).toBe(1);
  for (const f of FILTERS) {
    expect(view(ALL, '', [f]).visible).toHaveLength(view(ALL, '', []).totals[f]);
  }
});

test('every combination of filters shows exactly the rows its pressed totals count', () => {
  const kinds = ['Unresolved', 'Changed', 'Answered'] as const;
  const everything = view(ALL, '', []);
  for (let mask = 1; mask < 1 << kinds.length; mask++) {
    const chosen = kinds.filter((_, bit) => mask & (1 << bit));
    const { visible, totals } = view(ALL, '', chosen);
    // Every pressed button's total is the visible rows it matches, and every visible row is
    // matched by a pressed button: totals and rows agree, whatever is combined.
    for (const f of chosen) {
      expect(visible.filter((r) => matchesFilter(f, r))).toHaveLength(totals[f]);
    }
    expect(visible.every((r) => chosen.some((f) => matchesFilter(f, r)))).toBe(true);
    expect(visible.length).toBeGreaterThanOrEqual(Math.max(...chosen.map((f) => totals[f])));
    expect(totals).toEqual(everything.totals);
  }
  const ids = (chosen: Parameters<typeof view>[2]) =>
    view(ALL, '', chosen).visible.map((r) => r.card.id);
  expect(ids(['Answered', 'Changed'])).toEqual(['Q1', 'Q2', 'Q5']);
  expect(ids(['Unresolved', 'Changed'])).toEqual(ids(['Unresolved']));
  expect(ids(['All'])).toEqual(ids([]));
});

const event = (seq: number, extra: Partial<FeedbackEvent>): FeedbackEvent => ({
  id: `F${String(seq)}`,
  seq,
  at: '2026-01-01T10:00:00Z',
  actor: { id: 'editor', kind: 'human' },
  item_id: 'Q1',
  revision: 1,
  action: 'add',
  choice: null,
  comment: null,
  comment_id: null,
  anchor: null,
  anchor_status: null,
  private: false,
  imported: false,
  ...extra,
});

test('threads apply edits in order and keep archived ones marked', () => {
  const events = [
    event(4, { action: 'edit', comment: 'Second edit', comment_id: 'F1' }),
    event(1, { comment: 'Original' }),
    event(2, { choice: 'accept' }),
    event(3, { action: 'edit', comment: 'First edit', comment_id: 'F1' }),
    event(5, { comment: 'To archive' }),
    event(6, { action: 'archive', comment_id: 'F5' }),
    event(7, { item_id: 'Q2', comment: 'Elsewhere' }),
  ];
  expect(threads(events, 'Q1').map((t) => [t.root.id, t.text, t.edits, t.archived])).toEqual([
    ['F1', 'Second edit', 2, false],
    ['F5', 'To archive', 0, true],
  ]);
});

test('threads are in time order across the shared and private streams', () => {
  // The private stream numbers its own events: the note is seq 3 there, its shared copy seq 1 in
  // the shared stream, yet the note came first.
  const events = [
    event(1, { id: 'F1', comment_id: 'F1', comment: 'Shared copy', at: '2026-01-01T10:05:00Z' }),
    event(3, {
      id: 'P3',
      comment_id: 'P3',
      private: true,
      comment: 'My note',
      at: '2026-01-01T10:00:00Z',
    }),
    event(4, {
      id: 'P4',
      private: true,
      action: 'share',
      comment_id: 'P3',
      at: '2026-01-01T10:05:00Z',
    }),
  ];
  expect(threads(events, 'Q1').map((t) => [t.root.id, t.shared])).toEqual([
    ['P3', true],
    ['F1', false],
  ]);
});

test('the card graph has only edges between known cards', () => {
  const graph = cardGraph([...ALL, row('Q6', 'unanswered', ['missing'])]);
  expect(graph.edges).toEqual([
    { from: 'Q2', to: 'Q1' },
    { from: 'Q3', to: 'Q2' },
  ]);
  expect(graph.nodes).toHaveLength(6);
});

const item = (id: string, extra: Partial<Item> = {}): Item => ({
  id,
  key: '',
  kind: 'issue',
  title: `Item ${id}`,
  body: '',
  owner: '',
  repository: '',
  labels: [],
  milestone: '',
  children: [],
  blockers: [],
  size: '',
  scope: '',
  status: '',
  file_count: null,
  files: [],
  created_at: '',
  updated_at: '',
  tokens: null,
  minutes: null,
  archived: false,
  acceptance: [],
  changes: [],
  proof: [],
  discussion: [],
  ...extra,
});

test('the item graph follows children or blockers', () => {
  const items = [
    item('e', { key: 'E1', children: ['a', 'b'] }),
    item('a', { blockers: ['b'] }),
    item('b'),
  ];
  expect(itemGraph(items, 'children').edges).toEqual([
    { from: 'e', to: 'a' },
    { from: 'e', to: 'b' },
  ]);
  expect(itemGraph(items, 'blockers').edges).toEqual([{ from: 'a', to: 'b' }]);
  expect(itemGraph(items, 'children').nodes[0]?.label).toBe('E1 · Item e');
  expect(itemGraph(items, 'children').nodes[1]?.label).toBe('a · Item a');
});

test('layers place each node after its deepest parent, and a cycle ends', () => {
  const nodes = ['a', 'b', 'c'].map((id) => ({ id, label: id }));
  const depth = layers(nodes, [
    { from: 'a', to: 'b' },
    { from: 'b', to: 'c' },
    { from: 'a', to: 'c' },
  ]);
  expect([...depth.values()]).toEqual([0, 1, 2]);
  const cycle = layers(nodes.slice(0, 2), [
    { from: 'a', to: 'b' },
    { from: 'b', to: 'a' },
  ]);
  expect(Math.max(...cycle.values())).toBeLessThan(2);
});

test('diffItems lists changed fields and added or removed items', () => {
  const before = [item('a', { children: ['b'] }), item('b'), item('gone')];
  const after = [item('a'), item('b', { title: 'Renamed' }), item('new')];
  expect(diffItems(before, after)).toEqual([
    { id: 'a', label: 'a · Item a', field: 'children', before: '["b"]', after: '[]' },
    { id: 'b', label: 'b · Renamed', field: 'title', before: 'Item b', after: 'Renamed' },
    { id: 'gone', label: 'gone · Item gone', field: 'item', before: 'present', after: 'absent' },
    { id: 'new', label: 'new · Item new', field: 'item', before: 'absent', after: 'present' },
  ]);
});

test('the comparison leaves out bookkeeping timestamps', () => {
  const before = [item('a', { updated_at: '2026-01-01T00:00:00Z' })];
  const after = [item('a', { updated_at: '2026-01-02T00:00:00Z', created_at: 'x' })];
  expect(diffItems(before, after)).toEqual([]);
  // `provided` and `cleared` are the server's record of which fields a write touched.
  const touched = { provided: ['title'], cleared: ['owner'] };
  expect(diffItems(before, [{ ...item('a'), ...touched }])).toEqual([]);
});

test('an approval is bound to the revision and the exact terms shown', () => {
  const e = {
    item_id: 'Q1',
    owner: 'ada',
    reason: 'Later',
    date: '2026-02-01',
    scope: 'Q1',
    approved_by: { id: 'cleo' },
  };
  const key = approvalKey(2, e);
  expect(reapproved(2, [e], [key])).toEqual({
    send: [{ item_id: 'Q1', owner: 'ada', reason: 'Later', date: '2026-02-01', scope: 'Q1' }],
    uncovered: [],
  });
  // New wording, or another revision, leaves the old approval matching nothing.
  expect(reapproved(2, [{ ...e, reason: 'Never' }], [key])).toEqual({
    send: [],
    uncovered: ['Q1'],
  });
  expect(reapproved(3, [e], [key])).toEqual({ send: [], uncovered: ['Q1'] });
  // Two earlier signers on one item: one approval covers it, and it is sent once.
  const other = { ...e, approved_by: { id: 'eve' } };
  expect(reapproved(2, [e, other], [key, approvalKey(2, other)]).send).toHaveLength(1);
});

test("own finds only a record's own keys, never its prototype's", () => {
  const record: Record<string, number> = { Q1: 1, constructor: 2 };
  expect(own(record, 'Q1')).toBe(1);
  expect(own(record, 'constructor')).toBe(2);
  expect(own({}, 'toString')).toBeUndefined();
  expect(own({}, '__proto__')).toBeUndefined();
});
