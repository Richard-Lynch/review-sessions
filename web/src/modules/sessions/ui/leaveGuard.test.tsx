// Leaving with unsaved input: every route out of a session asks first while a draft is typed, and
// only then; the guard never sends anything. The last tests type into every text box each panel
// shows, so a form that does not report its draft fails here.
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { userEvent } from '@testing-library/user-event';
import { afterEach, expect, test } from 'vitest';

import type { Session } from '../domain/schemas.ts';
import type { Fake } from '../test/fakeSessionsApi.ts';
import { fakeSessionsApi } from '../test/fakeSessionsApi.ts';
import { item, museum, museumRound2 } from '../test/museum.ts';
import { SessionsPage } from './SessionsPage.tsx';

afterEach(() => {
  window.history.replaceState(null, '', '#');
});

async function open(api: Fake = fakeSessionsApi(), id = 'G1') {
  window.history.replaceState(null, '', `#session=${id}`);
  render(<SessionsPage connect={() => api} />);
  await userEvent.type(screen.getByLabelText('Access token'), 'secret');
  await userEvent.keyboard('{Enter}');
  await screen.findByRole('tab', { name: 'Review' });
  return api;
}

/** Whether the browser's own leave (closing or reloading the tab) would ask first. */
function asksOnUnload(): boolean {
  const e = new Event('beforeunload', { cancelable: true });
  window.dispatchEvent(e);
  return e.defaultPrevented;
}

const comment = () => screen.getAllByLabelText('Comment on Q1')[0];
async function typeComment() {
  const box = comment();
  if (!box) throw new Error('no comment box');
  await userEvent.type(box, 'Not sent yet');
}
const writes = (api: Fake) =>
  api.calls.filter((c) => !['read', 'list', 'readiness'].includes(c.method));

test('All sessions with a typed draft asks first; Stay keeps it and returns focus', async () => {
  const api = await open();
  await typeComment();
  const all = screen.getByRole('button', { name: 'All sessions' });
  await userEvent.click(all);
  const prompt = screen.getByRole('alertdialog', { name: 'Leave with unsaved input?' });
  expect(prompt).toHaveAccessibleDescription(
    'Something typed here has not been saved. Leaving discards it; nothing is sent.',
  );
  expect(within(prompt).getByRole('button', { name: 'Stay' })).toHaveFocus();
  await userEvent.click(within(prompt).getByRole('button', { name: 'Stay' }));
  expect(screen.queryByRole('alertdialog')).toBeNull();
  expect(all).toHaveFocus();
  expect(comment()).toHaveValue('Not sent yet');
  expect(window.location.hash).toBe('#session=G1');
  await userEvent.click(all);
  await userEvent.click(screen.getByRole('button', { name: 'Discard and leave' }));
  expect(await screen.findByRole('link', { name: 'Visitor guide' })).toBeInTheDocument();
  expect(writes(api)).toEqual([]);
  // Nothing typed is left, so nothing asks any more.
  expect(asksOnUnload()).toBe(false);
});

test('Escape on the prompt is Stay', async () => {
  await open();
  await typeComment();
  await userEvent.click(screen.getByRole('button', { name: 'All sessions' }));
  await userEvent.keyboard('{Escape}');
  expect(screen.queryByRole('alertdialog')).toBeNull();
  expect(screen.getByRole('button', { name: 'All sessions' })).toHaveFocus();
  expect(comment()).toHaveValue('Not sent yet');
});

test('Disconnect with a typed draft asks first', async () => {
  const api = await open();
  await typeComment();
  await userEvent.click(screen.getByRole('button', { name: 'Disconnect' }));
  expect(screen.getByLabelText('Comment on Q1')).toHaveValue('Not sent yet');
  await userEvent.click(screen.getByRole('button', { name: 'Discard and leave' }));
  expect(screen.getByLabelText('Access token')).toHaveValue('');
  expect(writes(api)).toEqual([]);
});

test('a link to another session asks first; Stay puts the address back', async () => {
  const other = museum({ id: 'G2', title: 'Shop guide' });
  await open(fakeSessionsApi(museum(), other));
  await typeComment();
  await act(async () => {
    window.location.hash = '#session=G2';
    await new Promise((r) => setTimeout(r, 0));
  });
  await screen.findByRole('alertdialog');
  await userEvent.click(screen.getByRole('button', { name: 'Stay' }));
  expect(window.location.hash).toBe('#session=G1');
  expect(screen.getByRole('heading', { level: 2, name: 'Visitor guide' })).toBeInTheDocument();
  expect(comment()).toHaveValue('Not sent yet');
  await act(async () => {
    window.location.hash = '#session=G2';
    await new Promise((r) => setTimeout(r, 0));
  });
  await userEvent.click(await screen.findByRole('button', { name: 'Discard and leave' }));
  expect(await screen.findByRole('heading', { level: 2, name: 'Shop guide' })).toBeInTheDocument();
});

test('a link to another session with nothing typed opens it without asking', async () => {
  await open(fakeSessionsApi(museum(), museum({ id: 'G2', title: 'Shop guide' })));
  await act(async () => {
    window.location.hash = '#session=G2';
    await new Promise((r) => setTimeout(r, 0));
  });
  expect(await screen.findByRole('heading', { level: 2, name: 'Shop guide' })).toBeInTheDocument();
  expect(screen.queryByRole('alertdialog')).toBeNull();
});

test('the browser’s own leave asks only while a draft is typed', async () => {
  await open();
  expect(asksOnUnload()).toBe(false);
  await typeComment();
  expect(asksOnUnload()).toBe(true);
  const box = comment();
  if (!box) throw new Error('no comment box');
  await userEvent.clear(box);
  expect(asksOnUnload()).toBe(false);
});

test('nothing typed leaves at once, and a kept retry stamp alone is not a draft', async () => {
  const api = await open();
  api.loseNext('feedback');
  const q1 = screen.getAllByRole('complementary', { name: 'Feedback on Q1' })[0];
  if (!q1) throw new Error('no Q1');
  await userEvent.click(within(q1).getByRole('button', { name: 'accept' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('a retry is applied once');
  expect(asksOnUnload()).toBe(false);
  await userEvent.click(screen.getByRole('button', { name: 'All sessions' }));
  expect(screen.queryByRole('alertdialog')).toBeNull();
  expect(await screen.findByRole('link', { name: 'Visitor guide' })).toBeInTheDocument();
});

/** Type into every text box in view: each must count as a draft, and none once put back. */
async function everyTextBoxCounts(scope: HTMLElement) {
  const boxes = within(scope).getAllByRole('textbox');
  expect(boxes.length).toBeGreaterThan(0);
  for (const box of boxes) {
    if (!(box instanceof HTMLInputElement || box instanceof HTMLTextAreaElement)) continue;
    const name = box.labels?.[0]?.textContent ?? box.name;
    const before = box.value;
    expect(asksOnUnload(), `before typing in ${name}`).toBe(false);
    await userEvent.type(box, 'x');
    expect(asksOnUnload(), `typed in ${name}`).toBe(true);
    fireEvent.change(box, { target: { value: before } });
    expect(asksOnUnload(), `put back in ${name}`).toBe(false);
  }
  return boxes.length;
}

test('every text box on the index counts as a draft', async () => {
  render(<SessionsPage connect={() => fakeSessionsApi()} />);
  await userEvent.type(screen.getByLabelText('Access token'), 'secret');
  await userEvent.keyboard('{Enter}');
  await screen.findByRole('link', { name: 'Visitor guide' });
  expect(await everyTextBoxCounts(document.body)).toBeGreaterThanOrEqual(3);
});

test('every text box in Review and Handover counts as a draft', async () => {
  await open(fakeSessionsApi(museumRound2()));
  // A comment of the reader's own, opened for editing.
  await userEvent.click(screen.getAllByRole('button', { name: 'Edit' })[0] ?? document.body);
  const review = screen.getByRole('tabpanel', { name: 'Review' });
  expect(await everyTextBoxCounts(review)).toBeGreaterThanOrEqual(3);
  await userEvent.click(screen.getByRole('tab', { name: 'Handover' }));
  await userEvent.click(await screen.findByLabelText('Sign with an owned exception for Q1'));
  const handover = screen.getByRole('tabpanel', { name: 'Handover' });
  expect(await everyTextBoxCounts(handover)).toBeGreaterThanOrEqual(2);
});

test('every text box in the Backlog counts as a draft', async () => {
  const draft: Session = museum({
    state: 'draft',
    role: 'editor',
    content: { ...museum().content, items: [item('i1', 'Signs', { key: 'SIGNS' })] },
  });
  await open(fakeSessionsApi(draft));
  await userEvent.click(screen.getByRole('tab', { name: 'Backlog' }));
  const backlog = screen.getByRole('tabpanel', { name: 'Backlog' });
  await userEvent.click(within(backlog).getByRole('button', { name: /^SIGNS · Signs/ }));
  // The discussion box (the item's feedback boxes are checked in Review: one panel serves both).
  expect(await everyTextBoxCounts(backlog)).toBeGreaterThanOrEqual(1);
  await userEvent.click(within(backlog).getByRole('button', { name: 'Edit item' }));
  const editor = within(backlog).getByRole('form', { name: 'Edit SIGNS' });
  expect(await everyTextBoxCounts(editor)).toBeGreaterThanOrEqual(8);
  await userEvent.click(within(editor).getByRole('button', { name: 'Cancel' }));
  await userEvent.click(within(backlog).getByRole('button', { name: 'New item' }));
  const creating = within(backlog).getByRole('form', { name: 'New item' });
  expect(await everyTextBoxCounts(creating)).toBeGreaterThanOrEqual(8);
});

test('opening a session from the list with typed input asks first; Stay keeps both forms', async () => {
  const api = fakeSessionsApi();
  render(<SessionsPage connect={() => api} />);
  await userEvent.type(screen.getByLabelText('Access token'), 'secret');
  await userEvent.keyboard('{Enter}');
  const guide = await screen.findByRole('link', { name: 'Visitor guide' });
  const create = screen.getByRole('form', { name: 'New session' });
  const pack = screen.getByRole('form', { name: 'Import a package' });
  await userEvent.type(within(create).getByLabelText('Title'), 'Unsent title');
  await userEvent.type(within(pack).getByRole('textbox'), 'not yet');
  await userEvent.click(guide);
  const prompt = screen.getByRole('alertdialog', { name: 'Leave with unsaved input?' });
  await userEvent.click(within(prompt).getByRole('button', { name: 'Stay' }));
  expect(within(create).getByLabelText('Title')).toHaveValue('Unsent title');
  expect(within(pack).getByRole('textbox')).toHaveValue('not yet');
  expect(screen.queryByRole('tab', { name: 'Review' })).toBeNull();
  expect(api.calls.filter((c) => c.method === 'read')).toEqual([]);
  await userEvent.click(guide);
  await userEvent.click(screen.getByRole('button', { name: 'Discard and leave' }));
  expect(await screen.findByRole('tab', { name: 'Review' })).toBeInTheDocument();
  expect(writes(api)).toEqual([]);
});

async function index(api: Fake) {
  render(<SessionsPage connect={() => api} />);
  await userEvent.type(screen.getByLabelText('Access token'), 'secret');
  await userEvent.keyboard('{Enter}');
  await screen.findByRole('link', { name: 'Visitor guide' });
  return {
    create: screen.getByRole('form', { name: 'New session' }),
    pack: screen.getByRole('form', { name: 'Import a package' }),
  };
}

test('a session created with nothing typed in the import box opens at once', async () => {
  const { create } = await index(fakeSessionsApi());
  await userEvent.type(within(create).getByLabelText('Title'), 'Sent title');
  await userEvent.click(within(create).getByRole('button', { name: 'Create draft' }));
  expect(await screen.findByRole('tab', { name: 'Review' })).toBeInTheDocument();
  expect(screen.queryByRole('alertdialog')).toBeNull();
});

test('a session created while the import box holds text asks first; Stay lists it', async () => {
  const api = fakeSessionsApi();
  const { create, pack } = await index(api);
  await userEvent.type(within(pack).getByRole('textbox'), 'not yet');
  await userEvent.type(within(create).getByLabelText('Title'), 'Sent title');
  await userEvent.click(within(create).getByRole('button', { name: 'Create draft' }));
  const prompt = await screen.findByRole('alertdialog', { name: 'Leave with unsaved input?' });
  await userEvent.click(within(prompt).getByRole('button', { name: 'Stay' }));
  // Still on the index: the import text kept, the sent title cleared, the new session listed.
  expect(within(pack).getByRole('textbox')).toHaveValue('not yet');
  expect(within(create).getByLabelText('Title')).toHaveValue('');
  expect(await screen.findByRole('link', { name: 'Sent title' })).toBeInTheDocument();
  expect(api.calls.filter((c) => c.method === 'create')).toHaveLength(1);
  // Opening it from the list asks again (the import text is still typed); Discard opens it.
  await userEvent.click(screen.getByRole('link', { name: 'Sent title' }));
  await userEvent.click(screen.getByRole('button', { name: 'Discard and leave' }));
  expect(await screen.findByRole('tab', { name: 'Review' })).toBeInTheDocument();
});

test('a package imported while New session holds text asks first; Discard opens it', async () => {
  const api = fakeSessionsApi(museum({ role: 'owner' }));
  const { create, pack } = await index(api);
  const exported = await api.exportPackage('G1');
  await userEvent.type(within(create).getByLabelText('Title'), 'Half typed');
  const box = within(pack).getByRole('textbox');
  await userEvent.click(box);
  await userEvent.paste(exported.replace('"id":"G1"', '"id":"G1-copy"'));
  await userEvent.click(within(pack).getByRole('button', { name: 'Import package' }));
  const prompt = await screen.findByRole('alertdialog', { name: 'Leave with unsaved input?' });
  await userEvent.click(within(prompt).getByRole('button', { name: 'Discard and leave' }));
  expect(await screen.findByRole('tab', { name: 'Review' })).toBeInTheDocument();
});
