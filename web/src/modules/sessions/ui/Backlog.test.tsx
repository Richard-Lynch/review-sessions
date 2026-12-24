import { render, screen, within } from '@testing-library/react';
import { expect, test, vi } from 'vitest';

import type { Session } from '../domain/schemas.ts';
import { Refusal } from '../ports/SessionsApi.ts';
import { fakeSessionsApi } from '../test/fakeSessionsApi.ts';
import { EDITOR, item, museum } from '../test/museum.ts';
import { Backlog } from './Backlog.tsx';
import { Harness } from './Harness.tsx';
import { user } from '../test/user.ts';

const EPIC_BODY = [
  '# Visitor guide epic',
  '- [ ] Draft the route',
  '- [x] Check the hours',
  '<img src="https://example.org/track.png" onerror="alert(1)">',
].join('\n');

/** The #14-style fixture: an epic with two children, one dependency and a quality report. */
function epic(state = 'draft', role = 'editor'): Session {
  return museum({
    state,
    role,
    content: {
      title: 'Visitor guide backlog',
      cards: [],
      references: [],
      items: [
        item('e1', 'Visitor guide', {
          key: 'EPIC',
          kind: 'epic',

          body: EPIC_BODY,
          children: ['c1', 'c2'],
          labels: ['guide'],
        }),
        item('c1', 'Route copy', {
          key: 'ROUTE',

          blockers: ['c2'],
          tokens: 1200,
          minutes: 30,
        }),
        item('c2', 'Hours copy', { key: 'HOURS' }),
      ],
    },
    report: {
      items: {
        e1: {
          score: 85,
          criteria: [
            { id: 'C1', name: 'Destination', pass: true, evidence: 'museum/guide' },
            { id: 'C2', name: 'Milestone', pass: false, evidence: 'No milestone set' },
          ],
          missing: ['milestone'],
          parent: null,
          totals: { items: 3, minutes: 30, tokens: 1200 },
        },
        c1: {
          score: 70,
          criteria: [],
          missing: [],
          parent: 'e1',
          totals: { items: 1, minutes: 30, tokens: 1200 },
        },
      },
      totals: { items: 3, minutes: 30, tokens: 1200 },
      milestones: {},
      diagnostics: [],
    },
  });
}

function show(session: Session = epic()) {
  const api = fakeSessionsApi(session);
  render(<Harness api={api} initial={session} View={Backlog} />);
  return api;
}

const choose = (name: RegExp) => user().click(screen.getByRole('button', { name }));

test('the list, search and reset agree on the items shown', async () => {
  show();
  expect(screen.getByRole('heading', { name: 'Backlog · 3 of 3 items' })).toBeInTheDocument();
  await user().type(screen.getByRole('searchbox', { name: 'Search the backlog' }), 'route copy');
  expect(screen.getByRole('heading', { name: 'Backlog · 1 of 3 items' })).toBeInTheDocument();
  await user().click(screen.getByRole('button', { name: 'Reset backlog view' }));
  expect(screen.getByRole('heading', { name: 'Backlog · 3 of 3 items' })).toBeInTheDocument();
});

test('hierarchy and dependency views list the same relationships as text', async () => {
  show();
  await user().click(screen.getByRole('button', { name: 'Hierarchy' }));
  expect(
    screen.getByRole('list', { name: 'Parents and children: relationships' }),
  ).toHaveTextContent('EPIC · Visitor guide contains ROUTE · Route copy');
  await user().click(screen.getByRole('button', { name: 'Dependencies' }));
  const deps = screen.getByRole('list', { name: 'Dependencies: relationships' });
  expect(deps).toHaveTextContent('ROUTE · Route copy is blocked by HOURS · Hours copy');
  await user().click(
    within(screen.getByRole('list', { name: 'Dependencies: nodes' })).getByRole('button', {
      name: 'HOURS · Hours copy',
    }),
  );
  expect(screen.getByRole('region', { name: 'Item HOURS' })).toBeInTheDocument();
});

test('details show the safe preview, the score breakdown and the parent', async () => {
  show();
  await choose(/EPIC · Visitor guide/);
  const details = screen.getByRole('region', { name: 'Item EPIC' });
  expect(within(details).getByText('Visitor guide epic')).toBeInTheDocument();
  // The supplied HTML is shown as text, never as an element.
  expect(details.querySelector('img')).toBeNull();
  expect(within(details).getByText(/<img src=/)).toBeInTheDocument();
  expect(within(details).getByText('Quality score 85%')).toBeInTheDocument();
  expect(details).toHaveTextContent('Missing · C2 Milestone · No milestone set');
  expect(details).toHaveTextContent('ParentNone');
  await choose(/ROUTE · Route copy/);
  expect(screen.getByRole('region', { name: 'Item ROUTE' })).toHaveTextContent(
    'ParentEPIC · Visitor guide',
  );
  expect(screen.getByRole('region', { name: 'Item ROUTE' })).toHaveTextContent(
    'S · 1200 tokens · 30 minutes',
  );
});

test('toggling one task sends its index and line and leaves the rest of the text', async () => {
  const api = show();
  await choose(/EPIC · Visitor guide/);
  await user().click(screen.getByRole('checkbox', { name: 'Draft the route' }));
  await screen.findByText('Task updated');
  expect(api.calls.at(-1)?.args[2]).toEqual({
    action: 'toggle_task',
    data: { id: 'e1', index: 0, line: '- [ ] Draft the route' },
  });
  const body = api.sessions.get('G1')?.content.items[0]?.body;
  expect(body).toBe(EPIC_BODY.replace('- [ ] Draft', '- [x] Draft'));
  expect(screen.getByRole('checkbox', { name: 'Draft the route' })).toBeChecked();
});

test('reparenting a child shows the affected records before and after', async () => {
  const api = show();
  await choose(/HOURS · Hours copy/);
  await user().selectOptions(screen.getByLabelText('New parent'), 'c1');
  await user().click(screen.getByRole('button', { name: 'Move item' }));
  await screen.findByText('Item moved');
  expect(api.calls.at(-1)?.args[2]).toEqual({
    action: 'link',
    data: { id: 'c1', relation: 'children', target: 'c2' },
  });
  const compare = screen.getByRole('region', { name: 'Affected records' });
  expect(compare).toHaveTextContent('EPIC · Visitor guidechildren["c1","c2"]["c1"]');
  expect(compare).toHaveTextContent('ROUTE · Route copychildren[]["c2"]');
  await user().click(screen.getByRole('button', { name: 'Close comparison' }));
  expect(screen.queryByRole('region', { name: 'Affected records' })).toBeNull();
});

test('the editor sends only changed fields, previews safely and keeps input on conflict', async () => {
  const api = show();
  await choose(/ROUTE · Route copy/);
  await user().click(screen.getByRole('button', { name: 'Edit item' }));
  const form = screen.getByRole('form', { name: 'Edit ROUTE' });
  const title = within(form).getByLabelText('Title');
  await user().clear(title);
  await user().type(title, 'Route copy, step free');
  await user().clear(within(form).getByLabelText('Agent tokens'));
  await user().type(
    within(form).getByLabelText('Acceptance criteria (one per line)'),
    'Lift named{Enter}Map optional',
  );
  await user().type(within(form).getByLabelText('Labels (comma separated)'), 'copy, access');
  await user().type(
    within(form).getByLabelText('Markdown source'),
    '**Lift** <script>x()</script>',
  );
  await user().click(within(form).getByRole('button', { name: 'Preview' }));
  expect(within(form).getByLabelText('Preview')).toHaveTextContent('**Lift** <script>x()</script>');
  expect(form.querySelector('script')).toBeNull();
  await user().click(within(form).getByRole('button', { name: 'Edit source' }));

  api.failNext(new Refusal(409, 'The item changed', 'Reload and compare.'), 'change');
  await user().click(within(form).getByRole('button', { name: 'Save item' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('The item changed');
  expect(within(form).getByLabelText('Title')).toHaveValue('Route copy, step free');
  expect(within(form).getByLabelText('Markdown source')).toHaveValue(
    '**Lift** <script>x()</script>',
  );

  await user().click(within(form).getByRole('button', { name: 'Save item' }));
  await screen.findByText('Saved ROUTE');
  expect(api.calls.at(-1)?.args[2]).toEqual({
    action: 'patch_item',
    data: {
      id: 'c1',
      title: 'Route copy, step free',
      tokens: null,
      acceptance: ['Lift named', 'Map optional'],
      labels: ['copy', 'access'],
      body: '**Lift** <script>x()</script>',
    },
  });
  expect(screen.queryByRole('form', { name: 'Edit ROUTE' })).toBeNull();
});

test('an unchanged editor closes without a request; cancel closes too', async () => {
  const api = show();
  await choose(/HOURS · Hours copy/);
  await user().click(screen.getByRole('button', { name: 'Edit item' }));
  await user().click(screen.getByRole('button', { name: 'Save item' }));
  expect(screen.queryByRole('form', { name: 'Edit HOURS' })).toBeNull();
  await user().click(screen.getByRole('button', { name: 'Edit item' }));
  await user().click(screen.getByRole('button', { name: 'Cancel' }));
  expect(api.calls.some((c) => c.method === 'change')).toBe(false);
});

test('a new item, archive and restore, and a discussion post', async () => {
  const api = show();
  await user().click(screen.getByRole('button', { name: 'New item' }));
  const form = screen.getByRole('form', { name: 'New item' });
  await user().type(within(form).getByLabelText('Title'), 'Signage');
  await user().type(within(form).getByLabelText('Active minutes'), '15');
  await user().click(within(form).getByRole('button', { name: 'Save item' }));
  await screen.findByText('Item added');
  expect(screen.getByRole('heading', { name: 'Backlog · 4 of 4 items' })).toBeInTheDocument();
  expect(api.calls.at(-1)?.args[2]).toMatchObject({
    action: 'add_item',
    data: { title: 'Signage', minutes: 15 },
  });

  await choose(/HOURS · Hours copy/);
  await user().click(screen.getByRole('button', { name: 'Archive item' }));
  await screen.findByText('Item archived');
  await user().click(screen.getByRole('button', { name: 'Restore item' }));
  await screen.findByText('Item restored');

  await user().type(
    screen.getByLabelText('Add to the shared discussion'),
    'Confirm with the front desk.',
  );
  await user().click(screen.getByRole('button', { name: 'Post to discussion' }));
  await screen.findByText('Posted to the discussion');
  expect(screen.getByRole('region', { name: 'Item HOURS' })).toHaveTextContent(
    'Confirm with the front desk.',
  );
  expect(screen.getByLabelText('Add to the shared discussion')).toHaveValue('');
});

test('a published backlog is read-only', async () => {
  show(epic('published'));
  expect(screen.queryByRole('button', { name: 'New item' })).toBeNull();
  await choose(/EPIC · Visitor guide/);
  expect(screen.getByText(/This revision is frozen/)).toBeInTheDocument();
  expect(screen.getByRole('checkbox', { name: 'Draft the route' })).toBeDisabled();
});

test('a session without items says so', () => {
  show(museum());
  expect(screen.getByText('No backlog items in this session.')).toBeInTheDocument();
});

test('an item without a key or details shows its local ID and dashes', async () => {
  const session = epic();
  session.content.items.push(
    item('c3', 'Bare item', { key: '', owner: '', repository: '', size: '' }),
  );
  show(session);
  await choose(/c3 · Bare item/);
  const details = screen.getByRole('region', { name: 'Item c3' });
  expect(details).toHaveTextContent('Owner—');
  expect(details).toHaveTextContent('Repository—');
  expect(details).toHaveTextContent('Estimate—');
});

test('a refused move or discussion post keeps the choice and the text', async () => {
  const api = show();
  await choose(/HOURS · Hours copy/);
  await user().selectOptions(screen.getByLabelText('New parent'), 'c1');
  api.failNext(new Refusal(409, 'Cycle', 'Choose another parent.'), 'change');
  await user().click(screen.getByRole('button', { name: 'Move item' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Cycle');
  expect(screen.getByLabelText('New parent')).toHaveValue('c1');
  await user().type(screen.getByLabelText('Add to the shared discussion'), 'Kept');
  api.failNext(new Refusal(403, 'Readers cannot post', 'Ask the owner.'), 'change');
  await user().click(screen.getByRole('button', { name: 'Post to discussion' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Readers cannot post');
  expect(screen.getByLabelText('Add to the shared discussion')).toHaveValue('Kept');
});

test('after a conflict, a field someone else changed is named before it is replaced', async () => {
  const api = show();
  await choose(/ROUTE · Route copy/);
  await user().click(screen.getByRole('button', { name: 'Edit item' }));
  const form = screen.getByRole('form', { name: 'Edit ROUTE' });
  await user().clear(within(form).getByLabelText('Title'));
  await user().type(within(form).getByLabelText('Title'), 'Mine');
  // Meanwhile someone else renames the item and gives it an owner.
  const theirs = api.sessions.get('G1');
  if (!theirs) throw new Error('no session');
  api.sessions.set('G1', {
    ...theirs,
    version: theirs.version + 1,
    content: {
      ...theirs.content,
      items: theirs.content.items.map((i) =>
        i.id === 'c1' ? { ...i, title: 'Theirs', owner: 'cleo' } : i,
      ),
    },
  });
  await user().click(within(form).getByRole('button', { name: 'Save item' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Your input is kept below');
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  await user().click(within(form).getByRole('button', { name: 'Save item' }));
  expect(within(form).getByRole('alert')).toHaveTextContent('Someone else changed title');
  expect(within(form).getByRole('alert')).toHaveTextContent('title is now: "Theirs"');
  expect(api.calls.filter((c) => c.method === 'change')).toHaveLength(1);
  await user().click(within(form).getByRole('button', { name: 'Save item' }));
  await screen.findByText('Saved ROUTE');
  expect(api.calls.at(-1)?.args[2]).toEqual({
    action: 'patch_item',
    data: { id: 'c1', title: 'Mine' },
  });
  // Their owner is kept: the form never sent the field it did not edit.
  expect(screen.getByRole('region', { name: 'Item ROUTE' })).toHaveTextContent('Ownercleo');
});

test('the editor covers the quality inputs: status, file count and changed files', async () => {
  const api = show();
  await user().click(screen.getByRole('button', { name: 'New item' }));
  const form = screen.getByRole('form', { name: 'New item' });
  await user().type(within(form).getByLabelText('Title'), 'Signage');
  await user().type(within(form).getByLabelText('Status'), 'Ready');
  await user().type(within(form).getByLabelText('Files changed (count)'), '1');
  await user().type(
    within(form).getByLabelText(/Changed files/),
    'https://example.org/guide/signage.md',
  );
  await user().click(within(form).getByRole('button', { name: 'Save item' }));
  await screen.findByText('Item added');
  expect(api.calls.at(-1)?.args[2]).toMatchObject({
    action: 'add_item',
    data: {
      title: 'Signage',
      status: 'Ready',
      file_count: 1,
      files: ['https://example.org/guide/signage.md'],
    },
  });
  await choose(/I4 · Signage/);
  expect(screen.getByRole('region', { name: 'Item I4' })).toHaveTextContent('Files1 changed');
});

test('a published item takes decisions, comments and private notes like a card', async () => {
  const api = show(epic('published', 'reviewer'));
  await choose(/HOURS · Hours copy/);
  const panel = screen.getByRole('complementary', { name: 'Feedback on HOURS' });
  await user().type(within(panel).getByLabelText('Comment on HOURS'), 'Recheck the times');
  await user().click(within(panel).getByLabelText(/Private note/));
  await user().click(within(panel).getByRole('button', { name: 'accept' }));
  await screen.findByText('Saved accept for HOURS');
  expect(api.calls.filter((c) => c.method === 'feedback').map((c) => c.args[2])).toEqual([
    {
      action: 'add',
      item_id: 'c2',
      revision: 1,
      choice: 'accept',
      comment: 'Recheck the times',
      private: true,
    },
  ]);
  expect(within(panel).getByRole('list', { name: 'Comments on HOURS' })).toHaveTextContent(
    'Private note',
  );
  expect(within(panel).getByRole('button', { name: 'accept' })).toHaveAttribute(
    'aria-pressed',
    'true',
  );
});

test('a draft backlog compares with the revision it started from', async () => {
  const api = show();
  await choose(/HOURS · Hours copy/);
  await user().selectOptions(screen.getByLabelText('New parent'), 'c1');
  await user().click(screen.getByRole('button', { name: 'Move item' }));
  await screen.findByText('Item moved');
  await user().click(screen.getByRole('button', { name: 'Compare with revision 1' }));
  const compare = await screen.findByRole('region', { name: 'Changes since revision 1' });
  expect(compare).toHaveTextContent('ROUTE · Route copychildren[]["c2"]');
  expect(api.calls.filter((c) => c.method === 'revision').map((c) => c.args[1])).toEqual([1]);
});

test('a new item filled in through the editor reaches signing readiness', async () => {
  const session = museum({
    state: 'draft',
    role: 'editor',
    content: { title: 'Signage backlog', cards: [], references: [], items: [] },
  });
  session.content.items = [];
  const api = fakeSessionsApi(session);
  render(<Harness api={api} initial={session} View={Backlog} />);
  await user().click(screen.getByRole('button', { name: 'New item' }));
  const form = screen.getByRole('form', { name: 'New item' });
  const fill = async (label: string | RegExp, text: string) => {
    await user().type(within(form).getByLabelText(label), text);
  };
  await fill('Title', 'Signage');
  await fill('Repository', 'museum/guide');
  await fill('Owner', 'editor');
  await fill('Milestone', 'Opening');
  await fill('Status', 'Ready');
  await user().selectOptions(within(form).getByLabelText('Size'), 'S');
  await fill('Scope', 'Lobby signs');
  await fill('Agent tokens', '900');
  await fill('Active minutes', '20');
  await fill('Files changed (count)', '1');
  await fill(/Acceptance criteria/, 'Signs name the lift');
  await fill(/Expected changes/, 'New sign copy');
  await fill(/Completion proof/, 'Photo of the signs');
  await fill(/Changed files/, 'https://example.org/guide/signs.md');
  await fill(/Labels/, 'guide');
  await user().click(within(form).getByRole('button', { name: 'Save item' }));
  await screen.findByText('Item added');
  await choose(/I1 · Signage/);
  expect(screen.getByText('Quality score 100%')).toBeInTheDocument();

  const draft = api.sessions.get('G1');
  if (!draft) throw new Error('no session');
  const published = await api.change(
    'G1',
    { version: draft.version, retry_key: 'p' },
    {
      action: 'publish',
      data: {},
    },
  );
  const ready = await api.readiness('G1', published.revision);
  expect(ready).toMatchObject({ ready: true, blockers: [] });
});

test('a long backlog scrolls in its own focusable region', () => {
  const session = epic();
  session.content.items = Array.from({ length: 30 }, (_, i) =>
    item(`i${String(i)}`, `Item ${String(i)} with a long title for the narrow table`),
  );
  show(session);
  const region = screen.getByRole('group', { name: 'Backlog items' });
  expect(region).toHaveAttribute('tabindex', '0');
  expect(within(region).getAllByRole('button')).toHaveLength(30);
});

test('a reviewer reads a draft backlog but is not offered edits', async () => {
  show(epic('draft', 'reviewer'));
  expect(screen.queryByRole('button', { name: 'New item' })).toBeNull();
  await choose(/EPIC · Visitor guide/);
  expect(screen.queryByRole('button', { name: 'Edit item' })).toBeNull();
  expect(screen.getByText(/Only the owner and editors change the backlog/)).toBeInTheDocument();
  expect(screen.getByRole('checkbox', { name: 'Draft the route' })).toBeDisabled();
});

test('the editor locks its fields while a save is in flight, then closes', async () => {
  const api = show();
  let release = (): void => undefined;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const real = api.change.bind(api);
  api.change = async (...args) => {
    await gate;
    return real(...args);
  };
  await choose(/HOURS · Hours copy/);
  await user().click(screen.getByRole('button', { name: 'Edit item' }));
  const form = screen.getByRole('form', { name: 'Edit HOURS' });
  await user().type(within(form).getByLabelText('Title'), ' (draft)');
  await user().click(within(form).getByRole('button', { name: 'Save item' }));
  expect(within(form).getByLabelText('Title')).toBeDisabled();
  expect(within(form).getByRole('button', { name: 'Saving…' })).toBeDisabled();
  release();
  await screen.findByText('Saved HOURS');
  expect(screen.queryByRole('form', { name: 'Edit HOURS' })).toBeNull();
});

test('an untouched list is never re-split or sent; scope keeps its line breaks', async () => {
  const session = museum({
    state: 'draft',
    role: 'editor',
    content: {
      title: 'Signage backlog',
      cards: [],
      references: [],
      items: [
        item('HOURS', 'Hours copy', {
          labels: ['copy, signage'],
          acceptance: ['Opening times\nmatch the website'],
          scope: 'Front desk',
        }),
      ],
    },
  });
  const api = show(session);
  await choose(/HOURS · Hours copy/);
  await user().click(screen.getByRole('button', { name: 'Edit item' }));
  const form = screen.getByRole('form', { name: 'Edit HOURS' });
  const scope = within(form).getByLabelText('Scope');
  expect(scope.tagName).toBe('TEXTAREA');
  await user().type(scope, '{Enter}and the shop');
  await user().click(within(form).getByRole('button', { name: 'Save item' }));
  await screen.findByText('Saved HOURS');
  const sent = api.calls.filter((c) => c.method === 'change').at(-1)?.args[2];
  expect(sent).toEqual({
    action: 'patch_item',
    data: { id: 'HOURS', scope: 'Front desk\nand the shop' },
  });
});

test('a published item shows its plan and proof, and a stale answer what changed since its baseline', async () => {
  const session = museum({
    state: 'published',
    revision: 3,
    role: 'reviewer',
    content: {
      title: 'Signage backlog',
      cards: [],
      references: [],
      items: [
        item('HOURS', 'Hours copy', {
          scope: 'Front desk\nand the shop',
          acceptance: ['Times match the website'],
          changes: ['Door sign'],
          proof: ['Photo of the sign'],
        }),
      ],
    },
  });
  session.feedback.impacts = [
    {
      item_id: 'HOURS',
      status: 'needs_review',
      choice: 'accept',
      baseline: 1,
      changes: [
        {
          record: 'HOURS',
          field: 'title',
          reason: 'edited',
          before: 'Hours',
          after: 'Hours copy',
          truncated: false,
        },
      ],
      changes_omitted: 0,
    },
  ];
  show(session);
  await choose(/HOURS · Hours copy/);
  const changed = screen.getByRole('group', { name: 'What changed in HOURS' });
  expect(changed).toHaveTextContent('What changed since R1');
  expect(changed).toHaveTextContent('Before: Hours');
  expect(changed).toHaveTextContent('Now: Hours copy');
  const card = screen.getByRole('region', { name: 'Item HOURS' });
  for (const text of ['Times match the website', 'Door sign', 'Photo of the sign']) {
    expect(within(card).getByText(text)).toBeInTheDocument();
  }
  expect(within(card).getByText(/Front desk/)).toHaveTextContent('Front desk and the shop');
});

test('text typed into the discussion while a post saves stays as the next draft', async () => {
  const api = show();
  let release = (): void => undefined;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const real = api.change.bind(api);
  api.change = async (...args) => {
    await gate;
    return real(...args);
  };
  await choose(/HOURS · Hours copy/);
  const field = screen.getByLabelText('Add to the shared discussion');
  await user().type(field, 'Ask the desk.');
  await user().click(screen.getByRole('button', { name: 'Post to discussion' }));
  await user().type(field, ' And the shop.');
  release();
  await screen.findByText('Posted to the discussion');
  expect(screen.getByRole('region', { name: 'Item HOURS' })).toHaveTextContent('Ask the desk.');
  expect(field).toHaveValue('Ask the desk. And the shop.');
});

test('an open item editor is kept when another item or a reset is chosen', async () => {
  show();
  await choose(/HOURS · Hours copy/);
  await user().click(screen.getByRole('button', { name: 'Edit item' }));
  const editor = screen.getByRole('form', { name: /Edit/ });
  await user().type(within(editor).getByLabelText('Title'), ' (draft)');
  const others = screen
    .getAllByRole('button', { pressed: false })
    .filter((b) => b.textContent.includes(' · '));
  const other = others[0];
  if (!other) throw new Error('no other item');
  await user().click(other);
  expect(screen.getByRole('alert')).toHaveTextContent('Save or cancel the open edit first');
  await user().click(screen.getByRole('button', { name: 'Reset backlog view' }));
  expect(within(screen.getByRole('form', { name: /Edit/ })).getByLabelText('Title')).toHaveValue(
    'Hours copy (draft)',
  );
  // Cancelling closes it; then another item can be chosen.
  await user().click(screen.getByRole('button', { name: 'Cancel' }));
  await user().click(other);
  expect(screen.queryByRole('alert')).toBeNull();
});

test('archive, restore, archive again: a lost archive never makes the second one a replay', async () => {
  const api = show(epic('draft', 'owner'));
  await choose(/HOURS · Hours copy/);
  api.loseNext('change');
  await user().click(screen.getByRole('button', { name: 'Archive item' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('a retry is applied once');
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  await user().click(await screen.findByRole('button', { name: 'Restore item' }));
  // The restore replaced the lost archive (never re-sent), so it says the archive may have landed.
  await screen.findByText(
    'Item restored. Your earlier attempt here may also have been saved: reload to check.',
  );
  await user().click(screen.getByRole('button', { name: 'Archive item' }));
  await screen.findByText('Item archived');
  const hours = api.sessions.get('G1')?.content.items.find((i) => i.key === 'HOURS');
  expect(hours?.archived).toBe(true);
});

test('an item whose ID names a prototype property has no score it was not given', async () => {
  const session = epic();
  session.content.items = [item('constructor', 'Odd ID', { key: 'ODD' })];
  session.report = { ...session.report, items: {} };
  show(session);
  await choose(/ODD · Odd ID/);
  // A plain lookup finds Object.prototype.constructor and renders a score of "undefined%".
  expect(screen.getByRole('region', { name: 'Item ODD' })).not.toHaveTextContent('Quality score');
});

test('imported discussion is marked as imported, as feedback and history are', async () => {
  const session = epic();
  const [first] = session.content.items;
  if (!first) throw new Error('no item');
  first.discussion = [
    {
      actor: { id: 'elsewhere', kind: 'human' },
      at: '2026-01-01',
      text: 'From before',
      revision: null,
      imported: true,
    },
    {
      actor: { id: 'drafter', kind: 'agent' },
      at: '2026-01-02',
      text: 'Here',
      revision: null,
      imported: false,
    },
  ];
  show(session);
  await choose(new RegExp(`${first.key} · `));
  const entries = screen.getByText('From before').closest('li');
  expect(entries).toHaveTextContent('elsewhere (human) · 2026-01-01 · imported');
  expect(screen.getByText('Here').closest('li')).not.toHaveTextContent('imported');
  // Who wrote it: a human or an agent.
  expect(screen.getByText('Here').closest('li')).toHaveTextContent('drafter (agent) · 2026-01-02');
});

test('item and task controls are locked while a request is in flight', async () => {
  const api = show(epic('draft', 'owner'));
  await choose(/EPIC · Visitor guide/);
  let release = (): void => undefined;
  const base = api.change.bind(api);
  api.change = async (...args) => {
    await new Promise<void>((resolve) => {
      release = resolve;
    });
    return base(...args);
  };
  await user().type(screen.getByLabelText('Add to the shared discussion'), 'Hold on');
  await user().click(screen.getByRole('button', { name: 'Post to discussion' }));
  expect(screen.getByRole('button', { name: 'Archive item' })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Post to discussion' })).toBeDisabled();
  for (const box of screen.getAllByRole('checkbox')) expect(box).toBeDisabled();
  release();
  await screen.findByText('Posted to the discussion');
  expect(screen.getByRole('button', { name: 'Archive item' })).toBeEnabled();
});

test('a field empty when editing began and filled by someone else is neither a clash nor sent', async () => {
  const api = show();
  const start = api.sessions.get('G1');
  if (!start) throw new Error('no session');
  api.sessions.set('G1', {
    ...start,
    content: {
      ...start.content,
      items: start.content.items.map((i) => (i.id === 'c1' ? { ...i, owner: '' } : i)),
    },
  });
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  await choose(/ROUTE · Route copy/);
  await user().click(screen.getByRole('button', { name: 'Edit item' }));
  const form = screen.getByRole('form', { name: 'Edit ROUTE' });
  await user().clear(within(form).getByLabelText('Title'));
  await user().type(within(form).getByLabelText('Title'), 'Mine');
  // Someone else gives the item an owner, and the reader reloads before saving.
  const theirs = api.sessions.get('G1');
  if (!theirs) throw new Error('no session');
  api.sessions.set('G1', {
    ...theirs,
    version: theirs.version + 1,
    content: {
      ...theirs.content,
      items: theirs.content.items.map((i) => (i.id === 'c1' ? { ...i, owner: 'cleo' } : i)),
    },
  });
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  await vi.waitFor(() => {
    expect(api.calls.filter((c) => c.method === 'read').length).toBeGreaterThan(1);
  });
  await user().click(within(form).getByRole('button', { name: 'Save item' }));
  await screen.findByText('Saved ROUTE');
  expect(api.calls.at(-1)?.args[2]).toEqual({
    action: 'patch_item',
    data: { id: 'c1', title: 'Mine' },
  });
  expect(screen.getByRole('region', { name: 'Item ROUTE' })).toHaveTextContent('Ownercleo');
});

test('a lost move, a move elsewhere, then the first move again moves the child back', async () => {
  const api = show(epic('draft', 'owner'));
  const parentOf = (id: string) =>
    api.sessions.get('G1')?.content.items.find((i) => i.children.includes(id))?.key;
  await choose(/HOURS · Hours copy/);
  const target = () => screen.getByRole('combobox', { name: 'New parent' });
  api.loseNext('change');
  await user().selectOptions(target(), 'c1');
  await user().click(screen.getByRole('button', { name: 'Move item' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('a retry is applied once');
  expect(parentOf('c2')).toBe('ROUTE');
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  await vi.waitFor(() => {
    expect(screen.getByRole('region', { name: 'Item HOURS' })).toHaveTextContent('ParentROUTE');
  });
  await user().selectOptions(target(), 'e1');
  await user().click(screen.getByRole('button', { name: 'Move item' }));
  await screen.findByText(/^Item moved/);
  expect(parentOf('c2')).toBe('EPIC');
  await user().selectOptions(target(), 'c1');
  await user().click(screen.getByRole('button', { name: 'Move item' }));
  await vi.waitFor(() => {
    expect(parentOf('c2')).toBe('ROUTE');
  });
  expect(screen.getByRole('region', { name: 'Item HOURS' })).toHaveTextContent('ParentROUTE');
});

test('after a conflict, switching to another item and back keeps the discussion draft', async () => {
  const api = show(epic('draft', 'owner'));
  await choose(/ROUTE · Route copy/);
  const discussion = () => screen.getByRole('textbox', { name: 'Add to the shared discussion' });
  await user().type(discussion(), 'Kept');
  api.bump('G1');
  await user().click(screen.getByRole('button', { name: 'Post to discussion' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Your input is kept below');
  await choose(/HOURS · Hours copy/);
  expect(screen.queryByRole('region', { name: 'Item ROUTE' })).toBeNull();
  expect(discussion()).toHaveValue('');
  await choose(/ROUTE · Route copy/);
  expect(discussion()).toHaveValue('Kept');
});

test('after a conflict, switching to another item and back keeps the comment draft', async () => {
  const api = show(epic('published', 'owner'));
  await choose(/ROUTE · Route copy/);
  const panel = () => screen.getByRole('complementary', { name: 'Feedback on ROUTE' });
  await user().type(within(panel()).getByRole('textbox', { name: 'Comment on ROUTE' }), 'Why?');
  api.bump('G1');
  await user().click(within(panel()).getByRole('button', { name: 'accept' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Version conflict');
  await choose(/HOURS · Hours copy/);
  expect(screen.queryByRole('complementary', { name: 'Feedback on ROUTE' })).toBeNull();
  await choose(/ROUTE · Route copy/);
  expect(within(panel()).getByRole('textbox', { name: 'Comment on ROUTE' })).toHaveValue('Why?');
});

test('kind and size are chosen from the server’s sets, and a stored value outside them is kept', async () => {
  const session = epic('draft', 'owner');
  session.content.items = session.content.items.map((i) =>
    i.id === 'c2' ? { ...i, size: 'Huge' } : i,
  );
  const api = show(session);
  await user().click(screen.getByRole('button', { name: 'New item' }));
  const created = screen.getByRole('form', { name: 'New item' });
  const options = (label: string) =>
    within(within(created).getByLabelText(label))
      .getAllByRole('option')
      .map((o) => o.textContent);
  expect(options('Kind')).toEqual(['epic', 'issue', 'task', 'custom']);
  expect(within(created).getByLabelText('Kind')).toHaveValue('issue');
  expect(options('Size')).toEqual(['—', 'XS', 'S', 'M', 'L', 'XL', 'XXL']);
  await user().click(within(created).getByRole('button', { name: 'Cancel' }));
  await choose(/HOURS · Hours copy/);
  await user().click(screen.getByRole('button', { name: 'Edit item' }));
  const editing = screen.getByRole('form', { name: 'Edit HOURS' });
  expect(within(editing).getByLabelText('Size')).toHaveValue('Huge');
  await user().selectOptions(within(editing).getByLabelText('Kind'), 'task');
  await user().click(within(editing).getByRole('button', { name: 'Save item' }));
  await screen.findByText('Saved HOURS');
  // Only the kind changed: the untouched size outside the set is not sent.
  expect(api.calls.at(-1)?.args[2]).toEqual({
    action: 'patch_item',
    data: { id: 'c2', kind: 'task' },
  });
});

test('a discussion entry says which published revision it was posted on', async () => {
  const session = epic('published', 'owner');
  session.content.items = session.content.items.map((i) =>
    i.id === 'c1'
      ? {
          ...i,
          discussion: [
            {
              actor: EDITOR,
              at: '2026-01-02',
              text: 'On the draft',
              revision: null,
              imported: false,
            },
            { actor: EDITOR, at: '2026-01-03', text: 'On R2', revision: 2, imported: false },
          ],
        }
      : i,
  );
  show(session);
  await choose(/ROUTE · Route copy/);
  expect(screen.getByText('On R2').closest('li')).toHaveTextContent(
    'editor (human) · 2026-01-03 · on R2',
  );
  expect(screen.getByText('On the draft').closest('li')).toHaveTextContent(
    'editor (human) · 2026-01-02On',
  );
});

test('the item editor takes the full width when there is no feedback panel beside it', async () => {
  const base = museum({ role: 'owner', state: 'draft', revision: 0 });
  show({ ...base, content: { ...base.content, items: [item('i1', 'Signs')] } });
  await choose(/· Signs/);
  await user().click(screen.getByRole('button', { name: 'Edit item' }));
  const region = screen.getByRole('region', { name: 'Item I1' });
  expect(within(region).queryByRole('complementary', { name: 'Feedback on I1' })).toBeNull();
  // One column: the editor is not laid out beside an empty second column.
  expect(region).toHaveClass('single');
});

test('the item editor keeps the feedback panel beside it once there is one', async () => {
  const base = museum({ role: 'owner', state: 'draft', revision: 1 });
  show({ ...base, content: { ...base.content, items: [item('i1', 'Signs')] } });
  await choose(/· Signs/);
  await user().click(screen.getByRole('button', { name: 'Edit item' }));
  const region = screen.getByRole('region', { name: 'Item I1' });
  expect(within(region).getByRole('complementary', { name: 'Feedback on I1' })).toBeInTheDocument();
  expect(region).not.toHaveClass('single');
});

test('keyboard focus moves into the item editor and back to Edit item on cancel and on save', async () => {
  const base = museum({ role: 'owner', state: 'draft', revision: 0 });
  show({ ...base, content: { ...base.content, items: [item('i1', 'Signs')] } });
  await choose(/· Signs/);
  const edit = () => screen.getByRole('button', { name: 'Edit item' });
  edit().focus();
  await user().keyboard('{Enter}');
  const form = screen.getByRole('form', { name: 'Edit I1' });
  expect(form.contains(document.activeElement)).toBe(true);
  within(form).getByRole('button', { name: 'Cancel' }).focus();
  await user().keyboard('{Enter}');
  expect(edit()).toHaveFocus();

  await user().keyboard('{Enter}');
  const again = screen.getByRole('form', { name: 'Edit I1' });
  expect(again.contains(document.activeElement)).toBe(true);
  const title = within(again).getByLabelText('Title');
  title.focus();
  await user().keyboard(' for the hall{Enter}');
  await screen.findByText('Saved I1');
  expect(edit()).toHaveFocus();
});

test('a save that lands after the reader moved on leaves focus where the reader is typing', async () => {
  const base = museum({ role: 'owner', state: 'draft', revision: 0 });
  const api = show({ ...base, content: { ...base.content, items: [item('i1', 'Signs')] } });
  let land: () => void = () => undefined;
  const held = new Promise<void>((resolve) => {
    land = resolve;
  });
  const real = api.change.bind(api);
  api.change = async (...args) => {
    await held;
    return real(...args);
  };
  await choose(/· Signs/);
  await user().click(screen.getByRole('button', { name: 'Edit item' }));
  const form = screen.getByRole('form', { name: 'Edit I1' });
  await user().type(within(form).getByLabelText('Title'), ' for the hall');
  await user().click(within(form).getByRole('button', { name: 'Save item' }));
  const search = screen.getByRole('searchbox', { name: 'Search the backlog' });
  await user().type(search, 'sig');
  land();
  await screen.findByText('Saved I1');
  expect(search).toHaveFocus();
  // Typing goes on into the search box: Edit item did not take focus, so no editor reopened.
  await user().keyboard('ns');
  expect(search).toHaveValue('signs');
  expect(screen.queryByRole('form', { name: 'Edit I1' })).toBeNull();
});

test('when Edit item is gone as the editor closes, focus goes to the item’s title', async () => {
  const base = museum({ role: 'owner', state: 'draft', revision: 0 });
  const api = show({ ...base, content: { ...base.content, items: [item('i1', 'Signs')] } });
  await choose(/· Signs/);
  await user().click(screen.getByRole('button', { name: 'Edit item' }));
  // Elsewhere the draft is published: the editor stays, read-only, with Dismiss.
  const stored = await api.read('G1');
  stored.state = 'published';
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  const form = await screen.findByRole('form', { name: 'Edit I1' });
  await within(form).findByRole('button', { name: 'Dismiss' });
  await user().click(within(form).getByRole('button', { name: 'Dismiss' }));
  expect(screen.queryByRole('button', { name: 'Edit item' })).toBeNull();
  expect(screen.getByRole('heading', { name: 'Signs' })).toHaveFocus();
});

test('a new item’s save that lands after the reader moved on leaves focus where the reader is typing', async () => {
  const base = museum({ role: 'owner', state: 'draft', revision: 0 });
  const api = show({ ...base, content: { ...base.content, items: [item('i1', 'Signs')] } });
  let land: () => void = () => undefined;
  const held = new Promise<void>((resolve) => {
    land = resolve;
  });
  const real = api.change.bind(api);
  api.change = async (...args) => {
    await held;
    return real(...args);
  };
  await user().click(screen.getByRole('button', { name: 'New item' }));
  const form = screen.getByRole('form', { name: 'New item' });
  await user().type(within(form).getByLabelText('Title'), 'Lifts');
  await user().click(within(form).getByRole('button', { name: 'Save item' }));
  const search = screen.getByRole('searchbox', { name: 'Search the backlog' });
  await user().type(search, 'lif');
  land();
  await screen.findByText('Item added');
  expect(search).toHaveFocus();
  await user().keyboard('ts');
  expect(search).toHaveValue('lifts');
});

test('when New item is gone as its editor closes, focus goes to the backlog’s heading', async () => {
  const base = museum({ role: 'owner', state: 'draft', revision: 0 });
  const api = show({ ...base, content: { ...base.content, items: [item('i1', 'Signs')] } });
  await user().click(screen.getByRole('button', { name: 'New item' }));
  // Elsewhere the draft is published: the editor stays, read-only, with Dismiss.
  const stored = await api.read('G1');
  stored.state = 'published';
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  const form = await screen.findByRole('form', { name: 'New item' });
  await user().click(await within(form).findByRole('button', { name: 'Dismiss' }));
  expect(screen.queryByRole('button', { name: 'New item' })).toBeNull();
  expect(screen.getByRole('heading', { name: /^Backlog · / })).toHaveFocus();
});

test('keyboard focus moves into the new-item editor and back to New item on cancel', async () => {
  const base = museum({ role: 'owner', state: 'draft', revision: 0 });
  show({ ...base, content: { ...base.content, items: [] } });
  screen.getByRole('button', { name: 'New item' }).focus();
  await user().keyboard('{Enter}');
  const form = screen.getByRole('form', { name: 'New item' });
  expect(form.contains(document.activeElement)).toBe(true);
  within(form).getByRole('button', { name: 'Cancel' }).focus();
  await user().keyboard('{Enter}');
  expect(screen.getByRole('button', { name: 'New item' })).toHaveFocus();
});

test('an item not shown with unsent text is named in a visible notice that shows it', async () => {
  const base = museum({ role: 'reviewer', state: 'published', revision: 1 });
  show({
    ...base,
    content: { ...base.content, items: [item('i1', 'Signs'), item('i2', 'Lifts')] },
  });
  await choose(/· Signs/);
  await user().type(screen.getByLabelText('Comment on I1'), 'Keep me');
  await choose(/· Lifts/);
  expect(screen.queryByRole('textbox', { name: 'Comment on I1' })).toBeNull(); // out of view
  const notice = screen.getByRole('region', { name: 'Unsent text out of view' });
  // Announced: it appears inside a live region that was there before it.
  expect(notice.closest('[role="status"]')).not.toBeNull();
  await user().click(within(notice).getByRole('button', { name: 'Show I1' }));
  const box = screen.getByRole('textbox', { name: 'Comment on I1' });
  expect(box).toHaveValue('Keep me');
  expect(screen.queryByRole('region', { name: 'Unsent text out of view' })).toBeNull();
  // Focus moves to the item shown, a named region that holds the kept text.
  const region = screen.getByRole('region', { name: 'Item I1' });
  expect(region).toHaveFocus();
  expect(region.contains(box)).toBe(true);
});

test('discussion text typed on an item stays in view, read-only, while its editor is open', async () => {
  const base = museum({ role: 'owner', state: 'draft', revision: 0 });
  show({ ...base, content: { ...base.content, items: [item('i1', 'Signs')] } });
  await choose(/· Signs/);
  await user().type(screen.getByLabelText('Add to the shared discussion'), 'Half a thought');
  await user().click(screen.getByRole('button', { name: 'Edit item' }));
  const kept = screen.getByRole('complementary', { name: 'Unsent discussion text' });
  expect(within(kept).getByRole('textbox')).toHaveValue('Half a thought');
  expect(within(kept).getByRole('textbox')).toHaveAttribute('readonly');
  // True in both cases: the session may leave draft while the editor is open.
  expect(kept).toHaveTextContent(
    'It can be edited and posted again once the editor closes, if this revision is still a draft; if not, it stays in view to copy.',
  );
  await user().click(screen.getByRole('button', { name: 'Cancel' }));
  expect(screen.getByLabelText('Add to the shared discussion')).toHaveValue('Half a thought');
});
