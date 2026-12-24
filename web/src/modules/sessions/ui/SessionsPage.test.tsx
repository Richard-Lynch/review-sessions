import { render, screen, waitFor, within } from '@testing-library/react';
import { userEvent } from '@testing-library/user-event';
import { afterEach, expect, test } from 'vitest';

import { HttpError, NetworkError } from '../../../common/errors.ts';
import { Refusal } from '../ports/SessionsApi.ts';
import type { Fake } from '../test/fakeSessionsApi.ts';
import { fakeSessionsApi } from '../test/fakeSessionsApi.ts';
import { content, museum, museumRound2 } from '../test/museum.ts';
import { linked, parsePackage } from './links.ts';
import { SessionsPage } from './SessionsPage.tsx';

afterEach(() => {
  window.history.replaceState(null, '', '#');
});

async function connect(api: Fake = fakeSessionsApi()) {
  const tokens: string[] = [];
  render(
    <SessionsPage
      connect={(token) => {
        tokens.push(token);
        return api;
      }}
    />,
  );
  await userEvent.type(screen.getByLabelText('Access token'), '  secret-token  ');
  await userEvent.keyboard('{Enter}');
  return { api, tokens };
}

test('the token is trimmed, kept in memory and dropped on disconnect', async () => {
  const { tokens } = await connect();
  expect(tokens).toEqual(['secret-token']);
  expect(await screen.findByRole('link', { name: 'Visitor guide' })).toBeInTheDocument();
  await userEvent.click(screen.getByRole('button', { name: 'Disconnect' }));
  expect(screen.getByLabelText('Access token')).toHaveValue('');
});

test('a blank token does not connect', async () => {
  const seen: string[] = [];
  render(
    <SessionsPage
      connect={(t) => {
        seen.push(t);
        return fakeSessionsApi();
      }}
    />,
  );
  const input = screen.getByLabelText('Access token');
  await userEvent.type(input, '   ');
  await userEvent.keyboard('{Enter}');
  expect(seen).toEqual([]);
});

test('the index pages by cursor, forwards and back', async () => {
  const api = fakeSessionsApi(
    museum({ id: 'A', title: 'Alpha' }),
    museum({ id: 'B', title: 'Beta' }),
    museum({ id: 'C', title: 'Gamma' }),
  );
  await connect(api);
  expect(await screen.findByRole('link', { name: 'Alpha' })).toHaveAttribute('href', '#session=A');
  expect(screen.getByRole('button', { name: 'Previous page' })).toBeDisabled();
  await userEvent.click(screen.getByRole('button', { name: 'Next page' }));
  expect(await screen.findByRole('link', { name: 'Gamma' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Next page' })).toBeDisabled();
  await userEvent.click(screen.getByRole('button', { name: 'Previous page' }));
  expect(await screen.findByRole('link', { name: 'Alpha' })).toBeInTheDocument();
  expect(api.calls.filter((c) => c.method === 'list').map((c) => c.args[0])).toEqual([0, 2, 0]);
});

test('an empty index invites a first session', async () => {
  const api = fakeSessionsApi();
  api.sessions.clear();
  await connect(api);
  expect(await screen.findByText(/No sessions yet/)).toBeInTheDocument();
});

test('opening a session gives it a stable link that a reload restores', async () => {
  await connect();
  await userEvent.click(await screen.findByRole('link', { name: 'Visitor guide' }));
  expect(
    await screen.findByRole('heading', { level: 2, name: 'Visitor guide' }),
  ).toBeInTheDocument();
  expect(window.location.hash).toBe('#session=G1');
  expect(linked(window.location.hash)).toBe('G1');
  await userEvent.click(screen.getByRole('button', { name: 'All sessions' }));
  expect(window.location.hash).toBe('#sessions');
  expect(linked('#sessions')).toBeUndefined();
});

test('a deep link opens the session directly', async () => {
  window.history.replaceState(null, '', '#session=G1');
  const { api } = await connect();
  expect(
    await screen.findByRole('heading', { level: 2, name: 'Visitor guide' }),
  ).toBeInTheDocument();
  expect(api.calls.map((c) => c.method)).toEqual(['read']);
});

test('a deep link to a missing session says so and how to recover', async () => {
  window.history.replaceState(null, '', '#session=nope');
  await connect();
  const alert = await screen.findByRole('alert');
  expect(alert).toHaveTextContent('No session nope');
  expect(alert).toHaveTextContent('Open the session list.');
});

test('a new draft keeps its typed first question', async () => {
  const { api } = await connect();
  const form = await screen.findByRole('form', { name: 'New session' });
  await userEvent.type(within(form).getByLabelText('Title'), 'Café guide');
  await userEvent.type(within(form).getByLabelText('First question (optional)'), 'Which route?');
  await userEvent.click(within(form).getByRole('button', { name: 'Create draft' }));
  expect(await screen.findByRole('heading', { level: 2, name: 'Café guide' })).toBeInTheDocument();
  const create = api.calls.find((c) => c.method === 'create');
  expect(create?.args[0]).toEqual({
    title: 'Café guide',
    cards: [{ id: 'Q1', title: 'Which route?', kind: 'question' }],
  });
  expect(screen.getByText('Draft created')).toBeInTheDocument();
});

test('an import refuses non-JSON in words, then imports a package', async () => {
  const { api } = await connect();
  const form = await screen.findByRole('form', { name: 'Import a package' });
  const box = within(form).getByLabelText('Portable package (JSON)');
  await userEvent.type(box, 'not json');
  await userEvent.click(within(form).getByRole('button', { name: 'Import package' }));
  expect(within(form).getByText(/This is not JSON/)).toBeInTheDocument();
  expect(box).toHaveAttribute('aria-invalid', 'true');
  await userEvent.clear(box);
  box.focus();
  await userEvent.paste(
    JSON.stringify({
      schema_version: 3,
      id: 'imported',
      state: 'draft',
      content: { title: 'Imported guide', cards: [], references: [], items: [] },
    }),
  );
  await userEvent.click(within(form).getByRole('button', { name: 'Import package' }));
  expect(
    await screen.findByRole('heading', { level: 2, name: 'Imported guide' }),
  ).toBeInTheDocument();
  expect(api.calls.some((c) => c.method === 'importPackage')).toBe(true);
});

test('parsePackage explains what it refuses', () => {
  expect(parsePackage('[1]')).toBe('A package is a JSON object.');
  expect(parsePackage('{"schema_version": 2}')).toEqual({ schema_version: 2 });
});

test('a failed read says so in words and offers no reload of nothing', async () => {
  const api = fakeSessionsApi();
  api.failNext(new HttpError('/api/sessions/v1', 503), 'list');
  await connect(api);
  const alert = await screen.findByRole('alert');
  expect(alert).toHaveTextContent('HTTP 503');
  expect(screen.queryByRole('button', { name: 'Reload the latest version' })).toBeNull();
});

test('the reload button reads the session again', async () => {
  window.history.replaceState(null, '', '#session=G1');
  const { api } = await connect();
  await screen.findByRole('heading', { level: 2, name: 'Visitor guide' });
  api.sessions.set('G1', museum({ title: 'Visitor guide, revised' }));
  await userEvent.click(screen.getByRole('button', { name: 'Reload' }));
  expect(
    await screen.findByRole('heading', { level: 2, name: 'Visitor guide, revised' }),
  ).toBeInTheDocument();
});

test('workspace tabs follow the tablist keyboard pattern', async () => {
  window.history.replaceState(null, '', '#session=G1');
  await connect();
  const review = await screen.findByRole('tab', { name: 'Review' });
  expect(review).toHaveAttribute('aria-selected', 'true');
  review.focus();
  await userEvent.keyboard('{ArrowRight}');
  expect(screen.getByRole('tab', { name: 'Backlog' })).toHaveFocus();
  expect(screen.getByRole('tabpanel', { name: 'Backlog' })).toBeVisible();
  await userEvent.click(screen.getByRole('tab', { name: 'History' }));
  expect(await screen.findByText('No history yet.')).toBeInTheDocument();
  screen.getByRole('tab', { name: 'History' }).focus();
  await userEvent.keyboard('{End}');
  expect(screen.getByRole('tab', { name: 'Handover' })).toHaveAttribute('aria-selected', 'true');
  await userEvent.keyboard('{ArrowRight}');
  expect(screen.getByRole('tab', { name: 'Review' })).toHaveFocus();
  await userEvent.keyboard('{ArrowLeft}');
  expect(screen.getByRole('tab', { name: 'Handover' })).toHaveFocus();
  await userEvent.keyboard('{Home}');
  expect(screen.getByRole('tab', { name: 'Review' })).toHaveFocus();
  await userEvent.keyboard('a');
  expect(screen.getByRole('tab', { name: 'Review' })).toHaveAttribute('tabindex', '0');
  expect(screen.getByRole('tab', { name: 'Backlog' })).toHaveAttribute('tabindex', '-1');
});

test('a conflict keeps the page and offers to reload', async () => {
  window.history.replaceState(null, '', '#session=G1');
  const api = fakeSessionsApi();
  await connect(api);
  await screen.findByRole('heading', { level: 2, name: 'Visitor guide' });
  api.failNext(new Refusal(409, 'The session changed', 'Reload and compare.'), 'feedback');
  await userEvent.click(screen.getAllByRole('button', { name: 'accept' })[0] ?? document.body);
  const alert = await screen.findByRole('alert');
  expect(alert).toHaveTextContent('Not saved: The session changed. Your input is kept below.');
  await userEvent.click(within(alert).getByRole('button', { name: 'Reload the latest version' }));
  expect(
    await screen.findByRole('heading', { level: 2, name: 'Visitor guide' }),
  ).toBeInTheDocument();
});

test('a draft without a question, and refused creates and imports keep their input', async () => {
  const { api } = await connect();
  const form = await screen.findByRole('form', { name: 'New session' });
  await userEvent.type(within(form).getByLabelText('Title'), 'Plain');
  api.failNext(new Refusal(422, 'Title too long', 'Shorten it.'), 'create');
  await userEvent.click(within(form).getByRole('button', { name: 'Create draft' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Title too long');
  expect(within(form).getByLabelText('Title')).toHaveValue('Plain');

  const imp = screen.getByRole('form', { name: 'Import a package' });
  await userEvent.type(within(imp).getByLabelText('Portable package (JSON)'), '{{}');
  api.failNext(new Refusal(422, 'Unsupported schema version', 'Export again.'), 'importPackage');
  await userEvent.click(within(imp).getByRole('button', { name: 'Import package' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Unsupported schema version');
  expect(within(imp).getByLabelText('Portable package (JSON)')).toHaveValue('{}');

  await userEvent.click(within(form).getByRole('button', { name: 'Create draft' }));
  // The import box still holds its text, so opening the new draft asks first.
  await userEvent.click(await screen.findByRole('button', { name: 'Discard and leave' }));
  expect(await screen.findByRole('heading', { level: 2, name: 'Plain' })).toBeInTheDocument();
  expect(api.calls.filter((c) => c.method === 'create').at(-1)?.args[0]).toEqual({
    title: 'Plain',
    cards: [],
  });
});

test('a malformed session link opens the index instead of failing', () => {
  expect(linked('#session=%E0%A4%A')).toBeUndefined();
  expect(linked('#session=G%201')).toBe('G 1');
});

test('a deep link that does not open keeps its failure and offers the session list', async () => {
  window.history.replaceState(null, '', '#session=gone');
  await connect();
  expect(await screen.findByRole('alert')).toHaveTextContent('No session gone');
  expect(screen.queryByText('Opening the linked session…')).toBeNull();
  await userEvent.click(screen.getByRole('button', { name: 'Open the session list' }));
  expect(await screen.findByRole('link', { name: 'Visitor guide' })).toBeInTheDocument();
  expect(window.location.hash).toBe('#sessions');
});

test('paging is locked while a page is loading', async () => {
  const api = fakeSessionsApi(
    museum({ id: 'A', title: 'Alpha' }),
    museum({ id: 'B', title: 'Beta' }),
    museum({ id: 'C', title: 'Gamma' }),
  );
  await connect(api);
  await screen.findByRole('link', { name: 'Alpha' });
  let release = (): void => undefined;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const real = api.list.bind(api);
  api.list = async (...args) => {
    await gate;
    return real(...args);
  };
  await userEvent.click(screen.getByRole('button', { name: 'Next page' }));
  expect(screen.getByRole('button', { name: 'Next page' })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Previous page' })).toBeDisabled();
  release();
  expect(await screen.findByRole('link', { name: 'Gamma' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Previous page' })).toBeEnabled();
});

test('a signer’s unsaved exception draft survives switching tabs', async () => {
  window.history.replaceState(null, '', '#session=G1');
  await connect(fakeSessionsApi(museumRound2()));
  await userEvent.click(await screen.findByRole('tab', { name: 'Handover' }));
  await userEvent.click(await screen.findByLabelText('Sign with an owned exception for Q1'));
  const form = screen.getByRole('group', { name: 'Exception for Q1' });
  await userEvent.type(within(form).getByLabelText('Why it is acceptable now'), 'Signage first');
  await userEvent.click(screen.getByRole('tab', { name: 'Review' }));
  await userEvent.click(screen.getByRole('tab', { name: 'Handover' }));
  expect(screen.getByLabelText('Sign with an owned exception for Q1')).toBeChecked();
  expect(
    within(screen.getByRole('group', { name: 'Exception for Q1' })).getByLabelText(
      'Why it is acceptable now',
    ),
  ).toHaveValue('Signage first');
});

test('exception drafts belong to their revision: a new revision starts clean', async () => {
  window.history.replaceState(null, '', '#session=G1');
  const { api } = await connect(fakeSessionsApi(museumRound2()));
  await userEvent.click(await screen.findByRole('tab', { name: 'Handover' }));
  await userEvent.click(await screen.findByLabelText('Sign with an owned exception for Q1'));
  await userEvent.click(screen.getByRole('tab', { name: 'Review' }));
  api.republish('G1', content('Use the lift by the café.'));
  await userEvent.click(screen.getByRole('button', { name: 'Reload' }));
  await userEvent.click(screen.getByRole('tab', { name: 'Handover' }));
  const box = await screen.findByLabelText('Sign with an owned exception for Q1');
  expect(box).not.toBeChecked();
});

test('a reload then the index: the index loads and the late read does not pull the reader back', async () => {
  window.history.replaceState(null, '', '#session=G1');
  const { api } = await connect();
  await screen.findByRole('heading', { level: 2, name: 'Visitor guide' });
  let release = (): void => undefined;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const real = api.read.bind(api);
  api.read = async (...args) => {
    await gate;
    return real(...args);
  };
  await userEvent.click(screen.getByRole('button', { name: 'Reload' }));
  expect(screen.getByRole('button', { name: 'Reload' })).toBeDisabled();
  await userEvent.click(screen.getByRole('button', { name: 'All sessions' }));
  release();
  // The index's own read waited for the reload instead of being dropped.
  expect(await screen.findByRole('link', { name: 'Visitor guide' })).toBeInTheDocument();
  await Promise.resolve();
  expect(screen.queryByRole('heading', { level: 2, name: 'Visitor guide' })).toBeNull();
  expect(api.calls.filter((c) => c.method === 'list')).toHaveLength(1);
});

test('a failed index load offers a retry, and All sessions reads the index again', async () => {
  const api = fakeSessionsApi();
  api.failNext(new HttpError('/api', 503), 'list');
  await connect(api);
  expect(await screen.findByRole('alert')).toHaveTextContent('Nothing was changed. Try again.');
  expect(screen.getByRole('alert')).not.toHaveTextContent('Your input is kept');
  await userEvent.click(await screen.findByRole('button', { name: 'Load the list again' }));
  expect(await screen.findByRole('link', { name: 'Visitor guide' })).toBeInTheDocument();
  // On the index already, All sessions still reads it again.
  const before = api.calls.filter((c) => c.method === 'list').length;
  await userEvent.click(screen.getByRole('button', { name: 'All sessions' }));
  await screen.findByRole('link', { name: 'Visitor guide' });
  expect(api.calls.filter((c) => c.method === 'list').length).toBe(before + 1);
});

test('a token the server does not accept returns to the Connect form, which says why', async () => {
  const api = fakeSessionsApi();
  api.failNext(new Refusal(401, 'Not authenticated', 'Send a valid bearer token.'), 'list');
  await connect(api);
  // Wait for the Connect form's own message: the page's failure alert shows first, briefly,
  // before the 401 sends the reader back, so the first alert found is not the one to check.
  const why = await screen.findByText(/The server did not accept that token/);
  expect(why).toHaveAttribute('role', 'alert');
  expect(screen.getByRole('form', { name: 'Connect' })).toBeInTheDocument();
  expect(screen.getByLabelText('Access token')).toHaveValue('');
  // Connecting again clears the message.
  await userEvent.type(screen.getByLabelText('Access token'), 'good{Enter}');
  expect(await screen.findByRole('link', { name: 'Visitor guide' })).toBeInTheDocument();
  expect(screen.queryByText(/did not accept that token/)).toBeNull();
});

test('a session opened from the index that answers after All sessions does not pull the reader back', async () => {
  const { api } = await connect();
  const guide = await screen.findByRole('link', { name: 'Visitor guide' });
  let release = (): void => undefined;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const real = api.read.bind(api);
  api.read = async (...args) => {
    await gate;
    return real(...args);
  };
  await userEvent.click(guide);
  await userEvent.click(screen.getByRole('button', { name: 'All sessions' }));
  release();
  await screen.findByRole('link', { name: 'Visitor guide' });
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(screen.queryByRole('heading', { level: 2, name: 'Visitor guide' })).toBeNull();
  expect(window.location.hash).toBe('#sessions');
});

test('a failed later page keeps the list and its place, and the retry loads that page', async () => {
  const api = fakeSessionsApi(
    museum({ id: 'A', title: 'Alpha' }),
    museum({ id: 'B', title: 'Beta' }),
    museum({ id: 'C', title: 'Gamma' }),
  );
  await connect(api);
  await screen.findByRole('link', { name: 'Alpha' });
  api.failNext(new HttpError('/api', 503), 'list');
  await userEvent.click(screen.getByRole('button', { name: 'Next page' }));
  // The retry is offered though a list is shown, and the place has not moved.
  const retry = await screen.findByRole('button', { name: 'Load the list again' });
  expect(screen.getByRole('link', { name: 'Alpha' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Previous page' })).toBeDisabled();
  const lists = () => api.calls.filter((c) => c.method === 'list').map((c) => c.args[0]);
  const before = lists();
  await userEvent.click(retry);
  expect(await screen.findByRole('link', { name: 'Gamma' })).toBeInTheDocument();
  expect(lists()).toEqual([...before, before.at(-1)]);
  expect(screen.queryByRole('button', { name: 'Load the list again' })).toBeNull();
  // Back once lands on the first page: no page entry was duplicated by the failure.
  await userEvent.click(screen.getByRole('button', { name: 'Previous page' }));
  expect(await screen.findByRole('link', { name: 'Alpha' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Previous page' })).toBeDisabled();
});

/** Holds `method`'s next call until the returned release runs. */
function hold(api: Fake, method: 'create' | 'importPackage'): () => void {
  let release: () => void = () => undefined;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  if (method === 'create') {
    const real = api.create.bind(api);
    api.create = async (...args) => {
      await gate;
      return real(...args);
    };
  } else {
    const real = api.importPackage.bind(api);
    api.importPackage = async (...args) => {
      await gate;
      return real(...args);
    };
  }
  return release;
}

test('the new-session fields take no typing while the draft is being created', async () => {
  const { api } = await connect();
  const release = hold(api, 'create');
  const form = await screen.findByRole('form', { name: 'New session' });
  const title = within(form).getByLabelText('Title');
  await userEvent.type(title, 'Café guide');
  await userEvent.click(within(form).getByRole('button', { name: 'Create draft' }));
  await userEvent.type(title, ' and shop');
  await userEvent.type(within(form).getByLabelText('First question (optional)'), 'Which route?');
  expect(title).toHaveValue('Café guide');
  expect(within(form).getByLabelText('First question (optional)')).toHaveValue('');
  release();
  expect(await screen.findByRole('heading', { level: 2, name: 'Café guide' })).toBeInTheDocument();
});

test('the package box takes no typing while the package is being imported', async () => {
  const { api } = await connect();
  const release = hold(api, 'importPackage');
  // The list's first read holds the writer; an import pressed before it ends is refused as busy.
  await screen.findByRole('list', { name: 'Sessions' });
  await waitFor(() => {
    expect(screen.queryByText('Working…')).toBeNull();
  });
  const form = await screen.findByRole('form', { name: 'Import a package' });
  const box = within(form).getByLabelText('Portable package (JSON)');
  box.focus();
  const text = JSON.stringify({
    schema_version: 3,
    id: 'imported',
    state: 'draft',
    content: { title: 'Imported guide', cards: [], references: [], items: [] },
  });
  await userEvent.paste(text);
  await userEvent.click(within(form).getByRole('button', { name: 'Import package' }));
  await userEvent.type(box, ' more');
  expect(box).toHaveValue(text);
  release();
  expect(
    await screen.findByRole('heading', { level: 2, name: 'Imported guide' }),
  ).toBeInTheDocument();
});

test('an import refused as busy during the list read still says so after the read ends', async () => {
  const api = fakeSessionsApi();
  let release: () => void = () => undefined;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const list = api.list.bind(api);
  api.list = async (...args) => {
    await gate;
    return list(...args);
  };
  await connect(api);
  const form = await screen.findByRole('form', { name: 'Import a package' });
  within(form).getByLabelText('Portable package (JSON)').focus();
  await userEvent.paste(
    JSON.stringify({
      schema_version: 3,
      id: 'imported',
      state: 'draft',
      content: { title: 'Imported guide', cards: [], references: [], items: [] },
    }),
  );
  await userEvent.click(within(form).getByRole('button', { name: 'Import package' }));
  expect(screen.getByText(/^Busy: /)).toBeInTheDocument();
  release();
  await screen.findByRole('list', { name: 'Sessions' });
  expect(screen.getByText(/^Busy: /)).toBeInTheDocument();
  expect(api.calls.some((c) => c.method === 'importPackage')).toBe(false);
  // The typed package is kept; pressing again imports it.
  await userEvent.click(within(form).getByRole('button', { name: 'Import package' }));
  expect(
    await screen.findByRole('heading', { level: 2, name: 'Imported guide' }),
  ).toBeInTheDocument();
});

test('a corrected paste after a lost import answer is a new attempt, even where numbers collapse', async () => {
  const api = fakeSessionsApi();
  const keys: string[] = [];
  const real = api.importPackage.bind(api);
  api.importPackage = async (text, retryKey) => {
    keys.push(retryKey);
    if (keys.length === 1)
      throw new NetworkError('/api/sessions/v1/import', new TypeError('Failed to fetch'));
    return real(text, retryKey);
  };
  await connect(api);
  await screen.findByRole('list', { name: 'Sessions' });
  await waitFor(() => {
    expect(screen.queryByText('Working…')).toBeNull();
  });
  const form = screen.getByRole('form', { name: 'Import a package' });
  const box = within(form).getByLabelText('Portable package (JSON)');
  // Two texts JavaScript reads as the same value: 2^53 + 1 parses to 2^53.
  const pack = (n: string) =>
    `{"schema_version":3,"id":"imported","state":"draft","content":{"title":"Imported guide","cards":[],"references":[],"items":[{"id":"i1","title":"Signs","custom":{"n":${n}}}]}}`;
  box.focus();
  await userEvent.paste(pack('9007199254740993'));
  await userEvent.click(within(form).getByRole('button', { name: 'Import package' }));
  await screen.findByRole('alert');
  await userEvent.clear(box);
  box.focus();
  await userEvent.paste(pack('9007199254740992'));
  await userEvent.click(within(form).getByRole('button', { name: 'Import package' }));
  await waitFor(() => {
    expect(keys).toHaveLength(2);
  });
  expect(keys[1]).not.toBe(keys[0]);
});

async function listSettled() {
  await screen.findByRole('list', { name: 'Sessions' });
  await waitFor(() => {
    expect(screen.queryByText('Working…')).toBeNull();
  });
}

test.each([['the button'], ['Enter in the title']])(
  'a second Create draft press by %s while the first is in flight leaves the fields locked',
  async (how) => {
    const { api } = await connect();
    const release = hold(api, 'create');
    await listSettled();
    const form = screen.getByRole('form', { name: 'New session' });
    const title = within(form).getByLabelText('Title');
    await userEvent.type(title, 'Café guide');
    await userEvent.click(within(form).getByRole('button', { name: 'Create draft' }));
    if (how === 'the button') {
      await userEvent.click(within(form).getByRole('button', { name: 'Create draft' }));
    } else {
      title.focus();
      await userEvent.keyboard('{Enter}');
    }
    await userEvent.type(title, ' and shop');
    expect(title).toHaveValue('Café guide');
    expect(screen.getByText(/^Creating the draft:/)).toBeInTheDocument();
    release();
    expect(
      await screen.findByRole('heading', { level: 2, name: 'Café guide' }),
    ).toBeInTheDocument();
    expect(api.calls.filter((c) => c.method === 'create')).toHaveLength(1);
  },
);

test('a second Import package press while the first is in flight leaves the box locked', async () => {
  const { api } = await connect();
  const release = hold(api, 'importPackage');
  await listSettled();
  const form = screen.getByRole('form', { name: 'Import a package' });
  const box = within(form).getByLabelText('Portable package (JSON)');
  const text = JSON.stringify({
    schema_version: 3,
    id: 'imported',
    state: 'draft',
    content: { title: 'Imported guide', cards: [], references: [], items: [] },
  });
  box.focus();
  await userEvent.paste(text);
  await userEvent.click(within(form).getByRole('button', { name: 'Import package' }));
  await userEvent.click(within(form).getByRole('button', { name: 'Import package' }));
  await userEvent.type(box, ' more');
  expect(box).toHaveValue(text);
  expect(screen.getByText(/^Importing the package:/)).toBeInTheDocument();
  release();
  expect(
    await screen.findByRole('heading', { level: 2, name: 'Imported guide' }),
  ).toBeInTheDocument();
  expect(api.calls.filter((c) => c.method === 'importPackage')).toHaveLength(1);
});

test('a Create draft press refused as busy never says the draft is being created', async () => {
  const api = fakeSessionsApi();
  let release: () => void = () => undefined;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const list = api.list.bind(api);
  api.list = async (...args) => {
    await gate;
    return list(...args);
  };
  await connect(api);
  const form = await screen.findByRole('form', { name: 'New session' });
  const seen: string[] = [];
  const watch = new MutationObserver(() => {
    seen.push(form.textContent);
  });
  watch.observe(form, { subtree: true, childList: true, characterData: true });
  await userEvent.type(within(form).getByLabelText('Title'), 'Café guide');
  await userEvent.click(within(form).getByRole('button', { name: 'Create draft' }));
  release();
  await screen.findByRole('list', { name: 'Sessions' });
  watch.disconnect();
  expect(seen.some((t) => t.includes('Creating the draft'))).toBe(false);
  expect(api.calls.some((c) => c.method === 'create')).toBe(false);
});

test('a busy note can be dismissed', async () => {
  const api = fakeSessionsApi();
  let release: () => void = () => undefined;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const list = api.list.bind(api);
  api.list = async (...args) => {
    await gate;
    return list(...args);
  };
  await connect(api);
  const form = await screen.findByRole('form', { name: 'New session' });
  await userEvent.type(within(form).getByLabelText('Title'), 'Café guide');
  await userEvent.click(within(form).getByRole('button', { name: 'Create draft' }));
  release();
  await screen.findByRole('list', { name: 'Sessions' });
  expect(screen.getByText(/^Busy: another request was still running/)).toBeInTheDocument();
  await userEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
  expect(screen.queryByText(/^Busy: /)).toBeNull();
});

const guide = (title: string, n = '1') =>
  `{"schema_version":3,"id":"imported","state":"draft","content":{"title":"${title}","cards":[],"references":[],"items":[{"id":"i1","title":"Signs","custom":{"n":${n}}}]}}`;

test.each([
  ['the same text', 'the same', guide('Imported guide'), guide('Imported guide')],
  [
    'a whitespace-only variant',
    'the same',
    guide('Imported guide'),
    `${JSON.stringify(JSON.parse(guide('Imported guide')), null, 2)}\n`,
  ],
  ['whitespace inside a string', 'a new', guide('Imported guide'), guide('Imported  guide')],
])(
  'after a lost import answer, %s re-pasted is sent under %s retry key',
  async (_what, expected, first, second) => {
    const api = fakeSessionsApi();
    const keys: string[] = [];
    const real = api.importPackage.bind(api);
    api.importPackage = async (text, retryKey) => {
      keys.push(retryKey);
      if (keys.length === 1) {
        throw new NetworkError('/api/sessions/v1/import', new TypeError('Failed to fetch'));
      }
      return real(text, retryKey);
    };
    await connect(api);
    await listSettled();
    const form = screen.getByRole('form', { name: 'Import a package' });
    const box = within(form).getByLabelText('Portable package (JSON)');
    box.focus();
    await userEvent.paste(first);
    await userEvent.click(within(form).getByRole('button', { name: 'Import package' }));
    await screen.findByRole('alert');
    await userEvent.clear(box);
    box.focus();
    await userEvent.paste(second);
    await userEvent.click(within(form).getByRole('button', { name: 'Import package' }));
    await waitFor(() => {
      expect(keys).toHaveLength(2);
    });
    if (expected === 'the same') expect(keys[1]).toBe(keys[0]);
    else expect(keys[1]).not.toBe(keys[0]);
  },
);
