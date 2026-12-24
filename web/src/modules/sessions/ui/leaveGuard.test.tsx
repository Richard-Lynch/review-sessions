// Leaving with unsaved input: every route out of a session asks first while a draft is typed, and
// only then; the guard never sends anything. The last tests type into every text box each panel
// shows, so a form that does not report its draft fails here.
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, expect, test, vi } from 'vitest';

import type { Session } from '../domain/schemas.ts';
import { Refusal } from '../ports/SessionsApi.ts';
import type { Fake } from '../test/fakeSessionsApi.ts';
import { fakeSessionsApi } from '../test/fakeSessionsApi.ts';
import { item, museum, museumRound2 } from '../test/museum.ts';
import { SessionsPage } from './SessionsPage.tsx';
import { user } from '../test/user.ts';

afterEach(() => {
  window.history.replaceState(null, '', '#');
});

async function open(api: Fake = fakeSessionsApi(), id = 'G1') {
  window.history.replaceState(null, '', `#session=${id}`);
  render(<SessionsPage connect={() => api} />);
  await user().type(screen.getByLabelText('Access token'), 'secret');
  await user().keyboard('{Enter}');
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
  await user().type(box, 'Not sent yet');
}
const writes = (api: Fake) =>
  api.calls.filter((c) => !['read', 'list', 'readiness'].includes(c.method));

test('All sessions with a typed draft asks first; Stay keeps it and returns focus', async () => {
  const api = await open();
  await typeComment();
  const all = screen.getByRole('button', { name: 'All sessions' });
  await user().click(all);
  const prompt = screen.getByRole('alertdialog', { name: 'Leave with unsaved input?' });
  expect(prompt).toHaveAccessibleDescription(
    'Something typed has not been saved. Leaving discards it; nothing is sent. Unsaved input is in: Review: Card Q1: Feedback Discard and leave goes to the session list.',
  );
  expect(within(prompt).getByRole('button', { name: 'Stay' })).toHaveFocus();
  await user().click(within(prompt).getByRole('button', { name: 'Stay' }));
  expect(screen.queryByRole('alertdialog')).toBeNull();
  expect(all).toHaveFocus();
  expect(comment()).toHaveValue('Not sent yet');
  expect(window.location.hash).toBe('#session=G1');
  await user().click(all);
  await user().click(screen.getByRole('button', { name: 'Discard and leave' }));
  expect(await screen.findByRole('link', { name: 'Visitor guide' })).toBeInTheDocument();
  expect(writes(api)).toEqual([]);
  // Nothing typed is left, so nothing asks any more.
  expect(asksOnUnload()).toBe(false);
});

const places = () =>
  within(screen.getByRole('list', { name: 'Unsaved input' }))
    .getAllByRole('listitem')
    .map((li) => li.textContent);

test('the prompt names each place that holds unsaved input, in Review and Handover', async () => {
  await open(fakeSessionsApi(museumRound2()));
  await typeComment();
  await user().click(screen.getByRole('tab', { name: 'Handover' }));
  await user().click(await screen.findByLabelText('Sign with an owned exception for Q1'));
  const form = screen.getByRole('group', { name: 'Exception for Q1' });
  await user().type(within(form).getByLabelText('Why it is acceptable now'), 'Reason');
  await user().click(screen.getByRole('button', { name: 'All sessions' }));
  expect(places()).toEqual(['Review: Card Q1: Feedback', 'Handover: Exceptions being written']);
});

test('the prompt names each place that holds unsaved input, in the Backlog', async () => {
  const draft: Session = museum({
    state: 'draft',
    role: 'editor',
    content: { ...museum().content, items: [item('i1', 'Signs', { key: 'SIGNS' })] },
  });
  await open(fakeSessionsApi(draft));
  await user().click(screen.getByRole('tab', { name: 'Backlog' }));
  const backlog = screen.getByRole('tabpanel', { name: 'Backlog' });
  await user().click(within(backlog).getByRole('button', { name: /^SIGNS · Signs/ }));
  await user().type(within(backlog).getByLabelText('Add to the shared discussion'), 'Thought');
  await user().click(within(backlog).getByRole('button', { name: 'Edit item' }));
  const editor = within(backlog).getByRole('form', { name: 'Edit SIGNS' });
  await user().type(within(editor).getByLabelText('Title'), ' again');
  await user().click(screen.getByRole('button', { name: 'Disconnect' }));
  expect(places()).toEqual([
    'Backlog: Item SIGNS: Add to the shared discussion',
    'Backlog: Item SIGNS: Item editor',
  ]);
});

test('the prompt names each form on the index that holds unsaved input', async () => {
  const { create, pack } = await index(fakeSessionsApi());
  await user().type(within(pack).getByRole('textbox'), 'not yet');
  await user().type(within(create).getByLabelText('Title'), 'Typed');
  await user().click(screen.getByRole('button', { name: 'Disconnect' }));
  expect(places()).toEqual(['Import a package', 'New session']);
});

test('while the prompt is open the page behind it is inert, and its list follows what is typed', async () => {
  await open(fakeSessionsApi(museumRound2()));
  await typeComment();
  await user().click(screen.getByRole('button', { name: 'All sessions' }));
  const prompt = screen.getByRole('alertdialog', { name: 'Leave with unsaved input?' });
  expect(places()).toEqual(['Review: Card Q1: Feedback']);
  // Nothing behind the prompt can be used: not the tabs, not a text box, not the top bar.
  expect(screen.getByRole('tab', { name: 'Handover' }).closest('[inert]')).not.toBeNull();
  expect(comment()?.closest('[inert]')).not.toBeNull();
  expect(screen.getByRole('button', { name: 'All sessions' }).closest('[inert]')).not.toBeNull();
  expect(within(prompt).getByRole('button', { name: 'Stay' }).closest('[inert]')).toBeNull();
  // The text cleared behind it (as a save landing would): the list says so at once.
  const box = comment();
  if (!box) throw new Error('no comment box');
  fireEvent.change(box, { target: { value: '' } });
  expect(screen.queryByRole('list', { name: 'Unsaved input' })).toBeNull();
  expect(prompt).toHaveTextContent('Nothing unsaved is left now: leaving discards nothing.');
});

test('Stay gives focus back once the page is usable again, on the same tab', async () => {
  await open(fakeSessionsApi(museumRound2()));
  await user().click(screen.getByRole('tab', { name: 'Handover' }));
  await user().click(await screen.findByLabelText('Sign with an owned exception for Q1'));
  const reason = screen.getByLabelText('Why it is acceptable now');
  await user().type(reason, 'Reason');
  const all = screen.getByRole('button', { name: 'All sessions' });
  all.focus();
  await user().keyboard('{Enter}');
  // Recorded at the moment focus arrives: a browser drops focus on an inert element, so it must
  // come only once nothing around the target is inert any more.
  const inertWhenFocused: boolean[] = [];
  all.addEventListener('focus', () => {
    inertWhenFocused.push(all.closest('[inert]') !== null);
  });
  await user().click(screen.getByRole('button', { name: 'Stay' }));
  expect(all).toHaveFocus();
  expect(inertWhenFocused).toEqual([false]);
  expect(document.querySelector('[inert]')).toBeNull();
  expect(screen.getByRole('tab', { name: 'Handover' })).toHaveAttribute('aria-selected', 'true');
  expect(screen.getByRole('tabpanel', { name: 'Handover' })).toBeVisible();
  expect(reason).toHaveValue('Reason');
});

test('a held save that lands while the prompt is open takes its place off the list', async () => {
  const draft: Session = museum({
    state: 'draft',
    role: 'editor',
    content: { ...museum().content, items: [item('i1', 'Signs', { key: 'SIGNS' })] },
  });
  const api = fakeSessionsApi(draft);
  let land: () => void = () => undefined;
  const held = new Promise<void>((resolve) => {
    land = resolve;
  });
  const real = api.change.bind(api);
  api.change = async (...args) => {
    await held;
    return real(...args);
  };
  await open(api);
  await user().click(screen.getByRole('tab', { name: 'Backlog' }));
  const backlog = screen.getByRole('tabpanel', { name: 'Backlog' });
  await user().click(within(backlog).getByRole('button', { name: /^SIGNS · Signs/ }));
  await user().click(within(backlog).getByRole('button', { name: 'Edit item' }));
  const editor = within(backlog).getByRole('form', { name: 'Edit SIGNS' });
  await user().type(within(editor).getByLabelText('Title'), ' again');
  await user().click(within(editor).getByRole('button', { name: 'Save item' }));
  await user().click(screen.getByRole('button', { name: 'All sessions' }));
  expect(places()).toEqual(['Backlog: Item SIGNS: Item editor']);
  await act(async () => {
    land();
    await held;
  });
  await screen.findByText('Saved SIGNS');
  expect(screen.queryByRole('list', { name: 'Unsaved input' })).toBeNull();
  expect(screen.getByRole('alertdialog')).toHaveTextContent('Nothing unsaved is left now');
});

test('Escape on the prompt is Stay', async () => {
  await open();
  await typeComment();
  await user().click(screen.getByRole('button', { name: 'All sessions' }));
  await user().keyboard('{Escape}');
  expect(screen.queryByRole('alertdialog')).toBeNull();
  expect(screen.getByRole('button', { name: 'All sessions' })).toHaveFocus();
  expect(comment()).toHaveValue('Not sent yet');
});

test('Disconnect with a typed draft asks first', async () => {
  const api = await open();
  await typeComment();
  await user().click(screen.getByRole('button', { name: 'Disconnect' }));
  expect(screen.getByLabelText('Comment on Q1')).toHaveValue('Not sent yet');
  await user().click(screen.getByRole('button', { name: 'Discard and leave' }));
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
  await user().click(screen.getByRole('button', { name: 'Stay' }));
  expect(window.location.hash).toBe('#session=G1');
  expect(screen.getByRole('heading', { level: 2, name: 'Visitor guide' })).toBeInTheDocument();
  expect(comment()).toHaveValue('Not sent yet');
  await act(async () => {
    window.location.hash = '#session=G2';
    await new Promise((r) => setTimeout(r, 0));
  });
  await user().click(await screen.findByRole('button', { name: 'Discard and leave' }));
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
  await user().clear(box);
  expect(asksOnUnload()).toBe(false);
});

test('nothing typed leaves at once, and a kept retry stamp alone is not a draft', async () => {
  const api = await open();
  api.loseNext('feedback');
  const q1 = screen.getAllByRole('complementary', { name: 'Feedback on Q1' })[0];
  if (!q1) throw new Error('no Q1');
  await user().click(within(q1).getByRole('button', { name: 'accept' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('a retry is applied once');
  expect(asksOnUnload()).toBe(false);
  await user().click(screen.getByRole('button', { name: 'All sessions' }));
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
    await user().type(box, 'x');
    expect(asksOnUnload(), `typed in ${name}`).toBe(true);
    fireEvent.change(box, { target: { value: before } });
    expect(asksOnUnload(), `put back in ${name}`).toBe(false);
  }
  return boxes.length;
}

test('every text box on the index counts as a draft', async () => {
  render(<SessionsPage connect={() => fakeSessionsApi()} />);
  await user().type(screen.getByLabelText('Access token'), 'secret');
  await user().keyboard('{Enter}');
  await screen.findByRole('link', { name: 'Visitor guide' });
  expect(await everyTextBoxCounts(document.body)).toBeGreaterThanOrEqual(3);
});

test('every text box in Review and Handover counts as a draft', async () => {
  await open(fakeSessionsApi(museumRound2()));
  // A comment of the reader's own, opened for editing.
  await user().click(screen.getAllByRole('button', { name: 'Edit' })[0] ?? document.body);
  const review = screen.getByRole('tabpanel', { name: 'Review' });
  expect(await everyTextBoxCounts(review)).toBeGreaterThanOrEqual(3);
  await user().click(screen.getByRole('tab', { name: 'Handover' }));
  await user().click(await screen.findByLabelText('Sign with an owned exception for Q1'));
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
  await user().click(screen.getByRole('tab', { name: 'Backlog' }));
  const backlog = screen.getByRole('tabpanel', { name: 'Backlog' });
  await user().click(within(backlog).getByRole('button', { name: /^SIGNS · Signs/ }));
  // The discussion box (the item's feedback boxes are checked in Review: one panel serves both).
  expect(await everyTextBoxCounts(backlog)).toBeGreaterThanOrEqual(1);
  await user().click(within(backlog).getByRole('button', { name: 'Edit item' }));
  const editor = within(backlog).getByRole('form', { name: 'Edit SIGNS' });
  expect(await everyTextBoxCounts(editor)).toBeGreaterThanOrEqual(8);
  await user().click(within(editor).getByRole('button', { name: 'Cancel' }));
  await user().click(within(backlog).getByRole('button', { name: 'New item' }));
  const creating = within(backlog).getByRole('form', { name: 'New item' });
  expect(await everyTextBoxCounts(creating)).toBeGreaterThanOrEqual(8);
});

test('opening a session from the list with typed input asks first; Stay keeps both forms', async () => {
  const api = fakeSessionsApi();
  render(<SessionsPage connect={() => api} />);
  await user().type(screen.getByLabelText('Access token'), 'secret');
  await user().keyboard('{Enter}');
  const guide = await screen.findByRole('link', { name: 'Visitor guide' });
  const create = screen.getByRole('form', { name: 'New session' });
  const pack = screen.getByRole('form', { name: 'Import a package' });
  await user().type(within(create).getByLabelText('Title'), 'Unsent title');
  await user().type(within(pack).getByRole('textbox'), 'not yet');
  await user().click(guide);
  const prompt = screen.getByRole('alertdialog', { name: 'Leave with unsaved input?' });
  await user().click(within(prompt).getByRole('button', { name: 'Stay' }));
  expect(within(create).getByLabelText('Title')).toHaveValue('Unsent title');
  expect(within(pack).getByRole('textbox')).toHaveValue('not yet');
  expect(screen.queryByRole('tab', { name: 'Review' })).toBeNull();
  expect(api.calls.filter((c) => c.method === 'read')).toEqual([]);
  await user().click(guide);
  await user().click(screen.getByRole('button', { name: 'Discard and leave' }));
  expect(await screen.findByRole('tab', { name: 'Review' })).toBeInTheDocument();
  expect(writes(api)).toEqual([]);
});

async function index(api: Fake) {
  render(<SessionsPage connect={() => api} />);
  await user().type(screen.getByLabelText('Access token'), 'secret');
  await user().keyboard('{Enter}');
  await screen.findByRole('link', { name: 'Visitor guide' });
  return {
    create: screen.getByRole('form', { name: 'New session' }),
    pack: screen.getByRole('form', { name: 'Import a package' }),
  };
}

test('a session created with nothing typed in the import box opens at once', async () => {
  const { create } = await index(fakeSessionsApi());
  await user().type(within(create).getByLabelText('Title'), 'Sent title');
  // Watched for the whole run: a prompt that opened and closed again would fail too.
  let prompted = false;
  const watch = new MutationObserver(() => {
    if (document.querySelector('[role="alertdialog"]')) prompted = true;
  });
  watch.observe(document.body, { childList: true, subtree: true });
  await user().click(within(create).getByRole('button', { name: 'Create draft' }));
  expect(await screen.findByRole('tab', { name: 'Review' })).toBeInTheDocument();
  watch.disconnect();
  expect(prompted).toBe(false);
});

test('a session created while the import box holds text asks first; Stay lists it', async () => {
  const api = fakeSessionsApi();
  const { create, pack } = await index(api);
  await user().type(within(pack).getByRole('textbox'), 'not yet');
  await user().type(within(create).getByLabelText('Title'), 'Sent title');
  await user().click(within(create).getByRole('button', { name: 'Create draft' }));
  const prompt = await screen.findByRole('alertdialog', { name: 'Leave with unsaved input?' });
  // The sent title is not listed: only the import box still holds unsent text.
  expect(places()).toEqual(['Import a package']);
  await user().click(within(prompt).getByRole('button', { name: 'Stay' }));
  // Still on the index: the import text kept, the sent title cleared, the new session listed.
  expect(within(pack).getByRole('textbox')).toHaveValue('not yet');
  expect(within(create).getByLabelText('Title')).toHaveValue('');
  expect(await screen.findByRole('link', { name: 'Sent title' })).toBeInTheDocument();
  expect(api.calls.filter((c) => c.method === 'create')).toHaveLength(1);
  // Opening it from the list asks again (the import text is still typed); Discard opens it.
  await user().click(screen.getByRole('link', { name: 'Sent title' }));
  await user().click(screen.getByRole('button', { name: 'Discard and leave' }));
  expect(await screen.findByRole('tab', { name: 'Review' })).toBeInTheDocument();
});

test('a package imported while New session holds text asks first; Discard opens it', async () => {
  const api = fakeSessionsApi(museum({ role: 'owner' }));
  const { create, pack } = await index(api);
  const exported = await api.exportPackage('G1');
  await user().type(within(create).getByLabelText('Title'), 'Half typed');
  const box = within(pack).getByRole('textbox');
  await user().click(box);
  await user().paste(exported.replace('"id":"G1"', '"id":"G1-copy"'));
  await user().click(within(pack).getByRole('button', { name: 'Import package' }));
  const prompt = await screen.findByRole('alertdialog', { name: 'Leave with unsaved input?' });
  // The imported package is not listed: only New session still holds unsent text.
  expect(places()).toEqual(['New session']);
  await user().click(within(prompt).getByRole('button', { name: 'Discard and leave' }));
  expect(await screen.findByRole('tab', { name: 'Review' })).toBeInTheDocument();
});

/** Holds `api[method]` until the returned function is called; the call then goes through. */
function hold(api: Fake, method: 'create' | 'importPackage') {
  let release: () => void = () => undefined;
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  if (method === 'create') {
    const real = api.create.bind(api);
    api.create = async (...args) => {
      await held;
      return real(...args);
    };
  } else {
    const real = api.importPackage.bind(api);
    api.importPackage = async (...args) => {
      await held;
      return real(...args);
    };
  }
  return async () => {
    await act(async () => {
      release();
      await held;
    });
  };
}

/** A package of session G1 under another ID, ready to paste into the import box. */
async function copyOf(api: Fake) {
  return (await api.exportPackage('G1')).replace('"id":"G1"', '"id":"G1-copy"');
}

async function pasteInto(pack: HTMLElement, text: string) {
  await user().click(within(pack).getByRole('textbox'));
  await user().paste(text);
}

/** After Stay: still on the index, focus back on Disconnect, and the new session listed. */
async function stayedOnIndex(name: string, listed = 1) {
  const prompt = screen.getByRole('alertdialog', { name: 'Leave with unsaved input?' });
  await user().click(within(prompt).getByRole('button', { name: 'Stay' }));
  expect(screen.queryByRole('alertdialog')).toBeNull();
  expect(screen.queryByRole('tab', { name: 'Review' })).toBeNull();
  expect(screen.getByRole('button', { name: 'Disconnect' })).toHaveFocus();
  await vi.waitFor(() => {
    expect(screen.getAllByRole('link', { name })).toHaveLength(listed);
  });
}

test('a create answered while the leave prompt is open does not open the session behind it', async () => {
  const api = fakeSessionsApi();
  const { create } = await index(api);
  const release = hold(api, 'create');
  await user().type(within(create).getByLabelText('Title'), 'Held title');
  await user().click(within(create).getByRole('button', { name: 'Create draft' }));
  await user().click(screen.getByRole('button', { name: 'Disconnect' }));
  expect(places()).toEqual(['New session']);
  await release();
  // Accepted: its text is cleared and leaves the list; nothing navigated, the prompt still asks.
  expect(screen.getByRole('alertdialog')).toHaveTextContent('Nothing unsaved is left now');
  expect(screen.queryByRole('tab', { name: 'Review' })).toBeNull();
  await stayedOnIndex('Held title');
});

test('a create answered while the prompt is open, with the import box filled, keeps the question', async () => {
  const api = fakeSessionsApi(museum({ role: 'owner' }));
  const { create, pack } = await index(api);
  await pasteInto(pack, 'not yet');
  const release = hold(api, 'create');
  await user().type(within(create).getByLabelText('Title'), 'Held title');
  await user().click(within(create).getByRole('button', { name: 'Create draft' }));
  await user().click(screen.getByRole('button', { name: 'Disconnect' }));
  expect(places()).toEqual(['Import a package', 'New session']);
  await release();
  expect(places()).toEqual(['Import a package']);
  expect(screen.getAllByRole('alertdialog')).toHaveLength(1);
  await stayedOnIndex('Held title');
  expect(within(pack).getByRole('textbox')).toHaveValue('not yet');
});

test('an import answered while the leave prompt is open does not open the session behind it', async () => {
  const api = fakeSessionsApi(museum({ role: 'owner' }));
  const { pack } = await index(api);
  await pasteInto(pack, await copyOf(api));
  const release = hold(api, 'importPackage');
  await user().click(within(pack).getByRole('button', { name: 'Import package' }));
  await user().click(screen.getByRole('button', { name: 'Disconnect' }));
  expect(places()).toEqual(['Import a package']);
  await release();
  expect(screen.getByRole('alertdialog')).toHaveTextContent('Nothing unsaved is left now');
  expect(screen.queryByRole('tab', { name: 'Review' })).toBeNull();
  // The copy has the same title as the session it came from: both are listed.
  await stayedOnIndex(museum().title, 2);
});

test('an import answered while the prompt is open, with New session filled, keeps the question', async () => {
  const api = fakeSessionsApi(museum({ role: 'owner' }));
  const { create, pack } = await index(api);
  await user().type(within(create).getByLabelText('Title'), 'Half typed');
  await pasteInto(pack, await copyOf(api));
  const release = hold(api, 'importPackage');
  await user().click(within(pack).getByRole('button', { name: 'Import package' }));
  await user().click(screen.getByRole('button', { name: 'Disconnect' }));
  expect(places()).toEqual(['New session', 'Import a package']);
  await release();
  expect(places()).toEqual(['New session']);
  expect(screen.getAllByRole('alertdialog')).toHaveLength(1);
  // The copy has the same title as the session it came from: both are listed.
  await stayedOnIndex(museum().title, 2);
  expect(within(create).getByLabelText('Title')).toHaveValue('Half typed');
});

test('Discard and leave after a held create goes where the reader asked, not into what was made', async () => {
  const api = fakeSessionsApi();
  const { create, pack } = await index(api);
  await pasteInto(pack, 'not yet');
  const release = hold(api, 'create');
  await user().type(within(create).getByLabelText('Title'), 'Held title');
  await user().click(within(create).getByRole('button', { name: 'Create draft' }));
  // The reader asks to open a listed session instead.
  await user().click(screen.getByRole('link', { name: 'Visitor guide' }));
  await release();
  await user().click(screen.getByRole('button', { name: 'Discard and leave' }));
  expect(await screen.findByRole('tab', { name: 'Review' })).toBeInTheDocument();
  expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent('Visitor guide');
});

/** Changes the address to another session, as browser Back or an edited address does. */
async function goTo(hash: string) {
  await act(async () => {
    window.location.hash = hash;
    await new Promise((r) => setTimeout(r, 0));
  });
}

test('the address changing while the prompt is open keeps focus for Stay, and says the new destination', async () => {
  await open(fakeSessionsApi(museum(), museum({ id: 'G2', title: 'Shop guide' })));
  await typeComment();
  const all = screen.getByRole('button', { name: 'All sessions' });
  all.focus();
  await user().keyboard('{Enter}');
  const prompt = screen.getByRole('alertdialog', { name: 'Leave with unsaved input?' });
  expect(prompt).toHaveTextContent('Discard and leave goes to the session list.');
  await goTo('#session=G2');
  // One prompt, saying where Discard and leave goes now, and announced (polite).
  expect(screen.getAllByRole('alertdialog')).toHaveLength(1);
  expect(prompt).toHaveTextContent(
    'You asked to go somewhere else meanwhile: Discard and leave now goes to the linked session G2.',
  );
  expect(prompt.querySelector('[aria-live="polite"]')).toHaveTextContent('now goes to the linked');
  await user().click(within(prompt).getByRole('button', { name: 'Stay' }));
  // Focus is back on the control used before the prompt opened, not on the prompt's own button.
  expect(all).toHaveFocus();
  expect(window.location.hash).toBe('#session=G1');
  expect(screen.getByRole('heading', { level: 2, name: 'Visitor guide' })).toBeInTheDocument();
  expect(comment()).toHaveValue('Not sent yet');
});

test('the address changing while the prompt is open, then Discard and leave, opens the linked session', async () => {
  await open(fakeSessionsApi(museum(), museum({ id: 'G2', title: 'Shop guide' })));
  await typeComment();
  await user().click(screen.getByRole('button', { name: 'All sessions' }));
  await goTo('#session=G2');
  await user().click(screen.getByRole('button', { name: 'Discard and leave' }));
  expect(await screen.findByRole('heading', { level: 2, name: 'Shop guide' })).toBeInTheDocument();
  expect(screen.queryByRole('alertdialog')).toBeNull();
});

test('a request to leave when nothing is typed any more closes the prompt and leaves', async () => {
  await open(fakeSessionsApi(museum(), museum({ id: 'G2', title: 'Shop guide' })));
  await typeComment();
  await user().click(screen.getByRole('button', { name: 'All sessions' }));
  const box = comment();
  if (!box) throw new Error('no comment box');
  fireEvent.change(box, { target: { value: '' } });
  await goTo('#session=G2');
  expect(await screen.findByRole('heading', { level: 2, name: 'Shop guide' })).toBeInTheDocument();
  expect(screen.queryByRole('alertdialog')).toBeNull();
  expect(document.querySelector('[inert]')).toBeNull();
});

test('a save that lands behind the open prompt is said in the prompt, politely', async () => {
  const draft: Session = museum({
    state: 'draft',
    role: 'editor',
    content: { ...museum().content, items: [item('i1', 'Signs', { key: 'SIGNS' })] },
  });
  const api = fakeSessionsApi(draft);
  let land: () => void = () => undefined;
  const held = new Promise<void>((resolve) => {
    land = resolve;
  });
  const real = api.change.bind(api);
  api.change = async (...args) => {
    await held;
    return real(...args);
  };
  await open(api);
  await user().click(screen.getByRole('tab', { name: 'Backlog' }));
  const backlog = screen.getByRole('tabpanel', { name: 'Backlog' });
  await user().click(within(backlog).getByRole('button', { name: /^SIGNS · Signs/ }));
  await user().click(within(backlog).getByRole('button', { name: 'Edit item' }));
  const editor = within(backlog).getByRole('form', { name: 'Edit SIGNS' });
  await user().type(within(editor).getByLabelText('Title'), ' again');
  await user().click(within(editor).getByRole('button', { name: 'Save item' }));
  await user().click(screen.getByRole('button', { name: 'All sessions' }));
  const prompt = screen.getByRole('alertdialog');
  expect(prompt).not.toHaveTextContent('Behind this prompt');
  await act(async () => {
    land();
    await held;
  });
  await vi.waitFor(() => {
    expect(prompt.querySelector('[aria-live="polite"]')).toHaveTextContent(
      'Behind this prompt: Saved SIGNS',
    );
  });
});

type Kind = 'create' | 'importPackage';

/** Sends a held create or import from the index, with the other form typed if `other`. */
async function sendHeld(api: Fake, kind: Kind, other: boolean) {
  const { create, pack } = await index(api);
  if (kind === 'create') {
    if (other) await pasteInto(pack, 'not yet');
    const release = hold(api, 'create');
    await user().type(within(create).getByLabelText('Title'), 'Held title');
    await user().click(within(create).getByRole('button', { name: 'Create draft' }));
    return release;
  }
  if (other) await user().type(within(create).getByLabelText('Title'), 'Half typed');
  await pasteInto(pack, await copyOf(api));
  const release = hold(api, 'importPackage');
  await user().click(within(pack).getByRole('button', { name: 'Import package' }));
  return release;
}

const twoSessions = () =>
  fakeSessionsApi(museum({ role: 'owner' }), museum({ id: 'G2', title: 'Shop guide' }));

test.each<Kind>(['create', 'importPackage'])(
  'a held %s answered after the reader left for a link never opens what was made',
  async (kind) => {
    const api = twoSessions();
    const release = await sendHeld(api, kind, false);
    await goTo('#session=G2');
    await user().click(screen.getByRole('button', { name: 'Discard and leave' }));
    // The link's read waits behind the write in flight; the write's answer comes first.
    await release();
    expect(
      await screen.findByRole('heading', { level: 2, name: 'Shop guide' }),
    ).toBeInTheDocument();
    expect(window.location.hash).toBe('#session=G2');
    expect(screen.queryByRole('alertdialog')).toBeNull();
  },
);

test.each<Kind>(['create', 'importPackage'])(
  'a held %s answered after Discard and leave to a listed session asks nothing and leaves no prompt',
  async (kind) => {
    const api = twoSessions();
    const release = await sendHeld(api, kind, true);
    await user().click(screen.getByRole('link', { name: 'Shop guide' }));
    await user().click(screen.getByRole('button', { name: 'Discard and leave' }));
    await release();
    expect(
      await screen.findByRole('heading', { level: 2, name: 'Shop guide' }),
    ).toBeInTheDocument();
    expect(screen.queryByRole('alertdialog')).toBeNull();
    expect(document.querySelector('[inert]')).toBeNull();
    expect(window.location.hash).toBe('#session=G2');
  },
);

test.each<Kind>(['create', 'importPackage'])(
  'a held %s answered after Disconnect leaves the address alone, and what was made is listed later',
  async (kind) => {
    const api = fakeSessionsApi(museum({ role: 'owner' }));
    const release = await sendHeld(api, kind, false);
    await user().click(screen.getByRole('button', { name: 'Disconnect' }));
    await user().click(screen.getByRole('button', { name: 'Discard and leave' }));
    expect(await screen.findByRole('form', { name: 'Connect' })).toBeInTheDocument();
    const address = window.location.hash;
    await release();
    expect(window.location.hash).toBe(address);
    expect(window.location.hash).not.toContain('session=');
    // Connecting again shows the index, where what was made is listed, not the made session.
    await user().type(screen.getByLabelText('Access token'), 'secret');
    await user().keyboard('{Enter}');
    // Exactly: the made session once; an imported copy beside the session it came from.
    const [name, count] = kind === 'create' ? ['Held title', 1] : ['Visitor guide', 2];
    await vi.waitFor(() => {
      expect(screen.getAllByRole('link', { name })).toHaveLength(count);
    });
    expect(screen.queryByRole('tab', { name: 'Review' })).toBeNull();
  },
);

test('each link that replaces the destination is named in the prompt and announced', async () => {
  await open(
    fakeSessionsApi(
      museum(),
      museum({ id: 'G2', title: 'Shop guide' }),
      museum({ id: 'G3', title: 'Cafe guide' }),
      museum({ id: 'G4', title: 'Garden guide' }),
    ),
  );
  await typeComment();
  await goTo('#session=G2');
  const prompt = screen.getByRole('alertdialog', { name: 'Leave with unsaved input?' });
  const live = () => prompt.querySelector('[aria-live="polite"]');
  expect(live()).toHaveTextContent('Discard and leave goes to the linked session G2.');
  await goTo('#session=G3');
  expect(live()).toHaveTextContent('Discard and leave now goes to the linked session G3.');
  await goTo('#session=G4');
  expect(live()).toHaveTextContent('Discard and leave now goes to the linked session G4.');
  await user().click(within(prompt).getByRole('button', { name: 'Discard and leave' }));
  expect(
    await screen.findByRole('heading', { level: 2, name: 'Garden guide' }),
  ).toBeInTheDocument();
});

test('a save that fails behind the open prompt is said in it with what to do next', async () => {
  const draft: Session = museum({
    state: 'draft',
    role: 'editor',
    content: { ...museum().content, items: [item('i1', 'Signs', { key: 'SIGNS' })] },
  });
  const api = fakeSessionsApi(draft);
  let land: () => void = () => undefined;
  const held = new Promise<void>((resolve) => {
    land = resolve;
  });
  const real = api.change.bind(api);
  api.change = async (...args) => {
    await held;
    return real(...args);
  };
  await open(api);
  await user().click(screen.getByRole('tab', { name: 'Backlog' }));
  const backlog = screen.getByRole('tabpanel', { name: 'Backlog' });
  await user().click(within(backlog).getByRole('button', { name: /^SIGNS · Signs/ }));
  await user().click(within(backlog).getByRole('button', { name: 'Edit item' }));
  const editor = within(backlog).getByRole('form', { name: 'Edit SIGNS' });
  await user().type(within(editor).getByLabelText('Title'), ' again');
  api.failNext(
    new Refusal(
      500,
      'Unexpected error. Error id: 7c1e',
      'Try again; if it persists, tell the operator.',
    ),
    'change',
  );
  await user().click(within(editor).getByRole('button', { name: 'Save item' }));
  await user().click(screen.getByRole('button', { name: 'All sessions' }));
  const prompt = screen.getByRole('alertdialog');
  await act(async () => {
    land();
    await held;
  });
  await vi.waitFor(() => {
    expect(prompt.querySelector('[aria-live="polite"]')).toHaveTextContent(
      'Behind this prompt: Not saved: Unexpected error. Error id: 7c1e. Try again; if it persists, tell the operator.',
    );
  });
  expect(prompt).toHaveTextContent('Your input is kept');
});

test('a prompt opened by the index’s own answer does not repeat that answer as news', async () => {
  const api = fakeSessionsApi(museum({ role: 'owner' }));
  const { create, pack } = await index(api);
  await user().type(within(create).getByLabelText('Title'), 'Half typed');
  await pasteInto(pack, await copyOf(api));
  await user().click(within(pack).getByRole('button', { name: 'Import package' }));
  // The import landed ("Package imported"), and its answer asked about New session.
  const prompt = await screen.findByRole('alertdialog', { name: 'Leave with unsaved input?' });
  expect(prompt).not.toHaveTextContent('Behind this prompt');
});

test('Disconnect while the token is refused still asks before discarding typed text', async () => {
  const api = await open();
  await typeComment();
  api.failNext(new Refusal(401, 'Not authenticated', 'Send a valid bearer token.'), 'read');
  await user().click(screen.getByRole('button', { name: 'Reload' }));
  await screen.findByRole('region', { name: 'Reconnect' });
  await user().click(screen.getByRole('button', { name: 'Disconnect' }));
  const prompt = screen.getByRole('alertdialog', { name: 'Leave with unsaved input?' });
  await user().click(within(prompt).getByRole('button', { name: 'Stay' }));
  expect(comment()).toHaveValue('Not sent yet');
  await user().click(screen.getByRole('button', { name: 'Disconnect' }));
  await user().click(screen.getByRole('button', { name: 'Discard and leave' }));
  expect(screen.getByRole('form', { name: 'Connect' })).toBeInTheDocument();
  expect(writes(api)).toEqual([]);
});

/** Holds the next `read` until the returned function is called. */
function holdRead(api: Fake) {
  let release: () => void = () => undefined;
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  const real = api.read.bind(api);
  api.read = async (...args) => {
    api.read = real;
    await held;
    return real(...args);
  };
  return async () => {
    await act(async () => {
      release();
      await held;
    });
  };
}

test('a listed session read after the reader went elsewhere is not opened', async () => {
  const api = twoSessions();
  const { create } = await index(api);
  await user().type(within(create).getByLabelText('Title'), 'Half typed');
  const release = holdRead(api);
  await user().click(screen.getByRole('link', { name: 'Visitor guide' }));
  await user().click(screen.getByRole('button', { name: 'Discard and leave' }));
  // While that read is held, the address moves to another session; the reader confirms again.
  await goTo('#session=G2');
  await user().click(screen.getByRole('button', { name: 'Discard and leave' }));
  await release();
  expect(await screen.findByRole('heading', { level: 2, name: 'Shop guide' })).toBeInTheDocument();
  expect(window.location.hash).toBe('#session=G2');
});

test('a chosen session that cannot be read sends the list to be read again', async () => {
  const api = fakeSessionsApi();
  await index(api);
  // Made elsewhere meanwhile: shown only once the list is read again.
  await api.create({ title: 'Made elsewhere', cards: [] }, 'elsewhere-key');
  api.failNext(new Refusal(500, 'Unexpected error. Error id: 7c1e', 'Try again.'), 'read');
  await user().click(screen.getByRole('link', { name: 'Visitor guide' }));
  expect(await screen.findByRole('link', { name: 'Made elsewhere' })).toBeInTheDocument();
  expect(screen.queryByRole('tab', { name: 'Review' })).toBeNull();
  // Why the session did not open stays in view across that refresh, with what to do.
  expect(screen.getByText(/Not loaded: Unexpected error/)).toBeInTheDocument();
});

test('a link whose address is not a valid identifier is not echoed in the prompt', async () => {
  await open();
  await typeComment();
  await goTo('#session=bad%20id');
  const prompt = await screen.findByRole('alertdialog', { name: 'Leave with unsaved input?' });
  expect(prompt).toHaveTextContent('Discard and leave goes to the linked session.');
  expect(prompt).not.toHaveTextContent('bad id');
});

test('a held listed session that opens while a second prompt is open closes it', async () => {
  const api = twoSessions();
  const { create } = await index(api);
  await user().type(within(create).getByLabelText('Title'), 'Half typed');
  const release = holdRead(api);
  await user().click(screen.getByRole('link', { name: 'Visitor guide' }));
  await user().click(screen.getByRole('button', { name: 'Discard and leave' }));
  // The index is still in view while the read is held, and asks again for another link.
  await user().click(screen.getByRole('link', { name: 'Shop guide' }));
  expect(screen.getByRole('alertdialog')).toBeInTheDocument();
  await release();
  expect(
    await screen.findByRole('heading', { level: 2, name: 'Visitor guide' }),
  ).toBeInTheDocument();
  expect(screen.queryByRole('alertdialog')).toBeNull();
  expect(document.querySelector('[inert]')).toBeNull();
});

test('Stay keeps a held create: its answer then opens the made session', async () => {
  const api = fakeSessionsApi(museum({ role: 'owner' }));
  const release = await sendHeld(api, 'create', false);
  await user().click(screen.getByRole('button', { name: 'Disconnect' }));
  await user().click(screen.getByRole('button', { name: 'Stay' }));
  await release();
  expect(await screen.findByRole('heading', { level: 2, name: 'Held title' })).toBeInTheDocument();
  expect(screen.queryByRole('form', { name: 'Connect' })).toBeNull();
});

test('a list refresh after a failed open that answers after Next page does not put the earlier page back', async () => {
  const api = fakeSessionsApi(
    museum(),
    museum({ id: 'G2', title: 'Shop guide' }),
    museum({ id: 'G3', title: 'Cafe guide' }),
  );
  await index(api);
  const first = screen.getAllByRole('link').map((a) => a.textContent);
  api.failNext(new Refusal(500, 'Unexpected error. Error id: 7c1e', 'Try again.'), 'read');
  let release: () => void = () => undefined;
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  const list = api.list.bind(api);
  api.list = async (...args) => {
    api.list = list;
    await held;
    return list(...args);
  };
  await user().click(screen.getByRole('link', { name: 'Visitor guide' }));
  await screen.findByText(/Not loaded: Unexpected error/);
  await user().click(screen.getByRole('button', { name: 'Next page' }));
  await screen.findByRole('button', { name: 'Previous page', hidden: false });
  await vi.waitFor(() => {
    expect(screen.getByRole('button', { name: 'Previous page' })).toBeEnabled();
  });
  const second = screen.getAllByRole('link').map((a) => a.textContent);
  await act(async () => {
    release();
    await held;
  });
  await new Promise((r) => setTimeout(r, 0));
  // Still the page the reader moved to.
  expect(screen.getAllByRole('link').map((a) => a.textContent)).toEqual(second);
  expect(second).not.toEqual(first);
});
