// The web half of the backlog journey (issue 11 AC4, issue 12 AC1 and AC4), steps J1 to J11 as in
// python/tests/test_review_journey.py, over the same museum package fixture: import, add a child
// in the editor, an edit from another client that keeps every other field, a reparent, a task
// toggled by index and line, publish, a private note and answers, sign-off with exceptions, the
// next revision that leaves the edited item's answer stale and the other current (the fake
// computes impacts as the server does), then the package round-trip into a fresh store with the
// private note left behind.
//
// Keyboard alone (issue 11 AC4): every control is reached by pressing Tab until it has focus (so
// it must be in the tab order) and used with Enter, Space, arrows or typed keys; no pointer event
// is sent. The one stand-in is a native <select>, which jsdom cannot drive by keyboard: it is
// reached by Tab and then changed by the change event a browser fires on arrow keys.
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, expect, test, vi } from 'vitest';

import fixture from '../../../../../python/tests/modules/sessions/fixtures/museum_package.json';
import type { Item, Session } from '../domain/schemas.ts';
import type { Fake } from '../test/fakeSessionsApi.ts';
import { fakeSessionsApi } from '../test/fakeSessionsApi.ts';
import { SessionsPage } from './SessionsPage.tsx';
import { user } from '../test/user.ts';

const TITLE = 'Spring opening backlog';
const NOTE = 'Private: ask the studio about Sundays.';

afterEach(() => {
  window.history.replaceState(null, '', '#');
  vi.restoreAllMocks();
});

function empty(): Fake {
  const api = fakeSessionsApi();
  api.sessions.clear();
  return api;
}

/** Press Tab until `el` has focus: it fails if `el` is not in the tab order. */
async function reach(el: HTMLElement) {
  for (let i = 0; i < 800; i++) {
    if (document.activeElement === el) return;
    await user().tab();
  }
  throw new Error(`not reachable with Tab: ${el.outerHTML.slice(0, 80)}`);
}
/** Reach `el` and activate it: Space for a checkbox, Enter for anything else. */
async function press(el: HTMLElement) {
  await reach(el);
  await user().keyboard(el instanceof HTMLInputElement && el.type === 'checkbox' ? ' ' : '{Enter}');
}
/** Reach a field and type into it, key by key. */
async function typeIn(el: HTMLElement, keys: string) {
  await reach(el);
  await user().keyboard(keys);
}
/** Reach a native select; jsdom cannot change one by keyboard, so send the browser's change. */
async function pick(el: HTMLElement, value: string) {
  await reach(el);
  fireEvent.change(el, { target: { value } });
}
const button = (name: string | RegExp) => screen.getByRole('button', { name });
/** The shown item's New parent box (each visited item stays mounted, hidden). */
const parentBox = () =>
  within(screen.getByRole('complementary', { name: /^Actions for / })).getByLabelText('New parent');
/** Every string and number a value holds, however deeply (keys of objects included). */
function leaves(value: unknown): string[] {
  if (typeof value === 'string') return value ? [value] : [];
  if (typeof value === 'number') return [String(value)];
  if (Array.isArray(value)) return value.flatMap(leaves);
  if (value && typeof value === 'object') {
    return Object.entries(value).flatMap(([k, v]) => [k, ...leaves(v)]);
  }
  return [];
}
/** Open a workspace tab the tablist way: Tab to the selected tab, then arrow to `name`. */
async function tab(name: string) {
  const tabs = screen.getAllByRole('tab');
  const selected = tabs.find((t) => t.getAttribute('aria-selected') === 'true');
  if (!selected) throw new Error('no selected tab');
  await reach(selected);
  for (let i = 0; i < tabs.length && document.activeElement?.textContent !== name; i++) {
    await user().keyboard('{ArrowRight}');
  }
  expect(screen.getByRole('tab', { name })).toHaveAttribute('aria-selected', 'true');
}

async function connect(api: Fake) {
  render(<SessionsPage connect={() => api} />);
  await typeIn(screen.getByLabelText('Access token'), 'demo-token{Enter}');
}

async function importPack(text: string) {
  const form = await screen.findByRole('form', { name: 'Import a package' });
  await reach(within(form).getByLabelText('Portable package (JSON)'));
  await user().paste(text);
  await press(within(form).getByRole('button', { name: 'Import package' }));
  await screen.findByRole('heading', { level: 2, name: TITLE });
}

const current = (api: Fake): Session => {
  const s = api.sessions.get('museum');
  if (!s) throw new Error('no session');
  return s;
};
const found = (api: Fake, id: string): Item => {
  const i = current(api).content.items.find((x) => x.id === id);
  if (!i) throw new Error(`no item ${id}`);
  return i;
};
const click = (name: string | RegExp) => press(button(name));
const reload = async () => {
  await click('Reload');
  await screen.findByRole('heading', { level: 2, name: TITLE });
};
/** Another client (the agent, or a teammate) acts on the server directly, as the fake's actor. */
const as = (api: Fake, role: string, id: string) => {
  api.sessions.set('museum', { ...current(api), role, actor: { id, kind: 'human' } });
};

test('the backlog journey J1-J11: import, edit, reparent, toggle, review, sign and package', async () => {
  const api = empty();
  await connect(api);

  // J1 · The owner imports the published package, adds the reviewer and opens a draft.
  await importPack(JSON.stringify(fixture));
  expect(current(api).content.items.map((i) => i.id)).toEqual([
    'epic-guide',
    'task-record',
    'task-kiosk',
  ]);
  as(api, 'owner', 'ada.owner');
  const member = { action: 'member', data: { id: 'cleo.reviewer', role: 'reviewer' } };
  await api.change('museum', { version: current(api).version, retry_key: 'm' }, member);
  await reload();
  await tab('Handover');
  await click('Start a new revision');
  await vi.waitFor(() => {
    expect(current(api).state).toBe('draft');
  });

  // Still J1: every field of every imported item is on the page, read from the page: each value the
  // fixture holds (the body is rendered, so its text is checked as shown), each item's rolled-up
  // totals, the evidence it cites as its reference, and the backlog report.
  await tab('Backlog');
  for (const given of fixture.content.items) {
    await click(new RegExp(`^${given.key} · `));
    const region = screen.getByRole('region', { name: `Item ${given.key}` });
    const shown = region.textContent;
    for (const [field, value] of Object.entries(given)) {
      if (field === 'body' || field === 'discussion') continue;
      for (const leaf of leaves(value)) {
        expect(shown, `${given.key} ${field}: ${leaf}`).toContain(leaf);
      }
    }
    for (const text of leaves(given.discussion.map((d) => d.text))) expect(shown).toContain(text);
    for (const id of given.evidence) {
      const ref = fixture.content.references.find((r) => r.id === id);
      expect(shown).toContain(`${id} · ${ref?.title ?? ''}`);
    }
    const totals = current(api).report.items[given.id]?.totals;
    expect(shown).toContain(
      `${String(totals?.items)} items · ${String(totals?.minutes)} minutes · ${String(totals?.tokens)} tokens`,
    );
  }
  const report = screen.getByRole('region', { name: 'Backlog report' });
  const { totals } = current(api).report;
  expect(report).toHaveTextContent(
    `Total${String(totals.items)} items · ${String(totals.minutes)} minutes · ${String(totals.tokens)} tokens`,
  );
  for (const d of current(api).report.diagnostics) expect(report).toHaveTextContent(d);
  for (const m of Object.keys(current(api).report.milestones)) {
    expect(report).toHaveTextContent(`Milestone ${m}`);
  }

  // J2 · The owner adds GUIDE-3 in the editor, then puts it under the epic.
  await tab('Backlog');
  await click('New item');
  const form = screen.getByRole('form', { name: 'New item' });
  await typeIn(within(form).getByLabelText('Display key'), 'GUIDE-3');
  await pick(within(form).getByLabelText('Kind'), 'task');
  await typeIn(within(form).getByLabelText('Title'), 'Signs for the east wing');
  await typeIn(
    within(form).getByLabelText('Markdown source'),
    '- [[ ] Draft the sign text{Enter}- [[ ] Print the signs',
  );
  await typeIn(within(form).getByLabelText('Scope'), 'Entrance and room 3');
  await typeIn(within(form).getByLabelText(/^Labels/), 'east wing');
  await typeIn(within(form).getByLabelText(/^Acceptance criteria/), 'Signs match the guide');
  await press(within(form).getByRole('button', { name: 'Save item' }));
  await screen.findByText('Item added');
  const signs = current(api).content.items.at(-1);
  if (!signs) throw new Error('not added');
  await click(/GUIDE-3 · Signs for the east wing/);
  await pick(parentBox(), 'epic-guide');
  await click('Move item');
  await vi.waitFor(() => {
    expect(screen.getByText('Item moved')).toBeInTheDocument();
  });
  expect(found(api, 'epic-guide').children).toContain(signs.id);

  // J3 · Another client edits only the title and owner; every other field survives.
  const before = found(api, signs.id);
  const patch = {
    action: 'patch_item',
    data: { id: signs.id, title: 'Signs (draft)', owner: 'x' },
  };
  await api.change('museum', { version: current(api).version, retry_key: 'p' }, patch);
  await reload();
  const after = found(api, signs.id);
  expect({ ...after, title: before.title, owner: before.owner }).toEqual(before);
  expect(screen.getByRole('region', { name: 'Item GUIDE-3' })).toHaveTextContent(
    'Entrance and room 3',
  );

  // J4 · Reparent under GUIDE-1: one parent, both sides updated.
  await pick(parentBox(), 'task-record');
  await click('Move item');
  await vi.waitFor(() => {
    expect(screen.getByText('Item moved')).toBeInTheDocument();
  });
  expect(found(api, 'task-record').children).toContain(signs.id);
  expect(found(api, 'epic-guide').children).not.toContain(signs.id);

  // J5 · Tick the second task: the toggle names its index and its line.
  await press(screen.getByRole('checkbox', { name: 'Print the signs' }));
  await screen.findByText('Task updated');
  expect(api.calls.filter((c) => c.method === 'change').at(-1)?.args[2]).toEqual({
    action: 'toggle_task',
    data: { id: signs.id, index: 1, line: '- [ ] Print the signs' },
  });
  expect(found(api, signs.id).body).toBe('- [ ] Draft the sign text\n- [x] Print the signs');

  // J6 · Publish; the reviewer keeps a private note on GUIDE-3 and accepts it, and GUIDE-1 too.
  await tab('Handover');
  await click(/^Publish revision \d+ for review$/);
  await vi.waitFor(() => {
    expect(current(api).state).toBe('published');
  });
  as(api, 'reviewer', 'cleo.reviewer');
  await reload();
  await tab('Backlog');
  await click(/GUIDE-3 · Signs \(draft\)/);
  const panel = screen.getByRole('complementary', { name: 'Feedback on GUIDE-3' });
  await typeIn(within(panel).getByLabelText('Comment on GUIDE-3'), NOTE);
  await press(within(panel).getByLabelText('Private note (only you see it)'));
  await press(within(panel).getByRole('button', { name: 'Post comment' }));
  await screen.findByText(/posted/i);
  await press(within(panel).getByRole('button', { name: 'accept' }));
  await screen.findByText('Saved accept for GUIDE-3');
  await click(/^GUIDE-1 · /);
  const record = screen.getByRole('complementary', { name: 'Feedback on GUIDE-1' });
  await press(within(record).getByRole('button', { name: 'accept' }));
  await screen.findByText('Saved accept for GUIDE-1');

  // J7 · The reviewer signs, owning an exception for each blocker the readiness lists.
  await tab('Handover');
  const revision = current(api).revision;
  const sign = await screen.findByRole('button', { name: `Sign revision ${String(revision)}` });
  for (const box of screen.getAllByRole('checkbox', {
    name: /Sign with an owned exception for /,
  })) {
    await press(box);
  }
  for (const group of screen.getAllByRole('group', { name: /^Exception for / })) {
    await typeIn(within(group).getByLabelText('Why it is acceptable now'), 'Tracked.');
    await pick(within(group).getByLabelText('Due by'), '2026-03-01');
    await typeIn(within(group).getByLabelText('Scope'), 'Spring opening');
  }
  await press(sign);
  await screen.findByText(`Signed revision ${String(revision)}`);

  // J7b · A second reviewer sees the earlier exceptions unapproved: changing nothing cannot sign;
  // approving each one themselves does, and only what they approved is sent.
  const excepted = api.calls.filter((c) => c.method === 'sign').at(-1)?.args[3];
  expect(Array.isArray(excepted) && excepted.length > 0).toBe(true);
  as(api, 'reviewer', 'dev.reader');
  await reload();
  await tab('Handover');
  const earlier = await screen.findByRole('list', { name: 'Earlier exceptions' });
  const second = screen.getByRole('button', { name: `Sign revision ${String(revision)}` });
  expect(second).toBeDisabled();
  for (const box of within(earlier).getAllByRole('checkbox', {
    name: /I approve this exception/,
  })) {
    await press(box);
  }
  expect(second).toBeEnabled();
  await press(second);
  await vi.waitFor(() => {
    expect(current(api).feedback.signatures.map((g) => g.actor.id)).toEqual([
      'cleo.reviewer',
      'dev.reader',
    ]);
  });

  // J8 · The owner starts the next revision, edits only GUIDE-3's scope and publishes it.
  as(api, 'owner', 'ada.owner');
  await reload();
  await tab('Handover');
  await click('Start a new revision');
  await screen.findByText('New draft revision started');
  await tab('Backlog');
  await click(/^GUIDE-3 · Signs \(draft\)/);
  await click('Edit item');
  const edit = screen.getByRole('form', { name: 'Edit GUIDE-3' });
  await typeIn(within(edit).getByLabelText('Scope'), ', and the lift');
  await press(within(edit).getByRole('button', { name: 'Save item' }));
  await screen.findByText('Saved GUIDE-3');
  const scope = found(api, signs.id).scope;
  expect(scope).not.toBe('Entrance and room 3');
  await tab('Handover');
  await click(/^Publish revision \d+ for review$/);
  await vi.waitFor(() => {
    expect(current(api).revision).toBe(revision + 1);
  });

  // J9 · The reviewer reads it back: GUIDE-3's answer is from the earlier revision and asks for a
  // review again, with the scope before and after; GUIDE-1, unchanged, keeps its current answer.
  as(api, 'reviewer', 'cleo.reviewer');
  await reload();
  await tab('Backlog');
  await click(/^GUIDE-3 · Signs \(draft\)/);
  const stale = screen.getByRole('complementary', { name: 'Feedback on GUIDE-3' });
  expect(stale).toHaveTextContent(`Earlier answer (R${String(revision)}, by you): accept`);
  const item = screen.getByRole('region', { name: 'Item GUIDE-3' });
  expect(item).toHaveTextContent(scope);
  expect(item).toHaveTextContent('Entrance and room 3');
  await click(/^GUIDE-1 · /);
  expect(screen.getByRole('complementary', { name: 'Feedback on GUIDE-1' })).toHaveTextContent(
    'Your answer: accept',
  );
  expect(
    current(api)
      .feedback.impacts.map((i) => [i.item_id, i.status])
      .sort(),
  ).toEqual(
    expect.arrayContaining([
      [signs.id, 'needs_review'],
      ['task-record', 'current'],
    ]),
  );

  // J10 · The owner's package: shared work only, and it imports into a fresh store whole.
  as(api, 'owner', 'ada.owner');
  await reload();
  const blobs: Blob[] = [];
  vi.spyOn(URL, 'createObjectURL').mockImplementation((blob) => {
    if (blob instanceof Blob) blobs.push(blob);
    return 'blob:pack';
  });
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined);
  await tab('Handover');
  await click('Export portable package');
  await vi.waitFor(() => {
    expect(blobs).toHaveLength(1);
  });
  const packed = await (blobs[0] ?? new Blob()).text();
  // J11 · The reviewer's private note travels nowhere.
  expect(packed).not.toContain(NOTE);
  const kept = current(api).content.items;
  cleanup();
  window.history.replaceState(null, '', '#');
  const fresh = empty();
  await connect(fresh);
  await importPack(packed);
  // Whole items: every field, metadata and source alike, survives the round trip.
  expect(current(fresh).content.items).toEqual(kept);
  expect(JSON.stringify(current(fresh))).not.toContain(NOTE);
  // A long journey: hundreds of Tab presses, each its own call so that every stop is checked, and
  // each call still waits one real timer tick. Measured 2026-12-24 beside the full suite: 4.0-4.4 s
  // with the host at load 25-35, 12-20 s expected at load 170. The limit is ten times the first;
  // a hang costs one minute.
}, 60_000);
