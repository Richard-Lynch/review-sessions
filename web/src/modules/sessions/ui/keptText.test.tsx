// Typed text is not silently discarded by something the reader did not choose (a rejected token
// is the known exception: https://github.com/Richard-Lynch/review-sessions/issues/21): when the
// session moves on elsewhere (revised, published, a new revision) and a form can no longer send, its text
// stays in view, read-only, with the reason, until the reader dismisses it. Nothing is sent.
import { fireEvent, render, screen, within } from '@testing-library/react';
import { userEvent } from '@testing-library/user-event';
import type { ComponentType } from 'react';
import { expect, test } from 'vitest';

import type { Session } from '../domain/schemas.ts';
import type { Fake } from '../test/fakeSessionsApi.ts';
import { fakeSessionsApi } from '../test/fakeSessionsApi.ts';
import { item, museum, museumRound2 } from '../test/museum.ts';
import { Backlog } from './Backlog.tsx';
import type { Workspace } from './context.ts';
import { HandoverPanel } from './Handover.tsx';
import { Harness } from './Harness.tsx';
import { NO_LONGER_DRAFT, NO_LONGER_OPEN } from './KeptText.tsx';
import { Review } from './Review.tsx';

function show(session: Session, View: ComponentType<{ ws: Workspace }>) {
  const api = fakeSessionsApi(session);
  render(<Harness api={api} initial={session} View={View} />);
  return api;
}

/** Another client moves the session on; this page sees it on its next read. */
function elsewhere(api: Fake, id: string, change: Partial<Session>) {
  const now = api.sessions.get(id);
  if (!now) throw new Error(`no session ${id}`);
  api.sessions.set(id, { ...now, ...change, version: now.version + 1 });
}

const reload = () => userEvent.click(screen.getByRole('button', { name: 'Reload session' }));
const kept = (label: string) => screen.getByRole('region', { name: `Not sent: ${label}` });

test('a comment typed while the owner starts a new revision stays, read-only, until dismissed', async () => {
  const api = show(museum(), Review);
  const q1 = screen.getByRole('complementary', { name: 'Feedback on Q1' });
  await userEvent.type(within(q1).getByLabelText('Comment on Q1'), 'Unsent words');
  await userEvent.type(within(q1).getByLabelText(/Quote from Q1/), 'Take the stairs');
  elsewhere(api, 'G1', { state: 'draft' });
  // The post meets the stale version; the reload shows the draft, where no one can answer.
  await userEvent.click(within(q1).getByRole('button', { name: 'Post comment' }));
  await reload();
  const box = within(kept('Comment on Q1')).getByRole('textbox');
  expect(box).toHaveValue('Unsent words\n\nQuote: Take the stairs');
  expect(box).toHaveAttribute('readonly');
  expect(kept('Comment on Q1')).toHaveTextContent(NO_LONGER_OPEN);
  expect(api.calls.filter((c) => c.method === 'feedback')).toHaveLength(1);
  await userEvent.click(within(kept('Comment on Q1')).getByRole('button', { name: 'Dismiss' }));
  expect(screen.queryByRole('region', { name: 'Not sent: Comment on Q1' })).toBeNull();
});

test('an open comment edit stays, read-only, with Cancel, when the revision closes', async () => {
  const api = show(museum(), Review);
  const q1 = screen.getByRole('complementary', { name: 'Feedback on Q1' });
  await userEvent.type(within(q1).getByLabelText('Comment on Q1'), 'First words');
  await userEvent.click(within(q1).getByRole('button', { name: 'Post comment' }));
  await userEvent.click(await within(q1).findByRole('button', { name: 'Edit' }));
  await userEvent.type(within(q1).getByLabelText('Edit comment'), ' and more');
  elsewhere(api, 'G1', { state: 'draft' });
  await reload();
  const region = kept('Edit comment');
  expect(within(region).getByRole('textbox')).toHaveValue('First words and more');
  expect(within(region).getByRole('textbox')).toHaveAttribute('readonly');
  await userEvent.click(within(region).getByRole('button', { name: 'Cancel' }));
  expect(screen.queryByRole('region', { name: 'Not sent: Edit comment' })).toBeNull();
});

function draft(): Session {
  const base = museum({ state: 'draft', role: 'owner', revision: 0 });
  return { ...base, content: { ...base.content, items: [item('i1', 'Signs')] } };
}

test('discussion text typed when the draft is published elsewhere stays, read-only', async () => {
  const api = show(draft(), Backlog);
  await userEvent.click(screen.getByRole('button', { name: /· Signs/ }));
  await userEvent.type(screen.getByLabelText('Add to the shared discussion'), 'Half a thought');
  elsewhere(api, 'G1', { state: 'published', revision: 1 });
  await reload();
  const region = kept('Add to the shared discussion');
  expect(within(region).getByRole('textbox')).toHaveValue('Half a thought');
  expect(region).toHaveTextContent(NO_LONGER_DRAFT);
  await userEvent.click(within(region).getByRole('button', { name: 'Dismiss' }));
  expect(
    screen.queryByRole('region', { name: 'Not sent: Add to the shared discussion' }),
  ).toBeNull();
});

test('an item editor open when the draft is published elsewhere keeps its text, read-only', async () => {
  const api = show(draft(), Backlog);
  await userEvent.click(screen.getByRole('button', { name: /· Signs/ }));
  await userEvent.click(screen.getByRole('button', { name: 'Edit item' }));
  const form = screen.getByRole('form', { name: /^Edit / });
  const title = within(form).getByLabelText('Title');
  await userEvent.type(title, ' for the hall');
  elsewhere(api, 'G1', { state: 'published', revision: 1 });
  await reload();
  expect(within(form).getByRole('status')).toHaveTextContent(NO_LONGER_DRAFT);
  expect(title).toHaveValue('Signs for the hall');
  expect(title).toHaveAttribute('readonly');
  expect(within(form).queryByRole('button', { name: 'Save item' })).toBeNull();
  await userEvent.type(title, '{Enter}');
  expect(api.calls.filter((c) => c.method === 'change')).toEqual([]);
  await userEvent.click(within(form).getByRole('button', { name: 'Dismiss' }));
  expect(screen.queryByRole('form', { name: /^Edit / })).toBeNull();
});

test('exception text typed for a revision the session has left stays, never carried over', async () => {
  const session = museumRound2();
  session.members = { editor: 'reviewer', cleo: 'owner' };
  const api = show(session, HandoverPanel);
  await screen.findByRole('button', { name: 'Sign revision 2' });
  await userEvent.click(screen.getByLabelText('Sign with an owned exception for Q1'));
  const form = screen.getByRole('group', { name: 'Exception for Q1' });
  await userEvent.type(within(form).getByLabelText('Why it is acceptable now'), 'Signage first');
  elsewhere(api, 'G1', { revision: 3 });
  await reload();
  const region = await screen.findByRole('region', {
    name: 'Not sent: Exception for Q1 (revision 2)',
  });
  expect(
    within(region).getByDisplayValue(/Why it is acceptable now: Signage first/),
  ).toHaveAttribute('readonly');
  expect(region).toHaveTextContent('Written for revision 2; the session is now at revision 3');
  // Nothing was carried onto the new revision: the text exists only in the kept copy.
  expect(screen.getAllByDisplayValue(/Signage first/)).toHaveLength(1);
  expect(screen.queryByRole('group', { name: 'Exception for Q1' })).toBeNull();
  await userEvent.click(within(region).getByRole('button', { name: 'Dismiss' }));
  expect(screen.queryByRole('region', { name: /^Not sent: Exception/ })).toBeNull();
});

test('kept feedback text survives opening and cancelling the item editor', async () => {
  const base = museum({ role: 'owner' });
  const api = show(
    { ...base, content: { ...base.content, items: [item('i1', 'Signs')] } },
    Backlog,
  );
  await userEvent.click(screen.getByRole('button', { name: /· Signs/ }));
  const panel = screen.getByRole('complementary', { name: 'Feedback on I1' });
  await userEvent.type(within(panel).getByLabelText('Comment on I1'), 'Keep this comment');
  elsewhere(api, 'G1', { state: 'draft' });
  await userEvent.click(within(panel).getByRole('button', { name: 'Post comment' }));
  await reload();
  expect(within(kept('Comment on I1')).getByRole('textbox')).toHaveValue('Keep this comment');
  await userEvent.click(screen.getByRole('button', { name: 'Edit item' }));
  await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  expect(within(kept('Comment on I1')).getByRole('textbox')).toHaveValue('Keep this comment');
});

test('text typed on a card the next revision removed stays, read-only, until dismissed', async () => {
  const session = museum();
  const api = show(session, Review);
  const q2 = screen.getByRole('complementary', { name: 'Feedback on Q2' });
  await userEvent.type(within(q2).getByLabelText('Comment on Q2'), 'First words');
  await userEvent.click(within(q2).getByRole('button', { name: 'Post comment' }));
  await userEvent.click(await within(q2).findByRole('button', { name: 'Edit' }));
  await userEvent.type(within(q2).getByLabelText('Edit comment'), ' and more');
  await userEvent.type(within(q2).getByLabelText('Comment on Q2'), 'Keep this draft');
  const only = session.content.cards.filter((c) => c.id === 'Q1');
  elsewhere(api, 'G1', { revision: 2, content: { ...session.content, cards: only } });
  await userEvent.click(within(q2).getByRole('button', { name: 'Post comment' }));
  await reload();
  expect(screen.queryByRole('complementary', { name: 'Feedback on Q2' })).toBeNull();
  const region = await screen.findByRole('region', { name: 'Not sent: Comment on Q2' });
  expect(within(region).getByRole('textbox')).toHaveValue('Keep this draft');
  expect(within(kept('Edit comment on Q2')).getByRole('textbox')).toHaveValue(
    'First words and more',
  );
  await userEvent.click(within(region).getByRole('button', { name: 'Dismiss' }));
  expect(screen.queryByRole('region', { name: 'Not sent: Comment on Q2' })).toBeNull();
});

test('a selection in the item body still quotes it after the item editor was opened and cancelled', async () => {
  const base = museum({ role: 'owner', state: 'draft', revision: 1 });
  const signs = item('i1', 'Signs', { body: 'Quote these words' });
  const api = show({ ...base, content: { ...base.content, items: [signs] } }, Backlog);
  await userEvent.click(screen.getByRole('button', { name: /· Signs/ }));
  await userEvent.click(screen.getByRole('button', { name: 'Edit item' }));
  await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  elsewhere(api, 'G1', { state: 'published' });
  await reload();
  const panel = await screen.findByRole('complementary', { name: 'Feedback on I1' });
  const body = screen.getByText('Quote these words');
  if (!body.firstChild) throw new Error('no item body');
  const range = document.createRange();
  range.setStart(body.firstChild, 6);
  range.setEnd(body.firstChild, 17);
  window.getSelection()?.removeAllRanges();
  window.getSelection()?.addRange(range);
  fireEvent(document, new Event('selectionchange'));
  expect(within(panel).getByLabelText(/Quote from I1/)).toHaveValue('these words');
});

test('text typed on a card stays, read-only, when the next revision removes every card', async () => {
  const session = museum();
  const api = show(session, Review);
  const q2 = screen.getByRole('complementary', { name: 'Feedback on Q2' });
  await userEvent.type(within(q2).getByLabelText('Comment on Q2'), 'Keep this draft');
  elsewhere(api, 'G1', { revision: 2, content: { ...session.content, cards: [] } });
  await userEvent.click(within(q2).getByRole('button', { name: 'Post comment' }));
  await reload();
  const region = await screen.findByRole('region', { name: 'Not sent: Comment on Q2' });
  expect(within(region).getByRole('textbox')).toHaveValue('Keep this draft');
  await userEvent.click(within(region).getByRole('button', { name: 'Dismiss' }));
  expect(screen.queryByRole('region', { name: 'Not sent: Comment on Q2' })).toBeNull();
});

test('a selection in the item body quotes it after the body was edited and saved', async () => {
  const base = museum({ role: 'owner', state: 'draft', revision: 1 });
  const signs = item('i1', 'Signs', { body: 'Old words' });
  const api = show({ ...base, content: { ...base.content, items: [signs] } }, Backlog);
  await userEvent.click(screen.getByRole('button', { name: /· Signs/ }));
  await userEvent.click(screen.getByRole('button', { name: 'Edit item' }));
  const form = screen.getByRole('form', { name: /^Edit / });
  const source = within(form).getByLabelText('Markdown source');
  await userEvent.clear(source);
  await userEvent.type(source, 'Quote these words');
  await userEvent.click(within(form).getByRole('button', { name: 'Save item' }));
  await screen.findByText('Saved I1');
  elsewhere(api, 'G1', { state: 'published' });
  await reload();
  const panel = await screen.findByRole('complementary', { name: 'Feedback on I1' });
  const body = within(screen.getByRole('region', { name: 'Item I1' })).getByText(
    'Quote these words',
  );
  if (!body.firstChild) throw new Error('no item body');
  const range = document.createRange();
  range.setStart(body.firstChild, 6);
  range.setEnd(body.firstChild, 17);
  window.getSelection()?.removeAllRanges();
  window.getSelection()?.addRange(range);
  fireEvent(document, new Event('selectionchange'));
  expect(within(panel).getByLabelText(/Quote from I1/)).toHaveValue('these words');
});

test('a selection in the item body quotes it after the body changed elsewhere while the editor was open', async () => {
  const base = museum({ role: 'owner', state: 'draft', revision: 1 });
  const signs = item('i1', 'Signs', { body: 'Old words' });
  const api = show({ ...base, content: { ...base.content, items: [signs] } }, Backlog);
  await userEvent.click(screen.getByRole('button', { name: /· Signs/ }));
  await userEvent.click(screen.getByRole('button', { name: 'Edit item' }));
  elsewhere(api, 'G1', {
    content: { ...base.content, items: [{ ...signs, body: 'Quote these words' }] },
  });
  await reload();
  await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  elsewhere(api, 'G1', { state: 'published' });
  await reload();
  const panel = await screen.findByRole('complementary', { name: 'Feedback on I1' });
  const body = within(screen.getByRole('region', { name: 'Item I1' })).getByText(
    'Quote these words',
  );
  if (!body.firstChild) throw new Error('no item body');
  const range = document.createRange();
  range.setStart(body.firstChild, 6);
  range.setEnd(body.firstChild, 17);
  window.getSelection()?.removeAllRanges();
  window.getSelection()?.addRange(range);
  fireEvent(document, new Event('selectionchange'));
  expect(within(panel).getByLabelText(/Quote from I1/)).toHaveValue('these words');
});
