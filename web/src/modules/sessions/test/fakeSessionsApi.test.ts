// The fake follows the server's rules, so the views' tests mean what they say.
import { expect, test } from 'vitest';

import type { FeedbackInput, Session } from '../domain/schemas.ts';
import { Refusal } from '../ports/SessionsApi.ts';
import { capped, fakeSessionsApi } from './fakeSessionsApi.ts';
import { item, museum, museumRound2 } from './museum.ts';

const w = (version: number, retry_key: string) => ({ version, retry_key });

test('a stale version is refused with 409 and nothing changes', async () => {
  const api = fakeSessionsApi();
  const input: FeedbackInput = { item_id: 'Q1', revision: 1, action: 'add', choice: 'accept' };
  await expect(api.feedback('G1', w(2, 'k1'), input)).rejects.toMatchObject({ status: 409 });
  expect((await api.read('G1')).feedback.events).toEqual([]);
});

test('an identical retry has one effect; a reused key with other input is refused', async () => {
  const api = fakeSessionsApi();
  const input: FeedbackInput = { item_id: 'Q1', revision: 1, action: 'add', comment: 'Once' };
  const first = await api.feedback('G1', w(3, 'k1'), input);
  const again = await api.feedback('G1', w(3, 'k1'), input);
  expect(again).toBe(first);
  expect(first.feedback.events).toHaveLength(1);
  expect(first.version).toBe(4);
  await expect(
    api.feedback('G1', w(4, 'k1'), { ...input, comment: 'Other' }),
  ).rejects.toMatchObject({
    status: 409,
    detail: 'Retry key reused with other input',
  });
});

test('signing is refused while blockers remain, and records the revision when clear', async () => {
  const api = fakeSessionsApi(museumRound2());
  await expect(api.sign('G1', w(7, 's1'), 2, [])).rejects.toBeInstanceOf(Refusal);
  const answered = await api.feedback('G1', w(7, 'f1'), {
    item_id: 'Q1',
    revision: 2,
    action: 'add',
    choice: 'accept',
  });
  expect(answered.feedback.blockers).toEqual([]);
  const signed = await api.sign('G1', w(8, 's2'), 2, []);
  expect(signed.feedback.signatures).toMatchObject([{ revision: 2, digest: 'sha256:r2' }]);
  expect((await api.readiness('G1', 2)).signed).toBe(true);
});

test('an unknown session is a 404 with a recovery', async () => {
  await expect(fakeSessionsApi().read('nope')).rejects.toMatchObject({
    status: 404,
    recovery: 'Open the session list.',
  });
});

test('feedback streams keep private notes apart and page from a cursor', async () => {
  const api = fakeSessionsApi();
  await api.feedback('G1', w(3, 'a'), {
    item_id: 'Q1',
    revision: 1,
    action: 'add',
    comment: 'Shared',
  });
  await api.feedback('G1', w(4, 'b'), {
    item_id: 'Q1',
    revision: 1,
    action: 'add',
    comment: 'Mine',
    private: true,
  });
  const seen = (await api.read('G1')).feedback.events.map((e) => [e.comment, e.private]);
  expect(seen).toEqual([
    ['Shared', false],
    ['Mine', true],
  ]);
  // A note-only write leaves no history event.
  expect((await api.history('G1', 0)).events.map((e) => e.action)).toEqual(['feedback']);
  expect((await api.revision('G1', 1)).number).toBe(1);
  expect((await api.impacts('G1', 1)).counts).toEqual({ unanswered: 2 });
  const view = await api.read('G1');
  // Private notes number in a stream of their own.
  expect(view.feedback.events.map((e) => [e.id, e.seq, e.private])).toEqual([
    ['F1', 1, false],
    ['P1', 1, true],
  ]);
});

test('a choice and a comment are two events, on the latest published revision only', async () => {
  const api = fakeSessionsApi();
  const both = await api.feedback('G1', w(3, 'a'), {
    item_id: 'Q1',
    revision: 1,
    action: 'add',
    choice: 'change',
    comment: 'Use the lift',
  });
  expect(both.feedback.events.map((e) => [e.choice, e.comment])).toEqual([
    ['change', null],
    [null, 'Use the lift'],
  ]);
  expect(both.feedback.impacts[0]).toMatchObject({ item_id: 'Q1', status: 'current' });
  await expect(
    api.feedback('G1', w(4, 'b'), { item_id: 'Q1', revision: 2, action: 'add', comment: 'x' }),
  ).rejects.toMatchObject({ status: 409 });
  await expect(
    api.feedback('G1', w(4, 'c'), { item_id: 'Q1', revision: 1, action: 'add' }),
  ).rejects.toMatchObject({ status: 422 });
  await expect(
    api.feedback('G1', w(4, 'd'), { item_id: 'E1', revision: 1, action: 'add', choice: 'accept' }),
  ).rejects.toMatchObject({ status: 422 });
});

test('edit, archive and share name only the original; a shared note is frozen', async () => {
  const api = fakeSessionsApi();
  const note = { item_id: 'Q1', revision: 1 } as const;
  const noted = await api.feedback('G1', w(3, 'a'), {
    ...note,
    action: 'add',
    comment: 'Mine',
    private: true,
  });
  const id = noted.feedback.events[0]?.comment_id ?? '';
  const change = (key: string, extra: Partial<FeedbackInput>) =>
    api.feedback('G1', w(3, key), { ...note, action: 'edit', notes_seq: 1, ...extra });
  await expect(
    change('x', { comment_id: id, comment: 'Changed', private: true }),
  ).rejects.toMatchObject({ status: 422 });
  await expect(change('y', { comment_id: id })).rejects.toMatchObject({ status: 422 });
  const edited = await change('z', { comment_id: id, comment: 'Changed' });
  expect(edited.feedback.events.at(-1)).toMatchObject({
    action: 'edit',
    private: true,
    comment_id: id,
  });
  // A share copies the note as last edited into the shared stream (a versioned write) and marks
  // the note shared; the copy cannot be shared, and the note can no longer change.
  const shared = await api.feedback('G1', w(3, 's'), { ...note, action: 'share', comment_id: id });
  expect(shared.version).toBe(4);
  expect(shared.feedback.events.filter((e) => !e.private).map((e) => e.comment)).toEqual([
    'Changed',
  ]);
  expect(shared.feedback.events.filter((e) => e.private).at(-1)).toMatchObject({
    action: 'share',
    comment_id: id,
  });
  const copy = shared.feedback.events.find((e) => !e.private)?.comment_id ?? '';
  await expect(
    api.feedback('G1', w(4, 't'), { ...note, action: 'share', comment_id: copy }),
  ).rejects.toMatchObject({ status: 422 });
  for (const [key, extra] of [
    ['u', { action: 'archive' }],
    ['v', { action: 'edit', comment: 'Again' }],
    ['x2', { action: 'share' }],
  ] as const) {
    await expect(
      api.feedback('G1', w(4, key), { ...note, comment_id: id, notes_seq: 3, ...extra }),
    ).rejects.toMatchObject({ status: 422 });
  }
  const archived = await api.feedback('G1', w(4, 'w'), {
    ...note,
    action: 'archive',
    comment_id: copy,
  });
  expect(archived.feedback.events.filter((e) => !e.private).at(-1)).toMatchObject({
    action: 'archive',
    comment_id: copy,
  });
});

test('the lifecycle counts revisions as the server does', async () => {
  const api = fakeSessionsApi();
  const draft = await api.create({ title: 'New' }, 'c1');
  expect(draft).toMatchObject({ state: 'draft', revision: 0 });
  expect(await api.create({ title: 'New' }, 'c1')).toBe(draft);
  await expect(api.impacts(draft.id, 0)).rejects.toMatchObject({ status: 422 });
  await expect(api.readiness(draft.id, 1)).rejects.toMatchObject({ status: 404 });
  await expect(api.exportRevision(draft.id, 'html', 1)).rejects.toMatchObject({ status: 404 });
  const one = await api.change(draft.id, w(1, 'p1'), { action: 'publish', data: {} });
  expect(one).toMatchObject({ state: 'published', revision: 1 });
  await expect(
    api.change(draft.id, w(2, 'p2'), { action: 'publish', data: {} }),
  ).rejects.toMatchObject({
    status: 422,
  });
  const revising = await api.change(draft.id, w(2, 'r1'), { action: 'revise', data: {} });
  expect(revising).toMatchObject({ state: 'draft', revision: 1 });
  const two = await api.change(draft.id, w(3, 'p3'), { action: 'publish', data: {} });
  expect(two.revision).toBe(2);
  const archived = await api.change(draft.id, w(4, 'a1'), { action: 'archive', data: {} });
  expect(archived.state).toBe('archived');
  const reopened = await api.change(draft.id, w(5, 'o1'), { action: 'reopen', data: {} });
  expect(reopened).toMatchObject({ state: 'draft', revision: 2 });
  await expect(
    api.change(draft.id, w(6, 'o2'), { action: 'reopen', data: {} }),
  ).rejects.toMatchObject({
    status: 422,
  });
  await expect(
    api.change(draft.id, w(6, 'v'), { action: 'revise', data: {} }),
  ).rejects.toMatchObject({
    status: 422,
  });
  const edited = await api.change(draft.id, w(6, 'e'), {
    action: 'replace',
    data: { title: 'Renamed', cards: [{ id: 'Q1', title: 'One' }] },
  });
  expect(edited).toMatchObject({ title: 'Renamed', state: 'draft' });
});

test('history pages oldest first', async () => {
  const api = fakeSessionsApi();
  for (const [i, comment] of ['a', 'b', 'c'].entries()) {
    await api.feedback('G1', w(3 + i, comment), {
      item_id: 'Q1',
      revision: 1,
      action: 'add',
      comment,
    });
  }
  const first = await api.history('G1', 0);
  expect(first.events.map((e) => e.version)).toEqual([4, 5]);
  expect(first.next_cursor).toBe(2);
  const rest = await api.history('G1', 2);
  expect(rest).toMatchObject({ next_cursor: null, events: [{ version: 6 }] });
});

const MEMBERS = { editor: 'reviewer', ada: 'owner', cleo: 'reviewer' };
const round2 = (extra: Partial<Session> = {}): Session => ({
  ...museumRound2(),
  members: MEMBERS,
  ...extra,
});
const exceptionFor = (item_id: string, owner = 'ada') => ({
  item_id,
  owner,
  reason: 'Later',
  date: '2026-02-01',
  scope: item_id,
});

test('only a human reviewer signs, once, covering every blocker with a member-owned exception', async () => {
  const api = fakeSessionsApi(round2());
  const q1 = exceptionFor('Q1');
  await expect(api.sign('G1', w(7, 'e1'), 2, [q1, q1])).rejects.toMatchObject({ status: 422 });
  await expect(api.sign('G1', w(7, 'e2'), 2, [exceptionFor('Q2')])).rejects.toMatchObject({
    status: 422,
  });
  await expect(api.sign('G1', w(7, 'e3'), 2, [exceptionFor('Q1', 'nobody')])).rejects.toMatchObject(
    {
      status: 422,
    },
  );
  await expect(api.sign('G1', w(7, 'e4'), 1, [])).rejects.toMatchObject({ status: 409 });
  const signed = await api.sign('G1', w(7, 'e5'), 2, [q1]);
  expect(signed.feedback.signatures).toHaveLength(1);
  await expect(api.sign('G1', w(8, 'e6'), 2, [q1])).rejects.toMatchObject({
    status: 409,
    detail: 'You already signed revision 2.',
  });
  // A human owner does not sign (SIGNERS = {"reviewer"}), nor does an agent reviewer.
  const owner = fakeSessionsApi(round2({ role: 'owner' }));
  await expect(owner.sign('G1', w(7, 'o'), 2, [q1])).rejects.toMatchObject({ status: 403 });
  const agent = fakeSessionsApi(museum({ actor: { id: 'bot', kind: 'agent' } }));
  await expect(agent.sign('G1', w(3, 'x'), 1, [])).rejects.toMatchObject({ status: 403 });
});

test('readiness applies earlier exceptions, but a second signer must approve each again', async () => {
  const api = fakeSessionsApi(round2());
  await api.sign('G1', w(7, 'a'), 2, [exceptionFor('Q1')]);
  const view = await api.readiness('G1', 2);
  expect(view).toMatchObject({ ready: true, blockers: [], counts: { excepted: 1 } });
  // The second reviewer, seeing "ready", still has to cover Q1 with an exception of their own.
  const now = api.sessions.get('G1');
  if (!now) throw new Error('no session');
  api.sessions.set('G1', { ...now, actor: { id: 'cleo', kind: 'human' } });
  await expect(api.sign('G1', w(now.version, 'y'), 2, [])).rejects.toMatchObject({ status: 422 });
  const second = await api.sign('G1', w(now.version, 'x'), 2, [exceptionFor('Q1')]);
  expect(second.feedback.signatures.map((g) => g.actor.id)).toEqual(['editor', 'cleo']);
});

test('a change answer blocks signing like discuss and defer', async () => {
  const api = fakeSessionsApi(museum({ members: MEMBERS }));
  await api.feedback('G1', w(3, 'c'), {
    action: 'add',
    item_id: 'Q1',
    revision: 1,
    choice: 'change',
  });
  await api.feedback('G1', w(4, 'a'), {
    action: 'add',
    item_id: 'Q2',
    revision: 1,
    choice: 'accept',
  });
  const ready = await api.readiness('G1', 1);
  expect(ready.blockers.map((b) => [b.item_id, b.kind])).toEqual([['Q1', 'open']]);
});

test('a signed revision takes comments but no more decisions', async () => {
  const api = fakeSessionsApi(round2());
  const signed = await api.sign('G1', w(7, 's'), 2, [exceptionFor('Q1')]);
  await expect(
    api.feedback('G1', w(signed.version, 'd'), {
      action: 'add',
      item_id: 'Q2',
      revision: 2,
      choice: 'defer',
    }),
  ).rejects.toMatchObject({ status: 409 });
  const commented = await api.feedback('G1', w(signed.version, 'c'), {
    action: 'add',
    item_id: 'Q2',
    revision: 2,
    comment: 'Still fine.',
  });
  expect(commented.version).toBe(signed.version + 1);
});

test('roles: readers cannot respond, reviewers cannot change, only the owner reopens or packages', async () => {
  const reader = fakeSessionsApi(museum({ role: 'reader' }));
  await expect(
    reader.feedback('G1', w(3, 'r'), { action: 'add', item_id: 'Q1', revision: 1, comment: 'Hi' }),
  ).rejects.toMatchObject({ status: 403 });
  const reviewer = fakeSessionsApi(museum());
  await expect(
    reviewer.change('G1', w(3, 'v'), { action: 'revise', data: {} }),
  ).rejects.toMatchObject({ status: 403 });
  await expect(reviewer.exportPackage('G1')).rejects.toMatchObject({ status: 403 });
  const editor = fakeSessionsApi(museum({ role: 'editor', state: 'archived' }));
  await expect(
    editor.change('G1', w(3, 'o'), { action: 'reopen', data: {} }),
  ).rejects.toMatchObject({ status: 403 });
  const owner = fakeSessionsApi(museum({ role: 'owner', state: 'archived' }));
  expect((await owner.change('G1', w(3, 'o'), { action: 'reopen', data: {} })).state).toBe('draft');
  expect(JSON.parse(await owner.exportPackage('G1'))).toMatchObject({ schema_version: 3 });
});

test('a record of a published revision reads whole, and quality gaps block signing', async () => {
  const api = fakeSessionsApi(
    museum({
      content: { title: 'B', cards: [], references: [], items: [item('i1', 'One')] },
      report: {
        items: {
          i1: {
            score: 80,
            criteria: [],
            missing: ['status'],
            parent: null,
            totals: { items: 1, minutes: 0, tokens: 0 },
          },
        },
        totals: { items: 1, minutes: 0, tokens: 0 },
        milestones: {},
        diagnostics: [],
      },
    }),
  );
  expect((await api.record('G1', 'i1', 1)).record).toMatchObject({ id: 'i1', title: 'One' });
  await expect(api.record('G1', 'nope', 1)).rejects.toMatchObject({ status: 404 });
  const ready = await api.readiness('G1', 1);
  expect(ready.blockers).toEqual([
    { item_id: 'i1', kind: 'quality', reason: 'i1 is missing quality evidence: status.' },
  ]);
  expect(ready.counts.open).toBe(1);
  await expect(api.sign('G1', w(3, 's'), 1, [])).rejects.toMatchObject({ status: 422 });
});

test('backlog changes: tasks toggle in place, links move a child, unknown actions are refused', async () => {
  const session = museum({
    state: 'draft',
    role: 'owner',
    content: {
      title: 'B',
      cards: [],
      references: [],
      items: [
        item('p', 'Parent', { children: ['c'] }),
        item('q', 'Other'),
        item('c', 'Child', { body: '- [ ] one\n```\n- [ ] code\n```\n1. [x] two' }),
        item('z', 'Old', { archived: true, children: ['y'] }),
        item('y', 'Kept'),
      ],
    },
  });
  const api = fakeSessionsApi(session);
  let s = await api.change('G1', w(3, '1'), { action: 'toggle_task', data: { id: 'c', index: 1 } });
  expect(s.content.items[2]?.body).toBe('- [ ] one\n```\n- [ ] code\n```\n1. [ ] two');
  await expect(
    api.change('G1', w(4, '2'), { action: 'toggle_task', data: { id: 'c', index: 2 } }),
  ).rejects.toMatchObject({ status: 422, detail: 'Unknown task index' });
  s = await api.change('G1', w(4, '3'), {
    action: 'link',
    data: { id: 'q', relation: 'children', target: 'c' },
  });
  expect(s.content.items.map((i) => i.children)).toEqual([[], ['c'], [], ['y'], []]);
  await expect(
    api.change('G1', w(5, '4'), {
      action: 'link',
      data: { id: 'q', relation: 'children', target: 'c' },
    }),
  ).rejects.toMatchObject({ detail: 'Already linked' });
  await expect(
    api.change('G1', w(5, '5'), {
      action: 'link',
      data: { id: 'q', relation: 'children', target: 'y' },
    }),
  ).rejects.toMatchObject({ detail: 'Restore the previous parent first' });
  await expect(
    api.change('G1', w(5, '6'), { action: 'reorder_items', data: {} }),
  ).rejects.toMatchObject({ status: 422 });
  s = await api.change('G1', w(5, '7'), { action: 'add_item', data: {} });
  expect(s.content.items[5]?.title).toBe('Untitled');
  s = await api.change('G1', w(6, '8'), { action: 'member', data: { id: 'x', role: 'reader' } });
  expect(s.version).toBe(7);
});

test('a forced failure hits the next call, or only the named method', async () => {
  const api = fakeSessionsApi();
  api.failNext(new Error('any'));
  await expect(api.list(0)).rejects.toThrow('any');
  api.failNext(new Error('only reads'), 'read');
  await expect(api.list(0)).resolves.toBeDefined();
  await expect(api.read('G1')).rejects.toThrow('only reads');
  api.bump('G1');
  expect((await api.read('G1')).version).toBe(4);
  api.republish('G1', { ...museum().content, title: 'Changed' });
  expect(await api.read('G1')).toMatchObject({ version: 5, revision: 2, state: 'published' });
});

test('a package round-trips content and shared feedback, never private notes', async () => {
  const api = fakeSessionsApi(museum({ role: 'owner' }));
  await api.feedback('G1', w(3, 'n'), {
    action: 'add',
    item_id: 'Q1',
    revision: 1,
    comment: 'Mine alone.',
    private: true,
  });
  const pack = await api.exportPackage('G1');
  expect(JSON.parse(pack)).toMatchObject({
    schema_version: 3,
    title: 'Visitor guide',
    state: 'published',
  });
  expect(pack).not.toContain('Mine alone.');
  await expect(api.importPackage(pack, 'k')).rejects.toMatchObject({ status: 409 });
  await expect(api.importPackage('{}', 'k')).rejects.toMatchObject({ status: 422 });
  const fresh = fakeSessionsApi();
  fresh.sessions.clear();
  const copy = await fresh.importPackage(pack, 'k');
  expect(copy).toMatchObject({ id: 'G1', state: 'published', role: 'owner', revision: 1 });
  expect(copy.content).toEqual(api.sessions.get('G1')?.content);
  const json = await api.exportRevision('G1', 'json', 1);
  expect(json.mediaType).toBe('application/json');
});

test('a toggle naming a different line than the index resolves to is refused', async () => {
  const api = fakeSessionsApi(
    museum({
      state: 'draft',
      role: 'editor',
      content: {
        title: 'B',
        cards: [],
        references: [],
        items: [item('c', 'C', { body: '- [ ] a\n- [ ] b' })],
      },
    }),
  );
  await expect(
    api.change('G1', w(3, 't'), {
      action: 'toggle_task',
      data: { id: 'c', index: 1, line: '- [ ] a' },
    }),
  ).rejects.toMatchObject({
    status: 422,
    detail: 'Task line does not match: refresh and toggle again',
  });
  const s = await api.change('G1', w(3, 'u'), {
    action: 'toggle_task',
    data: { id: 'c', index: 1, line: '- [ ] b' },
  });
  expect(s.content.items[0]?.body).toBe('- [ ] a\n- [x] b');
});

test('a note-only write is checked against notes_seq, not the version, and bumps nothing', async () => {
  const api = fakeSessionsApi();
  const added = await api.feedback('G1', w(3, 'a'), {
    action: 'add',
    item_id: 'Q1',
    revision: 1,
    comment: 'Mine.',
    private: true,
  });
  expect(added.version).toBe(3);
  const edit = {
    action: 'edit',
    item_id: 'Q1',
    revision: 1,
    comment_id: 'P1',
    comment: 'Still mine.',
  } as const;
  await expect(api.feedback('G1', w(3, 'b'), edit)).rejects.toMatchObject({ status: 422 });
  await expect(api.feedback('G1', w(3, 'c'), { ...edit, notes_seq: 0 })).rejects.toMatchObject({
    status: 409,
    detail: 'Your private notes changed: refresh and try again',
  });
  // A stale session version does not matter to a note-only write.
  const edited = await api.feedback('G1', w(1, 'd'), { ...edit, notes_seq: 1 });
  expect(edited.version).toBe(3);
  expect(edited.feedback.events.filter((e) => e.private).map((e) => e.comment)).toEqual([
    'Mine.',
    'Still mine.',
  ]);
});

test('an impact lists at most 50 changes and counts the rest, as the server does', () => {
  const many = Array.from({ length: 53 }, (_, i) => ({
    record: 'Q1',
    field: `f${String(i).padStart(2, '0')}`,
    before: null,
    after: i,
    reason: 'changed',
    truncated: false,
  }));
  const listed = capped(many);
  expect(listed.changes).toEqual(many.slice(0, 50));
  expect(listed.changes_omitted).toBe(3);
  expect(capped(many.slice(0, 50))).toEqual({ changes: many.slice(0, 50), changes_omitted: 0 });
});
