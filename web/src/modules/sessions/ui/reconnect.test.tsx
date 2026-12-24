// A token the server stops accepting mid-review: the page asks for one in place and keeps every
// typed text; only the same reader carries on, and nothing is sent again on its own
// (https://github.com/Richard-Lynch/review-sessions/issues/21).
import { act, render, screen, within } from '@testing-library/react';
import { StrictMode } from 'react';
import { afterEach, expect, test, vi } from 'vitest';

import { ResponseShapeError } from '../../../common/errors.ts';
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
async function open(api: Fake, servers: Record<string, Fake> = {}, strict = false) {
  const tokens: string[] = [];
  window.history.replaceState(null, '', '#session=G1');
  const page = (
    <SessionsPage
      connect={(token) => {
        tokens.push(token);
        return servers[token] ?? api;
      }}
    />
  );
  render(strict ? <StrictMode>{page}</StrictMode> : page);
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
  expect(
    await screen.findByText(/Connected again\. What the server refused was not sent/),
  ).toBeInTheDocument();
  expect(screen.queryByRole('region', { name: 'Reconnect' })).toBeNull();
  // The refused press's notice stays true once connected again.
  expect(screen.queryByText(/Enter a token in the form above/)).toBeNull();
  expect(
    screen.getByText(/Nothing is sent again by itself once a token is accepted/),
  ).toBeInTheDocument();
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

/** A promise and the function that settles it. */
function gate() {
  let open: () => void = () => undefined;
  const shut = new Promise<void>((resolve) => {
    open = resolve;
  });
  return { shut, open };
}

const reads = (api: Fake) => api.calls.filter((c) => c.method === 'read').length;

test('a link opened with a token the server never accepted opens once a token is given', async () => {
  const bad = fakeSessionsApi();
  bad.failNext(rejected(), 'read');
  const good = fakeSessionsApi();
  window.history.replaceState(null, '', '#session=G1');
  render(<SessionsPage connect={(token) => (token === 'good' ? good : bad)} />);
  await user().type(screen.getByLabelText('Access token'), 'bad');
  await user().keyboard('{Enter}');
  const panel = await screen.findByRole('region', { name: 'Reconnect' });
  // Never accepted, so it did not stop being.
  expect(within(panel).getByRole('alert')).toHaveTextContent(
    'The server did not accept your token.',
  );
  await reconnect('good');
  await user().click(await screen.findByRole('button', { name: 'Carry on with this token' }));
  expect(await screen.findByRole('tab', { name: 'Review' })).toBeInTheDocument();
  expect(screen.getByRole('heading', { level: 2, name: 'Visitor guide' })).toBeInTheDocument();
  expect(window.location.hash).toBe('#session=G1');
});

test('the accepted step takes focus with its question, and Not this token returns to the field', async () => {
  const api = fakeSessionsApi();
  api.failNext(rejected(), 'list');
  render(<SessionsPage connect={() => api} />);
  await user().type(screen.getByLabelText('Access token'), 'first');
  await user().keyboard('{Enter}');
  await screen.findByRole('region', { name: 'Reconnect' });
  await reconnect('second');
  const carry = await screen.findByRole('button', { name: 'Carry on with this token' });
  expect(carry).toHaveFocus();
  expect(carry).toHaveAccessibleDescription(/That token was accepted/);
  await user().click(screen.getByRole('button', { name: 'Not this token' }));
  const form = screen.getByRole('form', { name: 'Reconnect with a token' });
  expect(within(form).getByLabelText('Access token')).toHaveFocus();
});

test('a write the server answers 401 keeps its notice after reconnecting, and the next press sends once', async () => {
  const api = fakeSessionsApi();
  await open(api);
  const box = screen.getByRole('textbox', { name: 'Comment on Q1' });
  await user().type(box, 'Refused once');
  api.failNext(rejected(), 'feedback');
  const panel = screen.getByRole('complementary', { name: 'Feedback on Q1' });
  await user().click(within(panel).getByRole('button', { name: 'Post comment' }));
  await screen.findByRole('region', { name: 'Reconnect' });
  expect(await screen.findByText(/Not saved: Not authenticated/)).toBeInTheDocument();
  const sent = writes(api).length;
  const before = reads(api);
  await reconnect('second');
  expect(
    await screen.findByText(/Connected again\. What the server refused was not sent/),
  ).toBeInTheDocument();
  // The view is read again over the new token, but the write's notice is still what is true.
  await vi.waitFor(() => {
    expect(reads(api)).toBe(before + 2);
  });
  expect(screen.getByText(/Not saved: Not authenticated/)).toBeInTheDocument();
  expect(writes(api)).toHaveLength(sent);
  expect(box).toHaveValue('Refused once');
  await user().click(within(panel).getByRole('button', { name: 'Post comment' }));
  await screen.findByText('Comment posted');
  expect(writes(api)).toHaveLength(sent + 1);
  expect(screen.queryByText(/Connected again/)).toBeNull();
});

test('a second refusal after reconnecting asks again, and a token carries on again', async () => {
  const api = fakeSessionsApi();
  await open(api);
  const box = screen.getByRole('textbox', { name: 'Comment on Q1' });
  await user().type(box, 'Through two');
  await lapse(api);
  await reconnect('second');
  await screen.findByText(/Connected again/);
  const panel = await lapse(api);
  // This token was accepted before, so now it is no longer.
  expect(within(panel).getByRole('alert')).toHaveTextContent(
    'The server no longer accepts your token.',
  );
  await reconnect('third');
  await screen.findByText(/Connected again/);
  expect(box).toHaveValue('Through two');
  expect(writes(api)).toEqual([]);
});

test('an answer the old token gets after reconnecting is never shown: it is read again', async () => {
  const api = fakeSessionsApi();
  const second = fakeSessionsApi();
  await open(api, { second });
  const late = gate();
  api.read = async (...args) => {
    api.calls.push({ method: 'read', args });
    await late.shut;
    return museum({ title: 'Read with the old token' });
  };
  await user().click(screen.getByRole('button', { name: 'Reload' }));
  // Meanwhile the old token is refused on another read.
  api.failNext(rejected(), 'history');
  await user().click(screen.getByRole('tab', { name: 'History' }));
  await screen.findByRole('region', { name: 'Reconnect' });
  await reconnect('second');
  // The held read keeps the page busy: the line comes once it has settled.
  await act(async () => {
    late.open();
    await late.shut;
  });
  await screen.findByText(/Connected again/);
  // Exactly: the check's read, the late read asked again, and the view's read on reconnecting.
  await vi.waitFor(() => {
    expect(reads(second)).toBe(3);
  });
  expect(screen.queryByText('Read with the old token')).toBeNull();
  expect(screen.getByRole('heading', { level: 2, name: 'Visitor guide' })).toBeInTheDocument();
});

test.each([
  ['readiness', async () => user().click(screen.getByRole('tab', { name: 'Handover' }))],
  ['impacts', async () => user().click(screen.getByRole('tab', { name: 'History' }))],
  [
    'exportRevision',
    async () => {
      await user().click(screen.getByRole('tab', { name: 'Handover' }));
      await user().click(await screen.findByRole('button', { name: 'Download handover (HTML)' }));
    },
  ],
  [
    'record',
    async () => user().click(screen.getByRole('button', { name: 'Compare the full body' })),
  ],
  [
    'exportPackage',
    async () => {
      await user().click(screen.getByRole('tab', { name: 'Handover' }));
      await user().click(await screen.findByRole('button', { name: 'Export portable package' }));
    },
  ],
])('a 401 from %s also asks in place and keeps the view', async (method, act_) => {
  const session = museumRound2();
  if (method === 'exportPackage') session.role = 'owner';
  const [q1] = session.feedback.impacts;
  if (q1?.changes[0]) q1.changes[0].truncated = true;
  const api = fakeSessionsApi(session);
  await open(api);
  if (method === 'exportRevision') {
    await user().click(screen.getByRole('tab', { name: 'Handover' }));
    await screen.findByRole('button', { name: 'Download handover (HTML)' });
    await user().click(screen.getByRole('tab', { name: 'Review' }));
  }
  api.failNext(rejected(), method);
  await act_();
  expect(await screen.findByRole('region', { name: 'Reconnect' })).toBeInTheDocument();
  expect(screen.getByRole('tab', { name: 'Review' })).toBeInTheDocument();
  expect(writes(api)).toEqual([]);
});

test('a check that ends after the reader disconnected changes nothing', async () => {
  const api = fakeSessionsApi();
  const second = fakeSessionsApi();
  await open(api, { second });
  await lapse(api);
  const held = gate();
  const read = second.read.bind(second);
  second.read = async (...args) => {
    await held.shut;
    return read(...args);
  };
  await reconnect('second');
  await user().click(screen.getByRole('button', { name: 'Disconnect' }));
  expect(await screen.findByRole('form', { name: 'Connect' })).toBeInTheDocument();
  await act(async () => {
    held.open();
    await held.shut;
  });
  // Only the check's own read reached the new server: nothing carried on over it.
  expect(reads(second)).toBe(1);
  expect(screen.getByRole('form', { name: 'Connect' })).toBeInTheDocument();
  expect(screen.queryByRole('tab', { name: 'Review' })).toBeNull();
});

test('under StrictMode focus still goes back to where it was before the panel', async () => {
  const api = fakeSessionsApi();
  await open(api, {}, true);
  const reload = screen.getByRole('button', { name: 'Reload' });
  const panel = await lapse(api);
  expect(within(panel).getByLabelText('Access token')).toHaveFocus();
  await reconnect('second');
  await screen.findByText(/Connected again/);
  expect(reload).toHaveFocus();
});

test.each([
  [
    'the server answers the check with an error of its own',
    new Refusal(500, 'Unexpected error. Error id: 7c1e', 'Try again.'),
    /the server answered with an error of its own/,
  ],
  ['no answer comes', new TypeError('Failed to fetch'), /the server did not answer/],
  [
    'the server answers with something the page cannot read',
    new ResponseShapeError('/api/sessions/v1/G1', 'actor: required'),
    /the server answered with something this page cannot read/,
  ],
])('when %s, the reader is told which', async (_, error, says) => {
  const api = fakeSessionsApi();
  const flaky = fakeSessionsApi();
  flaky.failNext(error, 'read');
  await open(api, { flaky });
  await lapse(api);
  await reconnect('flaky');
  expect(await screen.findByText(says)).toBeInTheDocument();
  expect(screen.getByRole('form', { name: 'Reconnect with a token' })).toBeInTheDocument();
});

test.each<[string, (api: Fake) => void, RegExp]>([
  ['saved', () => undefined, /Comment posted/],
  [
    'refused',
    (api) => {
      api.failNext(new Refusal(400, 'Comment too long', 'Shorten it.'), 'feedback');
    },
    /Not saved: Comment too long/,
  ],
  [
    'answered with no answer',
    (api) => {
      api.loseNext('feedback');
    },
    /a retry is applied once/,
  ],
])(
  'a write in flight while reconnecting keeps its own outcome once it is %s',
  async (_, answer, says) => {
    const api = fakeSessionsApi();
    await open(api);
    await user().type(screen.getByRole('textbox', { name: 'Comment on Q1' }), 'In flight');
    const held = gate();
    const real = api.feedback.bind(api);
    api.feedback = async (...args) => {
      await held.shut;
      return real(...args);
    };
    answer(api);
    const panel = screen.getByRole('complementary', { name: 'Feedback on Q1' });
    await user().click(within(panel).getByRole('button', { name: 'Post comment' }));
    // A background read (it does not wait for the write) is refused meanwhile.
    api.failNext(rejected(), 'history');
    await user().click(screen.getByRole('tab', { name: 'History' }));
    await screen.findByRole('region', { name: 'Reconnect' });
    const before = reads(api);
    await reconnect('second');
    await act(async () => {
      held.open();
      await held.shut;
    });
    // The check's read and the view's read again: neither replaces what the write says.
    await vi.waitFor(() => {
      expect(reads(api)).toBe(before + 2);
    });
    expect(await screen.findByText(says)).toBeInTheDocument();
    await new Promise((r) => setTimeout(r, 0));
    expect(screen.getByText(says)).toBeInTheDocument();
  },
);

test('Reconnect is inert behind the leave prompt, and Stay keeps focus', async () => {
  const api = fakeSessionsApi();
  await open(api);
  await lapse(api);
  await user().type(screen.getByRole('textbox', { name: 'Comment on Q1' }), 'Typed');
  await user().click(screen.getByRole('button', { name: 'Disconnect' }));
  const field = within(screen.getByRole('form', { name: 'Reconnect with a token' })).getByLabelText(
    'Access token',
  );
  expect(field.closest('[inert]')).not.toBeNull();
  expect(screen.getByRole('button', { name: 'Stay' })).toHaveFocus();
});

test('a refusal that arrives while the leave prompt is open does not take focus from Stay', async () => {
  const api = fakeSessionsApi();
  await open(api);
  await user().type(screen.getByRole('textbox', { name: 'Comment on Q1' }), 'Typed');
  const held = gate();
  api.read = async (...args) => {
    api.calls.push({ method: 'read', args });
    await held.shut;
    throw rejected();
  };
  await user().click(screen.getByRole('button', { name: 'Reload' }));
  await user().click(screen.getByRole('button', { name: 'Disconnect' }));
  const stay = screen.getByRole('button', { name: 'Stay' });
  expect(stay).toHaveFocus();
  await act(async () => {
    held.open();
    await held.shut;
  });
  const panel = await screen.findByRole('region', { name: 'Reconnect' });
  expect(stay).toHaveFocus();
  expect(within(panel).getByLabelText('Access token').closest('[inert]')).not.toBeNull();
});

test('a 401 the old token gets after reconnecting never lapses the new one: it is read again', async () => {
  const api = fakeSessionsApi();
  const second = fakeSessionsApi();
  await open(api, { second });
  const late = gate();
  api.read = async (...args) => {
    api.calls.push({ method: 'read', args });
    await late.shut;
    throw rejected();
  };
  await user().click(screen.getByRole('button', { name: 'Reload' }));
  api.failNext(rejected(), 'history');
  await user().click(screen.getByRole('tab', { name: 'History' }));
  await screen.findByRole('region', { name: 'Reconnect' });
  await reconnect('second');
  await act(async () => {
    late.open();
    await late.shut;
  });
  await vi.waitFor(() => {
    expect(reads(second)).toBe(3);
  });
  expect(screen.queryByRole('region', { name: 'Reconnect' })).toBeNull();
  expect(screen.getByRole('heading', { level: 2, name: 'Visitor guide' })).toBeInTheDocument();
});

test('a link followed while lapsed opens once a token is given', async () => {
  const api = fakeSessionsApi(museum(), museum({ id: 'G2', title: 'Shop guide' }));
  await open(api);
  await lapse(api);
  // Nothing typed: the link is followed at once, and its read is refused here.
  window.location.hash = '#session=G2';
  await act(async () => {
    window.dispatchEvent(new HashChangeEvent('hashchange'));
    await new Promise((r) => setTimeout(r, 0));
  });
  await reconnect('second');
  await user().click(await screen.findByRole('button', { name: 'Carry on with this token' }));
  expect(await screen.findByRole('heading', { level: 2, name: 'Shop guide' })).toBeInTheDocument();
  expect(window.location.hash).toBe('#session=G2');
});

test('a check that answers after the page moved to another session is not used', async () => {
  const api = fakeSessionsApi(museum(), museum({ id: 'G2', title: 'Shop guide' }));
  const second = fakeSessionsApi(museum(), museum({ id: 'G2', title: 'Shop guide' }));
  await open(api, { second });
  await lapse(api);
  const held = gate();
  const read = second.read.bind(second);
  second.read = async (...args) => {
    second.read = read;
    await held.shut;
    return read(...args);
  };
  await reconnect('second');
  // Before the check answers, the address moves to another session.
  window.location.hash = '#session=G2';
  await act(async () => {
    window.dispatchEvent(new HashChangeEvent('hashchange'));
    await new Promise((r) => setTimeout(r, 0));
  });
  await act(async () => {
    held.open();
    await held.shut;
  });
  expect(
    await screen.findByText(/The page moved on while the token was checked/),
  ).toBeInTheDocument();
  expect(screen.getByRole('region', { name: 'Reconnect' })).toBeInTheDocument();
  // Given again, it opens where the reader is now.
  await reconnect('second');
  await user().click(await screen.findByRole('button', { name: 'Carry on with this token' }));
  expect(await screen.findByRole('heading', { level: 2, name: 'Shop guide' })).toBeInTheDocument();
});

test('a write that settles while the token is checked keeps its outcome after reconnecting', async () => {
  const api = fakeSessionsApi();
  const second = fakeSessionsApi();
  await open(api, { second });
  await user().type(screen.getByRole('textbox', { name: 'Comment on Q1' }), 'In flight');
  const write = gate();
  const real = api.feedback.bind(api);
  api.feedback = async (...args) => {
    await write.shut;
    return real(...args);
  };
  api.failNext(new Refusal(400, 'Comment too long', 'Shorten it.'), 'feedback');
  const panel = screen.getByRole('complementary', { name: 'Feedback on Q1' });
  await user().click(within(panel).getByRole('button', { name: 'Post comment' }));
  api.failNext(rejected(), 'history');
  await user().click(screen.getByRole('tab', { name: 'History' }));
  await screen.findByRole('region', { name: 'Reconnect' });
  const check = gate();
  const read = second.read.bind(second);
  second.read = async (...args) => {
    second.read = read;
    await check.shut;
    return read(...args);
  };
  await reconnect('second');
  // The write settles first, then the check answers.
  await act(async () => {
    write.open();
    await write.shut;
  });
  expect(await screen.findByText(/Not saved: Comment too long/)).toBeInTheDocument();
  await act(async () => {
    check.open();
    await check.shut;
  });
  await vi.waitFor(() => {
    expect(reads(second)).toBe(2);
  });
  expect(screen.getByText(/Not saved: Comment too long/)).toBeInTheDocument();
  expect(screen.getByText(/Connected again/)).toBeInTheDocument();
});

test('the accepted step leaves focus where the reader is typing, and is still announced', async () => {
  const api = fakeSessionsApi();
  api.failNext(rejected(), 'list');
  const second = fakeSessionsApi();
  render(<SessionsPage connect={(token) => (token === 'second' ? second : api)} />);
  await user().type(screen.getByLabelText('Access token'), 'first');
  await user().keyboard('{Enter}');
  await screen.findByRole('region', { name: 'Reconnect' });
  const held = gate();
  const list = second.list.bind(second);
  second.list = async (...args) => {
    await held.shut;
    return list(...args);
  };
  await reconnect('second');
  const title = within(screen.getByRole('form', { name: 'New session' })).getByLabelText('Title');
  await user().type(title, 'Mid');
  await act(async () => {
    held.open();
    await held.shut;
  });
  const panel = screen.getByRole('region', { name: 'Reconnect' });
  await within(panel).findByRole('button', { name: 'Carry on with this token' });
  expect(title).toHaveFocus();
  expect(within(panel).getByRole('status')).toHaveTextContent('That token was accepted');
  await user().keyboard(' word');
  expect(title).toHaveValue('Mid word');
  expect(screen.getByRole('region', { name: 'Reconnect' })).toBeInTheDocument();
});

/**
 * On session G1 with History's read held, goes to the index, sends a held create and lets the
 * held History read answer 401: the panel asks on the index while the create is in flight.
 */
async function lapseOnIndexWithCreateInFlight(api: Fake) {
  const history = gate();
  api.history = async (...args) => {
    api.calls.push({ method: 'history', args });
    await history.shut;
    throw rejected();
  };
  await user().click(screen.getByRole('tab', { name: 'History' }));
  await user().click(screen.getByRole('button', { name: 'All sessions' }));
  const create = screen.getByRole('form', { name: 'New session' });
  await user().type(within(create).getByLabelText('Title'), 'Made in flight');
  const made = gate();
  const real = api.create.bind(api);
  api.create = async (...args) => {
    await made.shut;
    return real(...args);
  };
  await user().click(within(create).getByRole('button', { name: 'Create draft' }));
  await act(async () => {
    history.open();
    await history.shut;
  });
  await screen.findByRole('region', { name: 'Reconnect' });
  return async () => {
    await act(async () => {
      made.open();
      await made.shut;
    });
  };
}

const otherActor = () => fakeSessionsApi(museum({ actor: { id: 'someone-else', kind: 'human' } }));

test('a session that opens while another token is offered is not carried on with it', async () => {
  const api = fakeSessionsApi();
  const other = otherActor();
  await open(api, { other });
  const land = await lapseOnIndexWithCreateInFlight(api);
  await reconnect('other');
  await screen.findByRole('button', { name: 'Carry on with this token' });
  await land();
  expect(
    await screen.findByRole('heading', { level: 2, name: 'Made in flight' }),
  ).toBeInTheDocument();
  await user().click(screen.getByRole('button', { name: 'Carry on with this token' }));
  // Not used: the token is asked for again, so it takes the session's reader check.
  expect(
    await screen.findByText(/A session opened while the token was offered/),
  ).toBeInTheDocument();
  expect(screen.getByRole('form', { name: 'Reconnect with a token' })).toBeInTheDocument();
  expect(screen.queryByText(/Connected again/)).toBeNull();
  expect(writes(other)).toEqual([]);
});

test('a session that opens while the list check is in flight is not offered the token', async () => {
  const api = fakeSessionsApi();
  const other = otherActor();
  await open(api, { other });
  const land = await lapseOnIndexWithCreateInFlight(api);
  const check = gate();
  const list = other.list.bind(other);
  other.list = async (...args) => {
    await check.shut;
    return list(...args);
  };
  await reconnect('other');
  await land();
  expect(
    await screen.findByRole('heading', { level: 2, name: 'Made in flight' }),
  ).toBeInTheDocument();
  await act(async () => {
    check.open();
    await check.shut;
  });
  expect(
    await screen.findByText(/A session opened while the token was offered/),
  ).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Carry on with this token' })).toBeNull();
  expect(screen.queryByText(/Connected again/)).toBeNull();
});

test('a token refused behind the leave prompt is said in it, and Stay takes focus to the field', async () => {
  const api = fakeSessionsApi();
  await open(api);
  await user().type(screen.getByRole('textbox', { name: 'Comment on Q1' }), 'Typed');
  const history = gate();
  api.history = async (...args) => {
    api.calls.push({ method: 'history', args });
    await history.shut;
    throw rejected();
  };
  await user().click(screen.getByRole('tab', { name: 'History' }));
  await user().click(screen.getByRole('button', { name: 'Disconnect' }));
  const prompt = screen.getByRole('alertdialog', { name: 'Leave with unsaved input?' });
  await act(async () => {
    history.open();
    await history.shut;
  });
  await screen.findByRole('region', { name: 'Reconnect' });
  expect(prompt.querySelector('[aria-live="polite"]')).toHaveTextContent(
    'Behind this prompt: the server no longer accepts your token; a token is asked for on the page.',
  );
  await user().click(within(prompt).getByRole('button', { name: 'Stay' }));
  const form = screen.getByRole('form', { name: 'Reconnect with a token' });
  expect(within(form).getByLabelText('Access token')).toHaveFocus();
});
