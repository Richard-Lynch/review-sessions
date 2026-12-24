// A token the server stops accepting mid-review: the page asks for one in place and keeps every
// typed text; only the same reader carries on, and nothing is sent again on its own
// (https://github.com/Richard-Lynch/review-sessions/issues/21).
import { render, screen, within } from '@testing-library/react';
import { afterEach, expect, test } from 'vitest';

import type { Session } from '../domain/schemas.ts';
import { Refusal } from '../ports/SessionsApi.ts';
import type { Fake } from '../test/fakeSessionsApi.ts';
import { fakeSessionsApi } from '../test/fakeSessionsApi.ts';
import { item, museum, museumRound2 } from '../test/museum.ts';
import { user } from '../test/user.ts';
import { SessionsPage } from './SessionsPage.tsx';

afterEach(() => {
  window.history.replaceState(null, '', '#');
  window.localStorage.clear();
  window.sessionStorage.clear();
});

const rejected = () => new Refusal(401, 'Not authenticated', 'Send a valid bearer token.');
const WRITES = new Set(['create', 'change', 'feedback', 'sign', 'importPackage']);
const writes = (api: Fake) => api.calls.filter((c) => WRITES.has(c.method));

/** Opens session G1 with the token `first`; `servers` answers each token given after it. */
async function open(api: Fake, servers: Record<string, Fake> = {}) {
  const tokens: string[] = [];
  window.history.replaceState(null, '', '#session=G1');
  render(
    <SessionsPage
      connect={(token) => {
        tokens.push(token);
        return servers[token] ?? api;
      }}
    />,
  );
  await user().type(screen.getByLabelText('Access token'), 'first');
  await user().keyboard('{Enter}');
  await screen.findByRole('tab', { name: 'Review' });
  return tokens;
}

/** The server refuses the token on the next read, which Reload makes. */
async function lapse(api: Fake) {
  api.failNext(rejected(), 'read');
  await user().click(screen.getByRole('button', { name: 'Reload' }));
  return screen.findByRole('region', { name: 'Reconnect' });
}

async function reconnect(token: string) {
  const form = screen.getByRole('form', { name: 'Reconnect with a token' });
  const field = within(form).getByLabelText('Access token');
  await user().type(field, token);
  await user().click(within(form).getByRole('button', { name: 'Reconnect' }));
  return field;
}

const draftWithItem = (): Session =>
  museum({
    state: 'draft',
    role: 'owner',
    content: { ...museum().content, items: [item('i1', 'Signs')] },
  });

const owningSigner = (): Session => {
  const session = museumRound2();
  session.members = { editor: 'reviewer', cleo: 'owner' };
  return session;
};

const typedTexts: [string, () => Session, string, () => Promise<HTMLElement>][] = [
  [
    'a comment',
    () => museum(),
    'Kept comment',
    async () => {
      const box = screen.getByRole('textbox', { name: 'Comment on Q1' });
      await user().type(box, 'Kept comment');
      return box;
    },
  ],
  [
    'the item editor',
    draftWithItem,
    'Kept title',
    async () => {
      await user().click(screen.getByRole('tab', { name: 'Backlog' }));
      await user().click(screen.getByRole('button', { name: /· Signs/ }));
      await user().click(screen.getByRole('button', { name: 'Edit item' }));
      const form = screen.getByRole('form', { name: /^Edit / });
      const title = within(form).getByLabelText('Title');
      await user().clear(title);
      await user().type(title, 'Kept title');
      return title;
    },
  ],
  [
    'a sign-off exception',
    owningSigner,
    'Kept reason',
    async () => {
      await user().click(screen.getByRole('tab', { name: 'Handover' }));
      await user().click(await screen.findByLabelText('Sign with an owned exception for Q1'));
      const form = screen.getByRole('group', { name: 'Exception for Q1' });
      const why = within(form).getByLabelText('Why it is acceptable now');
      await user().type(why, 'Kept reason');
      return why;
    },
  ],
];

test.each(typedTexts)(
  'after a 401, text typed in %s stays on screen and a token is asked for in place',
  async (_, session, typed, type) => {
    const api = fakeSessionsApi(session());
    await open(api);
    const box = await type();
    expect(box).toHaveValue(typed);
    await lapse(api);
    expect(box).toBeInTheDocument();
    expect(box).toHaveValue(typed);
    expect(screen.queryByRole('form', { name: 'Connect' })).toBeNull();
    expect(screen.getByRole('tab', { name: 'Review' })).toBeInTheDocument();
    expect(writes(api)).toEqual([]);
  },
);

test('a 401 from a history read also asks in place', async () => {
  const api = fakeSessionsApi();
  await open(api);
  await user().type(screen.getByRole('textbox', { name: 'Comment on Q1' }), 'Kept comment');
  api.failNext(rejected(), 'history');
  await user().click(screen.getByRole('tab', { name: 'History' }));
  expect(await screen.findByRole('region', { name: 'Reconnect' })).toBeInTheDocument();
  await user().click(screen.getByRole('tab', { name: 'Review' }));
  expect(screen.getByRole('textbox', { name: 'Comment on Q1' })).toHaveValue('Kept comment');
});

test('the same reader carries on: a press refused while lapsed is not replayed, and the next sends once', async () => {
  const api = fakeSessionsApi();
  await open(api);
  const box = screen.getByRole('textbox', { name: 'Comment on Q1' });
  await user().type(box, 'Sent once');
  await lapse(api);
  const panel = screen.getByRole('complementary', { name: 'Feedback on Q1' });
  // While lapsed, the press is refused here and says so; nothing leaves the page.
  await user().click(within(panel).getByRole('button', { name: 'Post comment' }));
  expect(await screen.findByText(/so this was not sent/)).toBeInTheDocument();
  expect(writes(api)).toEqual([]);
  expect(box).toHaveValue('Sent once');
  const field = await reconnect('second');
  expect(field).toHaveValue('');
  expect(await screen.findByText(/Connected again\. Nothing was sent/)).toBeInTheDocument();
  expect(screen.queryByRole('region', { name: 'Reconnect' })).toBeNull();
  // Nothing is sent on its own after reconnecting.
  expect(writes(api)).toEqual([]);
  expect(box).toHaveValue('Sent once');
  await user().click(within(panel).getByRole('button', { name: 'Post comment' }));
  await screen.findByText('Comment posted');
  expect(writes(api)).toHaveLength(1);
  expect(writes(api)[0]?.args[2]).toMatchObject({ comment: 'Sent once' });
});

test('a token for someone else is not used: nothing is written and the text stays', async () => {
  const api = fakeSessionsApi();
  const other = fakeSessionsApi(museum({ actor: { id: 'someone-else', kind: 'human' } }));
  await open(api, { other });
  await user().type(screen.getByRole('textbox', { name: 'Comment on Q1' }), 'Not theirs');
  await lapse(api);
  const field = await reconnect('other');
  expect(
    await screen.findByText(/That token is for someone else, so it was not used/),
  ).toBeInTheDocument();
  expect(field).toHaveValue('');
  expect(screen.getByRole('region', { name: 'Reconnect' })).toBeInTheDocument();
  // Still lapsed: a press is refused here, and neither server is written to.
  const panel = screen.getByRole('complementary', { name: 'Feedback on Q1' });
  await user().click(within(panel).getByRole('button', { name: 'Post comment' }));
  expect(writes(api)).toEqual([]);
  expect(writes(other)).toEqual([]);
  expect(other.calls.map((c) => c.method)).toEqual(['read']);
  expect(screen.getByRole('textbox', { name: 'Comment on Q1' })).toHaveValue('Not theirs');
});

test.each([
  [
    'cannot open the session',
    () => fakeSessionsApi(museum({ id: 'OTHER' })),
    /cannot open this session/,
  ],
  [
    'is refused too',
    () => {
      const server = fakeSessionsApi();
      server.failNext(rejected(), 'read');
      return server;
    },
    /did not accept that token either/,
  ],
])('a token that %s is not used, and the form stays', async (_, server, says) => {
  const api = fakeSessionsApi();
  const bad = server();
  await open(api, { bad });
  await user().type(screen.getByRole('textbox', { name: 'Comment on Q1' }), 'Still here');
  await lapse(api);
  const field = await reconnect('bad');
  expect(await screen.findByText(says)).toBeInTheDocument();
  expect(field).toHaveValue('');
  expect(screen.getByRole('form', { name: 'Reconnect with a token' })).toBeInTheDocument();
  expect(writes(api)).toEqual([]);
  expect(writes(bad)).toEqual([]);
  expect(screen.getByRole('textbox', { name: 'Comment on Q1' })).toHaveValue('Still here');
});

test('the token field is the Connect field, and no token is kept anywhere but memory', async () => {
  const api = fakeSessionsApi();
  const tokens = await open(api);
  await lapse(api);
  const field = within(screen.getByRole('form', { name: 'Reconnect with a token' })).getByLabelText(
    'Access token',
  );
  expect(field).toHaveAttribute('type', 'password');
  expect(field).toHaveAttribute('autocomplete', 'off');
  expect(field).toHaveAttribute('name', 'token');
  expect(field).toBeRequired();
  await reconnect('second-secret');
  await screen.findByText(/Connected again/);
  expect(tokens).toEqual(['first', 'second-secret']);
  expect(window.localStorage.length).toBe(0);
  expect(window.sessionStorage.length).toBe(0);
  expect(window.location.href).not.toContain('secret');
  expect(document.body.innerHTML).not.toContain('second-secret');
});

test('the panel is announced once, takes focus when nothing is being typed, and gives it back', async () => {
  const api = fakeSessionsApi();
  await open(api);
  const reload = screen.getByRole('button', { name: 'Reload' });
  const panel = await lapse(api);
  expect(within(panel).getAllByRole('alert')).toHaveLength(1);
  expect(within(panel).getByLabelText('Access token')).toHaveFocus();
  await reconnect('second');
  await screen.findByText(/Connected again/);
  expect(reload).toHaveFocus();
});

test('the panel leaves focus where the reader is typing', async () => {
  const api = fakeSessionsApi();
  await open(api);
  let answer: () => void = () => undefined;
  const held = new Promise<void>((resolve) => {
    answer = resolve;
  });
  api.read = async (...args) => {
    api.calls.push({ method: 'read', args });
    await held;
    throw rejected();
  };
  await user().click(screen.getByRole('button', { name: 'Reload' }));
  const box = screen.getByRole('textbox', { name: 'Comment on Q1' });
  await user().type(box, 'Mid-sentence');
  answer();
  await screen.findByRole('region', { name: 'Reconnect' });
  expect(box).toHaveFocus();
  await user().type(box, ' still typing');
  expect(box).toHaveValue('Mid-sentence still typing');
});

test('on the index, a token that lists sessions is offered before it is used', async () => {
  const api = fakeSessionsApi();
  render(<SessionsPage connect={() => api} />);
  await user().type(screen.getByLabelText('Access token'), 'first');
  await user().keyboard('{Enter}');
  await screen.findByRole('link', { name: 'Visitor guide' });
  api.failNext(rejected(), 'list');
  await user().click(screen.getByRole('button', { name: 'All sessions' }));
  await screen.findByRole('region', { name: 'Reconnect' });
  const title = within(screen.getByRole('form', { name: 'New session' })).getByLabelText('Title');
  await user().type(title, 'Unsent title');
  await reconnect('second');
  // Accepted, but not used until the reader says so: no reader is known on the index.
  expect(await screen.findByText(/That token was accepted/)).toBeInTheDocument();
  expect(screen.getByRole('region', { name: 'Reconnect' })).toBeInTheDocument();
  await user().click(screen.getByRole('button', { name: 'Carry on with this token' }));
  expect(await screen.findByText(/Connected again/)).toBeInTheDocument();
  expect(title).toHaveValue('Unsent title');
  expect(writes(api)).toEqual([]);
});
