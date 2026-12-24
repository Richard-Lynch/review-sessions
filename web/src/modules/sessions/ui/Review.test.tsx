import { fireEvent, render, screen, within } from '@testing-library/react';
import { expect, test, vi } from 'vitest';

import { NetworkError } from '../../../common/errors.ts';
import type { FeedbackInput, Session } from '../domain/schemas.ts';
import { Refusal } from '../ports/SessionsApi.ts';
import { fakeSessionsApi } from '../test/fakeSessionsApi.ts';
import { content, event, museum, museumRound2, ROUTE_R1, ROUTE_R2 } from '../test/museum.ts';
import type { Drafts } from './drafts.ts';
import { DraftsContext } from './drafts.ts';
import { Harness } from './Harness.tsx';
import { Review } from './Review.tsx';
import { user } from '../test/user.ts';

function show(session: Session = museum()) {
  const api = fakeSessionsApi(session);
  render(<Harness api={api} initial={session} View={Review} />);
  const card = (id: string) => screen.getByRole('complementary', { name: `Feedback on ${id}` });
  return { api, card };
}

const sentFeedback = (api: ReturnType<typeof show>['api']) =>
  api.calls.filter((c) => c.method === 'feedback').map((c) => c.args[2]);

test('choosing a response saves the draft comment and quote with it, once', async () => {
  const { api, card } = show();
  const q1 = card('Q1');
  await user().type(within(q1).getByLabelText('Comment on Q1'), 'Avoid the stairs.');
  await user().type(within(q1).getByLabelText(/Quote from Q1/), 'Take the stairs');
  await user().tab();
  expect(within(q1).getByText(/Quoting characters 0–15/)).toBeInTheDocument();
  await user().click(within(q1).getByRole('button', { name: 'change' }));
  expect(await screen.findByText('Saved change for Q1')).toBeInTheDocument();
  const input: FeedbackInput = {
    action: 'add',
    item_id: 'Q1',
    revision: 1,
    choice: 'change',
    comment: 'Avoid the stairs.',
    anchor: { field: 'body', start: 0, end: 15, quote: 'Take the stairs' },
  };
  expect(sentFeedback(api)).toEqual([input]);
  expect(within(q1).getByLabelText('Comment on Q1')).toHaveValue('');
  expect(within(q1).getByRole('button', { name: 'change' })).toHaveAttribute(
    'aria-pressed',
    'true',
  );
  expect(within(q1).getByText('Avoid the stairs.')).toBeInTheDocument();
});

test('on conflict the draft stays, and the retry is a new attempt', async () => {
  const { api, card } = show();
  const q1 = card('Q1');
  api.failNext(new Refusal(409, 'The session changed', 'Reload and compare.'), 'feedback');
  await user().type(within(q1).getByLabelText('Comment on Q1'), 'Keep me');
  await user().click(within(q1).getByRole('button', { name: 'accept' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Your input is kept below');
  expect(within(q1).getByLabelText('Comment on Q1')).toHaveValue('Keep me');
  await user().click(within(q1).getByRole('button', { name: 'accept' }));
  expect(await screen.findByText('Saved accept for Q1')).toBeInTheDocument();
  const keys = api.calls
    .filter((c) => c.method === 'feedback')
    .map((c) => JSON.stringify(c.args[1]));
  expect(new Set(keys).size).toBe(2);
});

test('a write that happened but whose answer was lost is applied once, even after a reload', async () => {
  const { api, card } = show();
  const q1 = card('Q1');
  await user().type(within(q1).getByLabelText('Comment on Q1'), 'Only once');
  api.loseNext('feedback');
  await user().click(within(q1).getByRole('button', { name: 'change' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('a retry is applied once');
  expect(within(q1).getByLabelText('Comment on Q1')).toHaveValue('Only once');
  // The reload shows the write landed: the version moved on, but the draft is still there.
  const before = screen.getByTestId('version').textContent;
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  await vi.waitFor(() => {
    expect(screen.getByTestId('version').textContent).not.toBe(before);
  });
  await user().click(within(q1).getByRole('button', { name: 'change' }));
  await screen.findByText('Saved change for Q1');
  // The retry repeats the first request exactly (version and key), so it is recorded once.
  const writes = api.calls.filter((c) => c.method === 'feedback').map((c) => c.args[1]);
  expect(writes).toHaveLength(2);
  expect(writes[1]).toEqual(writes[0]);
  const stored = [...api.sessions.values()][0];
  expect(stored?.feedback.events.filter((e) => e.comment === 'Only once')).toHaveLength(1);
});

test('a network failure keeps the retry key, so the retry is applied once', async () => {
  const { api, card } = show();
  const q2 = card('Q2');
  api.failNext(new NetworkError('/api', new Error('offline')), 'feedback');
  await user().click(within(q2).getByRole('button', { name: 'accept' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('a retry is applied once');
  await user().click(within(q2).getByRole('button', { name: 'accept' }));
  await screen.findByText('Saved accept for Q2');
  const writes = api.calls.filter((c) => c.method === 'feedback').map((c) => c.args[1]);
  expect(writes[0]).toEqual(writes[1]);
});

test('a private note can be posted alone and later shared as a copy', async () => {
  const { api, card } = show();
  const q2 = card('Q2');
  await user().type(within(q2).getByLabelText('Comment on Q2'), 'Check the board myself');
  await user().click(within(q2).getByLabelText(/Private note/));
  await user().click(within(q2).getByRole('button', { name: 'Post comment' }));
  await screen.findByText('Comment posted');
  const thread = within(q2).getByRole('list', { name: 'Comments on Q2' });
  expect(thread).toHaveTextContent('Private note');
  await user().click(within(thread).getByRole('button', { name: 'Share a copy' }));
  await screen.findByText('Shared copy posted');
  // The note is frozen once shared: its controls go, and the shared copy takes edits.
  const note = within(thread)
    .getAllByRole('listitem')
    .find((li) => li.textContent.includes('Private note'));
  if (!note) throw new Error('no note');
  expect(note).toHaveTextContent('edit the shared copy instead');
  expect(within(note).queryByRole('button', { name: 'Edit' })).toBeNull();
  expect(within(note).queryByRole('button', { name: 'Share a copy' })).toBeNull();
  const share = sentFeedback(api).at(-1);
  expect(share).toEqual({
    action: 'share',
    item_id: 'Q2',
    revision: 1,
    comment_id: 'P1',
    notes_seq: 1,
  });
});

test('a private note can be edited and archived, and stays private', async () => {
  const session = museum({
    feedback: {
      events: [event(1, { item_id: 'Q2', comment: 'Mine alone', private: true })],
      impacts: [],
      signatures: [],
      blockers: [],
    },
  });
  const { api, card } = show(session);
  const thread = within(card('Q2')).getByRole('list', { name: 'Comments on Q2' });
  await user().click(within(thread).getByRole('button', { name: 'Edit' }));
  const box = within(thread).getByLabelText('Edit comment');
  await user().clear(box);
  await user().type(box, 'Still mine');
  await user().click(within(thread).getByRole('button', { name: 'Save edit' }));
  await screen.findByText('Comment edited');
  expect(thread).toHaveTextContent('Private note');
  expect(thread).toHaveTextContent('Still mine');
  await user().click(within(thread).getByRole('button', { name: 'Archive' }));
  await screen.findByText('Comment archived');
  const sent = sentFeedback(api);
  expect(sent).toEqual([
    // Each names the note stream as read: one event, then two after the edit.
    {
      action: 'edit',
      item_id: 'Q2',
      revision: 1,
      comment_id: 'P1',
      comment: 'Still mine',
      notes_seq: 1,
    },
    { action: 'archive', item_id: 'Q2', revision: 1, comment_id: 'P1', notes_seq: 2 },
  ]);
});

test('a quote made by selection survives tabbing through the quote field', async () => {
  const { api, card } = show();
  const body = screen.getAllByText(ROUTE_R1)[0];
  if (!body?.firstChild) throw new Error('no card body');
  const range = document.createRange();
  range.setStart(body.firstChild, 9);
  range.setEnd(body.firstChild, 15);
  window.getSelection()?.removeAllRanges();
  window.getSelection()?.addRange(range);
  fireEvent(document, new Event('selectionchange'));
  const q1 = card('Q1');
  await user().click(within(q1).getByLabelText('Comment on Q1'));
  await user().type(within(q1).getByLabelText('Comment on Q1'), 'Why stairs?');
  await user().tab();
  await user().tab();
  expect(within(q1).getByLabelText(/Quote from Q1/)).toHaveValue('stairs');
  await user().click(within(q1).getByRole('button', { name: 'Post comment' }));
  await screen.findByText('Comment posted');
  expect(sentFeedback(api).at(-1)).toMatchObject({
    anchor: { field: 'body', start: 9, end: 15, quote: 'stairs' },
  });
});

test('the current answer names who gave it; “your answer” is only yours', () => {
  const session = museum({
    feedback: {
      events: [event(1, { item_id: 'Q2', choice: 'accept', actor: { id: 'cleo', kind: 'human' } })],
      impacts: [
        {
          item_id: 'Q2',
          status: 'current',
          choice: 'accept',
          baseline: 1,
          changes: [],
          changes_omitted: 0,
        },
      ],
      signatures: [],
      blockers: [],
    },
  });
  const { card } = show(session);
  expect(card('Q2')).toHaveTextContent('Current answer (by cleo): accept');
});

test('a clipped change can be compared in full from both revisions', async () => {
  const session = museumRound2();
  const [q1] = session.feedback.impacts;
  if (q1?.changes[0]) q1.changes[0].truncated = true;
  const { api } = show(session);
  const read = api.record.bind(api);
  api.record = async (id, recordId, n) => {
    const found = await read(id, recordId, n);
    return { ...found, record: { ...found.record, body: n === 1 ? ROUTE_R1 : ROUTE_R2 } };
  };
  await user().click(screen.getByRole('button', { name: 'Compare the full body' }));
  const full = await screen.findByRole('group', { name: 'Full body of Q1' });
  expect(full).toHaveTextContent(`Before (R1): ${ROUTE_R1}`);
  expect(full).toHaveTextContent(`Now (R2): ${ROUTE_R2}`);
  expect(api.calls.filter((c) => c.method === 'record').map((c) => c.args.slice(1))).toEqual([
    ['Q1', 1],
    ['Q1', 2],
  ]);

  // A newer revision arrives: the comparison of the old pair is dropped, never shown as current.
  api.republish('G1', content('Use the lift by the café.'));
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  await vi.waitFor(() => {
    expect(screen.queryByText(`Now (R2): ${ROUTE_R2}`)).toBeNull();
  });
});

test('own comments can be edited, cancelled and archived; the original stays', async () => {
  const session = museum({
    feedback: {
      events: [
        event(1, { comment: 'First thought' }),
        event(2, { item_id: 'Q2', comment: 'Theirs', actor: { id: 'curator', kind: 'human' } }),
      ],
      impacts: [],
      signatures: [],
      blockers: [],
    },
  });
  const { api, card } = show(session);
  const thread = within(card('Q1')).getByRole('list', { name: 'Comments on Q1' });
  await user().click(within(thread).getByRole('button', { name: 'Edit' }));
  await user().click(within(thread).getByRole('button', { name: 'Cancel' }));
  await user().click(within(thread).getByRole('button', { name: 'Edit' }));
  const box = within(thread).getByLabelText('Edit comment');
  await user().clear(box);
  expect(within(thread).getByRole('button', { name: 'Save edit' })).toBeDisabled();
  await user().type(box, 'Second thought');
  await user().click(within(thread).getByRole('button', { name: 'Save edit' }));
  await screen.findByText('Comment edited');
  expect(within(thread).getByText('Second thought')).toBeInTheDocument();
  expect(thread).toHaveTextContent('edited 1×');
  await user().click(within(thread).getByRole('button', { name: 'Archive' }));
  await screen.findByText('Comment archived');
  expect(thread).toHaveTextContent('editor archived a comment from R1');
  expect(sentFeedback(api)).toMatchObject([{ action: 'edit' }, { action: 'archive' }]);
  // Someone else's comment has no actions for this reader.
  const theirs = within(card('Q2')).getByRole('list', { name: 'Comments on Q2' });
  expect(within(theirs).queryByRole('button')).toBeNull();
});

test('a changed card shows its exact before and after, and the earlier answer', () => {
  const { card } = show(museumRound2());
  const changed = screen.getByRole('group', { name: 'What changed in Q1' });
  expect(changed).toHaveTextContent(`Before: ${ROUTE_R1}`);
  expect(changed).toHaveTextContent(`Now: ${ROUTE_R2}`);
  expect(card('Q1')).toHaveTextContent('Earlier answer (R1, by you): change');
  expect(card('Q2')).toHaveTextContent('Your answer: accept');
  expect(within(card('Q1')).getByText(/has changed since/)).toBeInTheDocument();
});

test('filters, their totals, the graph selection and the rows agree, with a reset', async () => {
  show(museumRound2());
  const counts = () =>
    screen
      .getAllByRole('button', { pressed: false })
      .concat(screen.getAllByRole('button', { pressed: true }));
  expect(counts().map((b) => b.textContent)).toEqual(
    expect.arrayContaining(['All (2)', 'Unresolved (1)', 'Changed (1)', 'Answered (1)']),
  );
  await user().click(screen.getByRole('button', { name: 'Changed (1)' }));
  expect(screen.getByText('Showing 1 of 2 cards.')).toBeInTheDocument();
  expect(
    screen.getByRole('complementary', { name: 'Feedback on Q2', hidden: true }),
  ).not.toBeVisible();
  await user().click(screen.getByRole('button', { name: 'Reset filters' }));
  expect(screen.getByText('Showing 2 of 2 cards.')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Reset filters' })).toBeDisabled();

  const nodes = screen.getByRole('list', { name: 'Card dependencies: nodes' });
  await user().click(within(nodes).getByRole('button', { name: /Where should visitors/ }));
  expect(screen.getByText('Showing 2 of 2 cards near Q2.')).toBeInTheDocument();
  expect(screen.getByRole('list', { name: 'Card dependencies: relationships' })).toHaveTextContent(
    'Where should visitors check opening hours? depends on How should the guide direct visitors to the gallery?',
  );
  await user().type(screen.getByRole('searchbox', { name: 'Find a card' }), 'hours');
  expect(screen.getByText('Showing 1 of 2 cards near Q2.')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'All (1)' })).toBeInTheDocument();
});

test('selecting text in a card quotes it from the source', async () => {
  const { card } = show();
  const body = screen.getAllByText(ROUTE_R1)[0];
  if (!body?.firstChild) throw new Error('no card body');
  const range = document.createRange();
  range.setStart(body.firstChild, 9);
  range.setEnd(body.firstChild, 15);
  const selection = window.getSelection();
  selection?.removeAllRanges();
  selection?.addRange(range);
  fireEvent(document, new Event('selectionchange'));
  expect(within(card('Q1')).getByLabelText(/Quote from Q1/)).toHaveValue('stairs');
  await user().click(within(card('Q1')).getByRole('button', { name: 'Remove quote' }));
  expect(within(card('Q1')).getByLabelText(/Quote from Q1/)).toHaveValue('');
  // A collapsed selection, or one outside the card, quotes nothing.
  selection?.removeAllRanges();
  fireEvent(document, new Event('selectionchange'));
  const outside = document.createRange();
  outside.selectNodeContents(screen.getByText(/questions answered/));
  selection?.addRange(outside);
  fireEvent(document, new Event('selectionchange'));
  expect(within(card('Q1')).getByLabelText(/Quote from Q1/)).toHaveValue('');
});

test('a typed quote that is not in the card says so', async () => {
  const { card } = show();
  await user().type(within(card('Q1')).getByLabelText(/Quote from Q1/), 'the escalator');
  await user().tab();
  expect(within(card('Q1')).getByText(/Not found in the text yet/)).toBeInTheDocument();
});

test('a post with a typed quote that is not found is refused, and the quote is kept', async () => {
  const { api, card } = show();
  const q1 = card('Q1');
  await user().type(within(q1).getByLabelText('Comment on Q1'), 'About the escalator.');
  const quote = within(q1).getByLabelText(/Quote from Q1/);
  await user().type(quote, 'the escalator');
  await user().click(within(q1).getByRole('button', { name: 'Post comment' }));
  await user().click(within(q1).getByRole('button', { name: 'accept' }));
  expect(sentFeedback(api)).toEqual([]);
  expect(quote).toHaveAttribute('aria-invalid', 'true');
  expect(quote).toHaveAccessibleDescription(
    'This quote is not in the text, so nothing was sent. Fix the wording or clear the quote.',
  );
  expect(quote).toHaveValue('the escalator');
  expect(within(q1).getByLabelText('Comment on Q1')).toHaveValue('About the escalator.');
  // Clearing the quote lets the comment go, without one.
  await user().clear(quote);
  await user().click(within(q1).getByRole('button', { name: 'Post comment' }));
  expect(await screen.findByText('Comment posted')).toBeInTheDocument();
  expect(sentFeedback(api)).toEqual([
    { action: 'add', item_id: 'Q1', revision: 1, comment: 'About the escalator.' },
  ]);
});

test('an answer with a quote but no comment sends no quote, so the quote is kept', async () => {
  const { api, card } = show();
  const q1 = card('Q1');
  await user().type(within(q1).getByLabelText(/Quote from Q1/), 'Take the stairs');
  await user().tab();
  await user().click(within(q1).getByRole('button', { name: 'accept' }));
  expect(await screen.findByText('Saved accept for Q1')).toBeInTheDocument();
  expect(sentFeedback(api)).toEqual([
    { action: 'add', item_id: 'Q1', revision: 1, choice: 'accept' },
  ]);
  expect(within(q1).getByLabelText(/Quote from Q1/)).toHaveValue('Take the stairs');
});

test('a reader sees cards and references but no response controls', () => {
  show(museum({ role: 'reader' }));
  expect(screen.queryByRole('button', { name: 'accept' })).toBeNull();
  expect(screen.getByText('E1 · Guide draft v1')).toBeInTheDocument();
  expect(screen.getByText(/Lead with walking directions/)).toBeInTheDocument();
  expect(screen.getAllByText(/Alternative:/)).toHaveLength(1);
  expect(screen.getByText('Depends on Q1')).toBeInTheDocument();
});

test('a text-only proposal loads without cards or graph', () => {
  show(museum({ content: { title: 'Note', cards: [], items: [], references: [] } }));
  // It points only at what the other tabs show: Handover never shows the proposal's text.
  expect(screen.getByText(/This proposal has no review cards/)).toHaveTextContent(
    'This proposal has no review cards. Its items, and feedback on each, are in Backlog; Handover has readiness, signing and the exports.',
  );
  expect(screen.queryByRole('figure')).toBeNull();
});

test('a section card takes comments but no choice, and stays out of the counts', () => {
  const session = museum();
  const first = session.content.cards[0];
  if (first) first.kind = 'section';
  show(session);
  expect(screen.getByRole('complementary', { name: 'Feedback on Q1' })).not.toHaveTextContent(
    'Answer Q1',
  );
  expect(screen.getByText('For reference: no decision')).toBeInTheDocument();
  expect(screen.getByText(/0 of 1 questions answered/)).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Unresolved (1)' })).toBeInTheDocument();
});

test('structured, clipped and imported changes read plainly', () => {
  const session = museumRound2();
  const [q1] = session.feedback.impacts;
  if (q1) {
    q1.baseline = null;
    q1.changes = [
      {
        record: 'Q1',
        field: 'evidence',
        before: ['E1'],
        after: ['E1', 'E3'],
        reason: 'New plan',
        truncated: true,
      },
    ];
  }
  session.feedback.events = [event(1, { comment: 'From the package', imported: true })];
  show(session);
  const changed = screen.getByRole('group', { name: 'What changed in Q1' });
  expect(changed).toHaveTextContent('What changed since R0');
  expect(changed).toHaveTextContent('Before: ["E1"]');
  // With no baseline revision there is nothing to compare the clipped value against.
  expect(within(changed).queryByRole('button')).toBeNull();
  expect(screen.getByRole('list', { name: 'Comments on Q1' })).toHaveTextContent('· imported');
});

test('a repeated quote anchors the occurrence that was selected', () => {
  const session = museum();
  const first = session.content.cards[0];
  if (first) first.body = 'Turn left. Then turn left again.';
  const { card } = show(session);
  const body = screen.getByText('Turn left. Then turn left again.');
  const text = body.firstChild;
  if (!text) throw new Error('no text');
  const range = document.createRange();
  range.setStart(text, 21);
  range.setEnd(text, 25);
  window.getSelection()?.removeAllRanges();
  window.getSelection()?.addRange(range);
  fireEvent(document, new Event('selectionchange'));
  expect(within(card('Q1')).getByText(/Quoting characters 21–25/)).toBeInTheDocument();
});

test('a selection across a wrapped line quotes the source range it shows', () => {
  const session = museum();
  const first = session.content.cards[0];
  if (first) first.body = 'first line\nsecond line';
  const { card } = show(session);
  const body = screen.getByText('first line second line');
  const text = body.firstChild;
  if (!text) throw new Error('no text');
  const range = document.createRange();
  range.setStart(text, 6);
  range.setEnd(text, 17);
  window.getSelection()?.removeAllRanges();
  window.getSelection()?.addRange(range);
  fireEvent(document, new Event('selectionchange'));
  expect(within(card('Q1')).getByText(/Quoting characters 6–17/)).toBeInTheDocument();
});

test('a selection with nothing from the source says it could not be quoted', () => {
  const session = museum();
  const first = session.content.cards[0];
  if (first) first.body = '- [ ] Ask the desk';
  const { card } = show(session);
  const label = screen
    .getAllByRole('checkbox')
    .map((box) => box.closest('label'))
    .find((l) => l?.textContent === ' Ask the desk');
  if (!label) throw new Error('no task label');
  // The space the renderer puts between the checkbox and its label is not in the source.
  const space = [...label.childNodes].find((n) => n.textContent === ' ');
  if (!space) throw new Error('no space');
  const range = document.createRange();
  range.setStart(space, 0);
  range.setEnd(space, 1);
  window.getSelection()?.removeAllRanges();
  window.getSelection()?.addRange(range);
  fireEvent(document, new Event('selectionchange'));
  expect(within(card('Q1')).getByRole('status')).toHaveTextContent(
    'That selection could not be quoted. Type the words to quote instead.',
  );
});

test('a refused edit keeps the edit box open', async () => {
  const session = museum({
    feedback: {
      events: [event(1, { comment: 'First' })],
      impacts: [],
      signatures: [],
      blockers: [],
    },
  });
  const { api, card } = show(session);
  const thread = within(card('Q1')).getByRole('list', { name: 'Comments on Q1' });
  await user().click(within(thread).getByRole('button', { name: 'Edit' }));
  api.failNext(new Refusal(422, 'Too long', 'Shorten it.'), 'feedback');
  await user().click(within(thread).getByRole('button', { name: 'Save edit' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Too long');
  expect(within(thread).getByLabelText('Edit comment')).toHaveValue('First');
});

test('a double click sends one request', async () => {
  const { api, card } = show();
  const accept = within(card('Q2')).getByRole('button', { name: 'accept' });
  fireEvent.click(accept);
  fireEvent.click(accept);
  await screen.findByText('Saved accept for Q2');
  expect(api.calls.filter((c) => c.method === 'feedback')).toHaveLength(1);
});

test('a large proposal keeps labels whole in the lists, scrolls the picture and tabs in order', async () => {
  const session = museum();
  session.content.cards = Array.from({ length: 40 }, (_, i) => ({
    id: `Q${String(i + 1)}`,
    title: `Question ${String(i + 1)} about a long gallery route that needs a careful label`,
    kind: 'question' as const,
    body: `Body ${String(i + 1)}`,
    recommendation: '',
    alternatives: [],
    evidence: [],
    depends_on: i ? [`Q${String(i)}`] : [],
  }));
  show(session);
  const nodes = screen.getByRole('list', { name: 'Card dependencies: nodes' });
  const buttons = within(nodes).getAllByRole('button');
  expect(buttons).toHaveLength(40);
  // The picture abbreviates; the list keeps every label whole.
  expect(buttons[39]).toHaveTextContent(
    'Question 40 about a long gallery route that needs a careful label',
  );
  expect(
    screen.getByRole('list', { name: 'Card dependencies: relationships' }).children,
  ).toHaveLength(39);
  const figure = screen.getByRole('figure');
  expect(figure.querySelector('.scroll svg')).not.toBeNull();
  buttons[0]?.focus();
  await user().tab();
  expect(buttons[1]).toHaveFocus();
  expect(screen.getByText('0 of 40 questions answered')).toBeInTheDocument();
});

test('a proxy failure (5xx) keeps the retry key, like a network failure', async () => {
  const { api, card } = show();
  api.failNext(new Refusal(502, 'Bad gateway', 'Try again.'), 'feedback');
  await user().click(within(card('Q2')).getByRole('button', { name: 'accept' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('a retry is applied once');
  await user().click(within(card('Q2')).getByRole('button', { name: 'accept' }));
  await screen.findByText('Saved accept for Q2');
  const writes = api.calls.filter((c) => c.method === 'feedback').map((c) => c.args[1]);
  expect(writes[0]).toEqual(writes[1]);
});

test('an editor comments but is not offered a decision, and says why', () => {
  const { card } = show(museum({ role: 'editor' }));
  expect(within(card('Q1')).queryByRole('button', { name: 'accept' })).toBeNull();
  expect(card('Q1')).toHaveTextContent('Only a reviewer or the owner records a decision here');
  expect(within(card('Q1')).getByLabelText('Comment on Q1')).toBeInTheDocument();
});

test('a signed revision offers comments but no decisions', () => {
  const session = museum({
    feedback: {
      events: [],
      impacts: [],
      blockers: [],
      signatures: [{ revision: 1, actor: { id: 'cleo', kind: 'human' }, at: 'now', digest: 'd' }],
    },
  });
  const { card } = show(session);
  expect(within(card('Q1')).queryByRole('button', { name: 'accept' })).toBeNull();
  expect(card('Q1')).toHaveTextContent('Revision 1 is signed, so its decisions are final');
  expect(within(card('Q1')).getByRole('button', { name: 'Post comment' })).toBeInTheDocument();
});

test('text typed while a comment is saving is kept as the next draft', async () => {
  const { api, card } = show();
  let release = (): void => undefined;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const real = api.feedback.bind(api);
  api.feedback = async (...args) => {
    await gate;
    return real(...args);
  };
  const field = within(card('Q2')).getByLabelText('Comment on Q2');
  await user().type(field, 'First');
  await user().click(within(card('Q2')).getByRole('button', { name: 'Post comment' }));
  await user().type(field, ' and a second thought');
  release();
  await screen.findByText('Comment posted');
  expect(field).toHaveValue('First and a second thought');
  // Unchanged text is cleared as before.
  await user().clear(field);
  await user().type(field, 'Third');
  await user().click(within(card('Q2')).getByRole('button', { name: 'Post comment' }));
  await vi.waitFor(() => {
    expect(field).toHaveValue('');
  });
});

test('the filter buttons toggle and combine, and All or reset clears them', async () => {
  const session = museum();
  session.feedback.impacts = [
    {
      item_id: 'Q1',
      status: 'current',
      choice: 'accept',
      baseline: 1,
      changes: [],
      changes_omitted: 0,
    },
  ];
  show(session);
  const press = (name: RegExp) => user().click(screen.getByRole('button', { name }));
  await press(/^Unresolved/);
  await press(/^Answered/);
  expect(screen.getByRole('button', { name: /^Unresolved/ })).toHaveAttribute(
    'aria-pressed',
    'true',
  );
  expect(screen.getByRole('button', { name: /^Answered/ })).toHaveAttribute('aria-pressed', 'true');
  expect(screen.getByRole('button', { name: /^All/ })).toHaveAttribute('aria-pressed', 'false');
  await press(/^Answered/);
  expect(screen.getByRole('button', { name: /^Answered/ })).toHaveAttribute(
    'aria-pressed',
    'false',
  );
  await press(/^All/);
  expect(screen.getByRole('button', { name: /^Unresolved/ })).toHaveAttribute(
    'aria-pressed',
    'false',
  );
  expect(screen.getByRole('button', { name: 'Reset filters' })).toBeDisabled();
});

test('text typed into an edit while it saves keeps the edit open with that text', async () => {
  const session = museum({
    feedback: {
      events: [event(1, { comment: 'First thought' })],
      impacts: [],
      signatures: [],
      blockers: [],
    },
  });
  const { api, card } = show(session);
  let release = (): void => undefined;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const real = api.feedback.bind(api);
  api.feedback = async (...args) => {
    await gate;
    return real(...args);
  };
  const thread = within(card('Q1')).getByRole('list', { name: 'Comments on Q1' });
  await user().click(within(thread).getByRole('button', { name: 'Edit' }));
  const box = within(thread).getByLabelText('Edit comment');
  await user().type(box, ', revised');
  await user().click(within(thread).getByRole('button', { name: 'Save edit' }));
  await user().type(box, ' again');
  release();
  await screen.findByText('Comment edited');
  expect(within(thread).getByLabelText('Edit comment')).toHaveValue('First thought, revised again');
  // Saving the unchanged text closes it as before.
  api.feedback = real;
  await user().click(within(thread).getByRole('button', { name: 'Save edit' }));
  await vi.waitFor(() => {
    expect(within(thread).queryByLabelText('Edit comment')).toBeNull();
  });
});

test('a selection made without a mouse (keyboard or touch) quotes it too', () => {
  const { card } = show();
  const body = screen.getAllByText(ROUTE_R1)[0];
  if (!body?.firstChild) throw new Error('no card body');
  const range = document.createRange();
  range.setStart(body.firstChild, 9);
  range.setEnd(body.firstChild, 15);
  window.getSelection()?.removeAllRanges();
  window.getSelection()?.addRange(range);
  // Shift+arrow or a long press changes the selection but sends no mouseup.
  fireEvent(document, new Event('selectionchange'));
  expect(within(card('Q1')).getByLabelText(/Quote from Q1/)).toHaveValue('stairs');
});

test('cards without a question show no empty progress bar', () => {
  const session = museum();
  session.content.cards = session.content.cards.map((c) => ({ ...c, kind: 'section' }));
  show(session);
  expect(screen.queryByRole('progressbar')).toBeNull();
  expect(screen.getByText(/No questions to answer/)).toBeInTheDocument();
});

test('a retry whose replay is older than a reload never moves the session backwards', async () => {
  const { api, card } = show();
  const q1 = card('Q1');
  api.loseNext('feedback');
  await user().click(within(q1).getByRole('button', { name: 'change' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('a retry is applied once');
  // Another client writes after the lost answer; the reload shows the newer session.
  const [id] = [...api.sessions.keys()];
  if (!id) throw new Error('no session');
  api.bump(id);
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  const newest = String(api.sessions.get(id)?.version);
  await vi.waitFor(() => {
    expect(screen.getByTestId('version')).toHaveTextContent(newest);
  });
  // The retry is replayed: the server answers with the snapshot it committed first, which is
  // older than what the page shows. The page keeps the newer one.
  await user().click(within(q1).getByRole('button', { name: 'change' }));
  await screen.findByText('Already saved earlier; nothing new was sent.');
  expect(screen.getByTestId('version')).toHaveTextContent(newest);
});

test('a private-note edit whose answer was lost is applied once after a reload', async () => {
  const session = museum({
    feedback: {
      events: [event(1, { item_id: 'Q2', comment: 'Mine alone', private: true })],
      impacts: [],
      signatures: [],
      blockers: [],
    },
  });
  const { api, card } = show(session);
  const thread = within(card('Q2')).getByRole('list', { name: 'Comments on Q2' });
  await user().click(within(thread).getByRole('button', { name: 'Edit' }));
  const box = within(thread).getByLabelText('Edit comment');
  await user().clear(box);
  await user().type(box, 'Still mine');
  api.loseNext('feedback');
  await user().click(within(thread).getByRole('button', { name: 'Save edit' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('a retry is applied once');
  // The edit landed, so the reload's note stream is one event longer while the box stays open.
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  await vi.waitFor(() => {
    expect(api.calls.filter((c) => c.method === 'read').length).toBeGreaterThan(0);
  });
  await user().click(within(thread).getByRole('button', { name: 'Save edit' }));
  await screen.findByText('Comment edited');
  // The same version and key as the first attempt (notes_seq is not part of a retry's identity).
  const stamps = api.calls.filter((c) => c.method === 'feedback').map((c) => c.args[1]);
  expect(stamps).toHaveLength(2);
  expect(stamps[1]).toEqual(stamps[0]);
  const edits = api
    .notes(session.id)
    .filter((e) => e.action === 'edit' && e.comment === 'Still mine');
  expect(edits).toHaveLength(1);
});

test('a stale answer is re-applied after a reload under its original key, so the kept copy settles', async () => {
  const { api, card } = show();
  const q2 = card('Q2');
  const [id] = [...api.sessions.keys()];
  if (!id) throw new Error('no session');
  api.bump(id); // someone else wrote since this page read the session
  await user().click(within(q2).getByRole('button', { name: 'accept' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Version conflict');
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  const newest = String(api.sessions.get(id)?.version);
  await vi.waitFor(() => {
    expect(screen.getByTestId('version')).toHaveTextContent(newest);
  });
  await user().click(within(q2).getByRole('button', { name: 'accept' }));
  await screen.findByText('Saved accept for Q2');
  const stamps = api.calls.filter((c) => c.method === 'feedback').map((c) => c.args[1]);
  expect(stamps).toHaveLength(2);
  const [first, second] = stamps;
  const key = (w: unknown) =>
    typeof w === 'object' && w !== null && 'retry_key' in w ? String(w.retry_key) : '';
  expect(key(first)).not.toBe('');
  expect(second).toEqual({ version: Number(newest), retry_key: key(first) });
});

test('a lost answer, then a private note on another card, then the kept answer again is one answer', async () => {
  const { api, card } = show();
  const q1 = card('Q1');
  await user().type(within(q1).getByLabelText('Comment on Q1'), 'Decided once');
  api.loseNext('feedback'); // committed, but the page never hears
  await user().click(within(q1).getByRole('button', { name: 'change' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('a retry is applied once');
  // A private note on Q2 succeeds in between.
  const q2 = card('Q2');
  await user().type(within(q2).getByLabelText('Comment on Q2'), 'Note to self');
  await user().click(within(q2).getByLabelText('Private note (only you see it)'));
  await user().click(within(q2).getByRole('button', { name: 'Post comment' }));
  await screen.findByText('Comment posted');
  // The kept Q1 draft, sent again: a replay of the first request, so one decision, one comment.
  expect(within(q1).getByLabelText('Comment on Q1')).toHaveValue('Decided once');
  await user().click(within(q1).getByRole('button', { name: 'change' }));
  await screen.findByText('Saved change for Q1');
  const stored = [...api.sessions.values()][0];
  expect(stored?.feedback.events.filter((e) => e.comment === 'Decided once')).toHaveLength(1);
  const q1Writes = api.calls
    .filter((c) => c.method === 'feedback' && JSON.stringify(c.args[2]).includes('"Q1"'))
    .map((c) => c.args[1]);
  expect(q1Writes).toHaveLength(2);
  expect(q1Writes[1]).toEqual(q1Writes[0]);
});

test('selecting a table cell "-" quotes the cell, never the hidden separator row', () => {
  const session = museum();
  const first = session.content.cards[0];
  if (first) first.body = '| A |\n| --- |\n| - |';
  const { card } = show(session);
  const cell = screen.getByRole('cell', { name: '-' });
  const text = cell.firstChild;
  if (!text) throw new Error('no text');
  const range = document.createRange();
  range.setStart(text, 0);
  range.setEnd(text, 1);
  window.getSelection()?.removeAllRanges();
  window.getSelection()?.addRange(range);
  fireEvent(document, new Event('selectionchange'));
  const at = '| A |\n| --- |\n| '.length;
  expect(
    within(card('Q1')).getByText(`Quoting characters ${String(at)}–${String(at + 1)}.`, {
      exact: false,
    }),
  ).toBeInTheDocument();
});

test('a decision with a private note is version-checked: a stale one is refused and kept', async () => {
  const { api, card } = show();
  const q1 = card('Q1');
  const [id] = [...api.sessions.keys()];
  if (!id) throw new Error('no session');
  api.bump(id);
  await user().type(within(q1).getByLabelText('Comment on Q1'), 'Just for me');
  await user().click(within(q1).getByLabelText('Private note (only you see it)'));
  await user().click(within(q1).getByRole('button', { name: 'accept' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Version conflict');
  expect(within(q1).getByLabelText('Comment on Q1')).toHaveValue('Just for me');
});

test('pressing an answer again after someone else changed it never claims a save that wrote nothing', async () => {
  const { api, card } = show();
  const q1 = card('Q1');
  const [id] = [...api.sessions.keys()];
  if (!id) throw new Error('no session');
  api.loseNext('feedback');
  await user().click(within(q1).getByRole('button', { name: 'accept' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('a retry is applied once');
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  await vi.waitFor(() => {
    expect(card('Q1')).toHaveTextContent('Your answer: accept');
  });
  // Another decider answers defer at the same revision.
  const mine = api.sessions.get(id);
  if (!mine) throw new Error('no session');
  api.sessions.set(id, { ...mine, actor: { id: 'cleo', kind: 'human' } });
  await api.feedback(
    id,
    { version: mine.version, retry_key: 'cleo-1' },
    {
      item_id: 'Q1',
      revision: mine.revision,
      action: 'add',
      choice: 'defer',
    },
  );
  const theirs = api.sessions.get(id);
  if (!theirs) throw new Error('no session');
  api.sessions.set(id, { ...theirs, actor: mine.actor });
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  await vi.waitFor(() => {
    expect(card('Q1')).toHaveTextContent('defer');
  });
  const before = api.calls.filter((c) => c.method === 'feedback').length;
  await user().click(within(card('Q1')).getByRole('button', { name: 'accept' }));
  await vi.waitFor(() => {
    expect(api.calls.filter((c) => c.method === 'feedback').length).toBe(before + 1);
  });
  await vi.waitFor(() => {
    expect(screen.queryByText(/accept for Q1|nothing new was sent/)).not.toBeNull();
  });
  const claimed = screen.queryByText('Saved accept for Q1') !== null;
  expect(claimed && !card('Q1').textContent.includes('Your answer: accept')).toBe(false);
  // The kept stamp is gone: the next press is a new attempt, and it is written.
  await user().click(within(card('Q1')).getByRole('button', { name: 'accept' }));
  await screen.findByText('Saved accept for Q1');
  expect(card('Q1')).toHaveTextContent('Your answer: accept');
  const keys = api.calls.filter((c) => c.method === 'feedback').map((c) => c.args[1]);
  expect(new Set(keys.map((k) => JSON.stringify(k))).size).toBe(keys.length - 1);
});

/** Renders Review with the page's draft count, as the leave prompt reads it. */
function showCounting(session: Session) {
  const typed = new Set<string>();
  const drafts: Drafts = {
    report(id, place) {
      if (place === null) typed.delete(id);
      else typed.add(id);
    },
    any: () => typed.size > 0,
    places: () => [],
    subscribe: () => () => undefined,
    version: () => 0,
  };
  const api = fakeSessionsApi(session);
  render(
    <DraftsContext.Provider value={drafts}>
      <Harness api={api} initial={session} View={Review} />
    </DraftsContext.Provider>,
  );
  const card = (id: string) => screen.getByRole('complementary', { name: `Feedback on ${id}` });
  return { drafts, card };
}

const ownNote = () =>
  museum({
    feedback: {
      events: [event(1, { item_id: 'Q2', comment: 'Mine alone', private: true })],
      impacts: [],
      signatures: [],
      blockers: [],
    },
  });

test.each([
  ['Archive', 'Comment archived'],
  ['Share a copy', 'Shared copy posted'],
])(
  'pressing %s with a comment edit open leaves the edit visible, read-only, with a way to close it',
  async (press, saved) => {
    const { drafts, card } = showCounting(ownNote());
    const thread = within(card('Q2')).getByRole('list', { name: 'Comments on Q2' });
    await user().click(within(thread).getByRole('button', { name: 'Edit' }));
    await user().type(within(thread).getByLabelText('Edit comment'), ' and more');
    await user().click(within(thread).getByRole('button', { name: press }));
    await screen.findByText(saved);
    // No hidden draft: whatever the leave prompt counts is on screen.
    expect(drafts.any()).toBe(true);
    const kept = within(thread).getByRole('region', { name: 'Not sent: Edit comment' });
    expect(within(kept).getByRole('textbox')).toHaveValue('Mine alone and more');
    // No box without controls: every editable box left has its Save edit and Cancel.
    for (const box of within(thread).queryAllByLabelText('Edit comment')) {
      if (box.hasAttribute('readonly')) continue;
      const li = box.closest('li');
      if (!li) throw new Error('no thread item');
      expect(within(li).getByRole('button', { name: 'Save edit' })).toBeInTheDocument();
    }
    await user().click(within(kept).getByRole('button', { name: 'Cancel' }));
    expect(drafts.any()).toBe(false);
  },
);

test('changes the server left out of an impact are counted in an announced notice', () => {
  const session = museumRound2();
  const q1 = session.feedback.impacts.find((i) => i.item_id === 'Q1');
  if (!q1) throw new Error('the fixture has an impact for Q1');
  q1.changes_omitted = 3;
  show(session);
  const changed = screen.getByRole('group', { name: 'What changed in Q1' });
  const notice = within(changed).getByRole('status');
  expect(notice).toHaveTextContent('3 further changes are not shown here.');
  expect(notice).toHaveTextContent('Download handover on the Handover tab.');
  // Backlog's Compare lists backlog items only, so it is not offered for changes it may not hold.
  expect(notice).not.toHaveTextContent('Compare');
  // The listed change is still shown in full.
  expect(changed).toHaveTextContent(`Now: ${ROUTE_R2}`);
});

test('one change left out of an impact is counted in the singular', () => {
  const session = museumRound2();
  const q1 = session.feedback.impacts.find((i) => i.item_id === 'Q1');
  if (!q1) throw new Error('the fixture has an impact for Q1');
  q1.changes_omitted = 1;
  show(session);
  const changed = screen.getByRole('group', { name: 'What changed in Q1' });
  expect(within(changed).getByRole('status')).toHaveTextContent(
    '1 further change is not shown here.',
  );
});

test('in a session of review cards only, the omitted-changes notice points only at the handover', () => {
  const session = museumRound2();
  session.content = { ...session.content, items: [] };
  const q1 = session.feedback.impacts.find((i) => i.item_id === 'Q1');
  if (!q1) throw new Error('the fixture has an impact for Q1');
  q1.changes_omitted = 2;
  show(session);
  const notice = within(screen.getByRole('group', { name: 'What changed in Q1' })).getByRole(
    'status',
  );
  expect(notice).toHaveTextContent('2 further changes are not shown here.');
  expect(notice).toHaveTextContent('Download handover on the Handover tab.');
  expect(notice).not.toHaveTextContent('Backlog');
});

test('an impact with nothing left out shows no omitted-changes notice', () => {
  show(museumRound2());
  const changed = screen.getByRole('group', { name: 'What changed in Q1' });
  expect(within(changed).queryByRole('status')).toBeNull();
  expect(changed).not.toHaveTextContent('not shown');
});

test('a card hidden by the filters with unsent text is named in a visible notice that shows it', async () => {
  const { card } = show();
  await user().type(within(card('Q1')).getByLabelText('Comment on Q1'), 'Keep me');
  await user().type(screen.getByLabelText('Find a card'), 'Q2');
  expect(screen.queryByRole('textbox', { name: 'Comment on Q1' })).toBeNull(); // out of view
  const notice = screen.getByRole('region', { name: 'Unsent text out of view' });
  expect(notice).toHaveTextContent('Q1');
  // Announced: it appears inside a live region that was there before it.
  expect(notice.closest('[role="status"]')).not.toBeNull();
  await user().click(within(notice).getByRole('button', { name: 'Show all cards' }));
  const box = screen.getByRole('textbox', { name: 'Comment on Q1' });
  expect(box).toHaveValue('Keep me');
  expect(screen.queryByRole('region', { name: 'Unsent text out of view' })).toBeNull();
  // Focus moves to the card shown: its article, named by the card's title.
  const article = screen
    .getAllByRole('article')
    .find((a) => within(a).queryByText('Q1', { selector: '.tag' }));
  if (!article) throw new Error('no card Q1');
  expect(article).toHaveFocus();
  expect(article).toHaveAccessibleName(within(article).getByRole('heading').textContent);
});
