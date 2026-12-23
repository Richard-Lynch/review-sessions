// The web half of the cross-client journey (issue 12 CH2): a reviewer, using the keyboard, works the
// museum example through the whole page over the server-faithful fake. Round 1 answers, then a
// reload and resume, a conflict that keeps the draft, round 2 with one stale answer and one current
// one, sign-off and export. It lives beside the views rather than in src/test because the module's
// layer rules let only a module's own tests import its fakes.
// python/tests/test_review_journey.py runs the same journey over REST and MCP.
import { cleanup, render, screen, within } from '@testing-library/react';
import { userEvent } from '@testing-library/user-event';
import { afterEach, expect, test, vi } from 'vitest';

import type { Fake } from '../test/fakeSessionsApi.ts';
import { fakeSessionsApi } from '../test/fakeSessionsApi.ts';
import { content, museum, ROUTE_R1, ROUTE_R2 } from '../test/museum.ts';
import { SessionsPage } from './SessionsPage.tsx';

afterEach(() => {
  window.history.replaceState(null, '', '#');
});

async function open(api: Fake) {
  render(<SessionsPage connect={() => api} />);
  screen.getByLabelText('Access token').focus();
  await userEvent.keyboard('demo-token{Enter}');
  // The first visit opens the session from the index; a reload follows its deep link.
  if (!window.location.hash.includes('session=')) {
    const link = await screen.findByRole('link', { name: 'Visitor guide' });
    link.focus();
    await userEvent.keyboard('{Enter}');
  }
  await screen.findByRole('heading', { level: 2, name: 'Visitor guide' });
}

const panel = (id: string) => screen.getByRole('complementary', { name: `Feedback on ${id}` });

/** Focus a control and press Enter or type into it: the keyboard only. */
async function press(control: HTMLElement) {
  control.focus();
  await userEvent.keyboard('{Enter}');
}
async function type(field: HTMLElement, text: string) {
  field.focus();
  await userEvent.keyboard(text);
}

test('two rounds by keyboard: resume, a kept draft on conflict, re-review, sign and export', async () => {
  const api = fakeSessionsApi(museum({ members: { editor: 'reviewer' } }));
  await open(api);

  // Round 1: a change with a quoted comment on the route, and accept on the hours.
  await type(within(panel('Q1')).getByLabelText('Comment on Q1'), 'Give step-free directions.');
  await type(within(panel('Q1')).getByLabelText(/Quote from Q1/), 'Take the stairs');
  await userEvent.tab();
  await press(within(panel('Q1')).getByRole('button', { name: 'change' }));
  expect(await screen.findByText('Saved change for Q1')).toBeInTheDocument();
  await press(within(panel('Q2')).getByRole('button', { name: 'accept' }));
  expect(await screen.findByText('Saved accept for Q2')).toBeInTheDocument();
  expect(screen.getByText('2 of 2 questions answered')).toBeInTheDocument();

  // A reload resumes where the reviewer left off.
  cleanup();
  await open(api);
  expect(within(panel('Q1')).getByRole('button', { name: 'change' })).toHaveAttribute(
    'aria-pressed',
    'true',
  );
  expect(within(panel('Q1')).getByRole('list', { name: 'Comments on Q1' })).toHaveTextContent(
    'Take the stairs',
  );

  // Someone else saves first: the draft stays, and a reload then a retry saves it.
  api.bump('G1');
  await type(within(panel('Q2')).getByLabelText('Comment on Q2'), 'The board is by the door.');
  await press(within(panel('Q2')).getByRole('button', { name: 'accept' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Your input is kept below');
  expect(within(panel('Q2')).getByLabelText('Comment on Q2')).toHaveValue(
    'The board is by the door.',
  );
  await press(screen.getByRole('button', { name: 'Reload the latest version' }));
  await press(within(panel('Q2')).getByRole('button', { name: 'accept' }));
  expect(await screen.findByText('Saved accept for Q2')).toBeInTheDocument();

  // Round 2: the route changes, so only Q1's answer is stale.
  api.republish('G1', content(ROUTE_R2));
  await press(screen.getByRole('button', { name: 'Reload' }));
  expect(await screen.findByText('Changed: review again')).toBeInTheDocument();
  expect(panel('Q1')).toHaveTextContent('Earlier answer (R1, by you): change');
  expect(panel('Q2')).toHaveTextContent('Your answer: accept');
  expect(screen.getByText('1 of 2 questions answered')).toBeInTheDocument();
  expect(screen.getByText(ROUTE_R2)).toBeInTheDocument();
  expect(screen.queryByText(ROUTE_R1)).toBeNull();
  await press(within(panel('Q1')).getByRole('button', { name: 'accept' }));
  expect(await screen.findByText('Saved accept for Q1')).toBeInTheDocument();
  expect(screen.getByText('2 of 2 questions answered')).toBeInTheDocument();

  // Handover: nothing blocks revision 2; sign it and download the handover.
  const created: Blob[] = [];
  vi.spyOn(URL, 'createObjectURL').mockImplementation((blob) => {
    if (blob instanceof Blob) created.push(blob);
    return 'blob:fake';
  });
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => undefined);
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined);
  await press(screen.getByRole('tab', { name: 'Handover' }));
  expect(await screen.findByText('Nothing blocks signing this revision.')).toBeInTheDocument();
  await press(screen.getByRole('button', { name: 'Sign revision 2' }));
  expect(await screen.findByText('Signed revision 2')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'You signed revision 2' })).toBeDisabled();
  await press(screen.getByRole('button', { name: 'Download handover (HTML)' }));
  await vi.waitFor(() => {
    expect(created.map((b) => b.type)).toEqual(['text/html']);
  });
  expect(api.calls.filter((c) => c.method === 'sign').map((c) => c.args[2])).toEqual([2]);
  expect(api.calls.filter((c) => c.method === 'exportRevision').map((c) => c.args[2])).toEqual([2]);
});
