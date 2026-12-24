import { render, screen } from '@testing-library/react';
import { expect, test, vi } from 'vitest';

import type { HistoryPage } from '../domain/schemas.ts';
import { fakeSessionsApi } from '../test/fakeSessionsApi.ts';
import { EDITOR, museum, museumRound2 } from '../test/museum.ts';
import { Harness } from './Harness.tsx';
import { History } from './History.tsx';
import { user } from '../test/user.ts';

const entry = (version: number, action: string): HistoryPage['events'][0] => ({
  actor: EDITOR,
  at: '2026-01-01T10:00:00Z',
  action,
  version,
  changed: {},
  session_changed: {},
  imported: false,
});

test('history pages by cursor and impacts are counted', async () => {
  const session = museumRound2();
  const api = fakeSessionsApi(session);
  api.history = (_id, cursor) =>
    Promise.resolve(
      cursor === 0
        ? { events: [entry(7, 'publish')], next_cursor: 1 }
        : { events: [entry(6, 'feedback')], next_cursor: null },
    );
  render(<Harness api={api} initial={session} View={History} />);
  expect(
    await screen.findByText('v7 · publish by editor at 2026-01-01T10:00:00Z'),
  ).toBeInTheDocument();
  expect(screen.getByRole('region', { name: 'Impact of this revision' })).toHaveTextContent(
    'needs review: 1 · current: 1',
  );
  await user().click(screen.getByRole('button', { name: 'Load later history' }));
  expect(await screen.findByText(/v6 · feedback/)).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Load later history' })).toBeNull();
});

test('a draft never published loads its history alone, and imported events may be anonymous', async () => {
  const session = museum({ state: 'draft', revision: 0 });
  const api = fakeSessionsApi(session);
  api.history = () =>
    Promise.resolve({
      events: [{ ...entry(1, 'create'), actor: null, at: null, imported: true }],
      next_cursor: null,
    });
  render(<Harness api={api} initial={session} View={History} />);
  expect(await screen.findByText('v1 · create · imported')).toBeInTheDocument();
  expect(screen.getByText(/Not published yet/)).toBeInTheDocument();
  expect(api.calls.map((c) => c.method)).toEqual([]);
});

test('a failed impact load keeps the history', async () => {
  const session = museumRound2();
  const api = fakeSessionsApi(session);
  api.failNext(new Error('down'), 'impacts');
  api.history = () => Promise.resolve({ events: [entry(7, 'publish')], next_cursor: null });
  render(<Harness api={api} initial={session} View={History} />);
  expect(await screen.findByText(/v7 · publish/)).toBeInTheDocument();
  expect(
    await screen.findByText(/The impact of this revision could not be loaded/),
  ).toBeInTheDocument();
});

test('an empty history and a document change are shown in words', async () => {
  const session = museumRound2();
  const api = fakeSessionsApi(session);
  api.impacts = () =>
    Promise.resolve({
      revision: 2,
      items: [],
      counts: {},
      document_changes: [
        {
          record: 'A1',
          field: 'body',
          before: 'stairs',
          after: 'lift',
          reason: 'Step-free route',
          truncated: false,
        },
      ],
    });
  render(<Harness api={api} initial={session} View={History} />);
  expect(await screen.findByText('No answers yet.')).toBeInTheDocument();
  expect(screen.getByText('A1 · body: Step-free route')).toBeInTheDocument();
  expect(screen.getByText('No history yet.')).toBeInTheDocument();
});

test('a failed load says what to do', async () => {
  const session = museumRound2();
  const api = fakeSessionsApi(session);
  api.failNext(new Error('down'), 'history');
  render(<Harness api={api} initial={session} View={History} />);
  expect(await screen.findByRole('alert')).toHaveTextContent('Reload the session to try again.');
});

test('leaving before the history answers is harmless', async () => {
  const session = museumRound2();
  const ok = fakeSessionsApi(session);
  render(<Harness api={ok} initial={session} View={History} />).unmount();
  const failing = fakeSessionsApi(session);
  failing.failNext(new Error('down'), 'history');
  render(<Harness api={failing} initial={session} View={History} />).unmount();
  await Promise.resolve();
  expect(ok.calls.map((c) => c.method).sort()).toEqual(['history', 'impacts']);
});

test('a reload retries a failed history load and clears the error', async () => {
  const session = museumRound2();
  const api = fakeSessionsApi(session);
  api.failNext(new Error('down'), 'history');
  render(<Harness api={api} initial={session} View={History} />);
  expect(await screen.findByRole('alert')).toHaveTextContent('History could not be loaded');
  // Nothing changed on the server: the same version comes back, and history is asked again.
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  await vi.waitFor(() => {
    expect(screen.queryByText(/History could not be loaded/)).toBeNull();
  });
  expect(api.calls.filter((c) => c.method === 'history')).toHaveLength(2);
});

test('a reload that moves to another revision never leaves the old impacts standing', async () => {
  const session = museumRound2();
  const api = fakeSessionsApi(session);
  render(<Harness api={api} initial={session} View={History} />);
  expect(await screen.findByRole('heading', { name: 'Impact of revision 2' })).toBeInTheDocument();
  // Someone publishes revision 3; its impacts fail to load.
  api.republish('G1', session.content);
  api.failNext(new Error('down'), 'impacts');
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  expect(await screen.findByRole('alert')).toHaveTextContent(
    'The impact of this revision could not be loaded',
  );
  expect(screen.queryByRole('heading', { name: 'Impact of revision 2' })).toBeNull();
});

test('a history row says what changed on the session itself: members, title, order', async () => {
  const session = museum();
  const api = fakeSessionsApi(session);
  api.history = () =>
    Promise.resolve({
      events: [
        {
          ...entry(4, 'change'),
          session_changed: { members: ['cleo: reviewer', 'dev: removed'], title: ['Guide'] },
        },
        { ...entry(5, 'change'), session_changed: { order: ['cards'] } },
      ],
      next_cursor: null,
    });
  render(<Harness api={api} initial={session} View={History} />);
  expect(await screen.findByText(/^v4 · change/)).toHaveTextContent(
    'v4 · change by editor at 2026-01-01T10:00:00Z · members: cleo: reviewer, dev: removed · title: Guide',
  );
  expect(screen.getByText(/^v5 · change/)).toHaveTextContent('· reordered: cards');
});

test('Load later history asks for one cursor once, however often it is pressed', async () => {
  const session = museumRound2();
  const api = fakeSessionsApi(session);
  const asked: (number | null)[] = [];
  let release: () => void = () => undefined;
  api.history = (_id, cursor) => {
    asked.push(cursor);
    if (cursor === 0) return Promise.resolve({ events: [entry(7, 'publish')], next_cursor: 1 });
    return new Promise((resolve) => {
      release = () => {
        resolve({ events: [entry(6, 'feedback')], next_cursor: null });
      };
    });
  };
  render(<Harness api={api} initial={session} View={History} />);
  const more = await screen.findByRole('button', { name: 'Load later history' });
  await user().click(more);
  expect(more).toBeDisabled();
  await user().click(more);
  await user().click(more);
  release();
  await screen.findByText(/v6 · feedback/);
  expect(asked.filter((c) => c === 1)).toHaveLength(1);
  expect(screen.getAllByText(/v6 · feedback/)).toHaveLength(1);
});

test('after a reload the later history can be loaded again, and a failed page retried', async () => {
  const session = museumRound2();
  const api = fakeSessionsApi(session);
  let fail = true;
  api.history = (_id, cursor) => {
    if (cursor === 0) return Promise.resolve({ events: [entry(7, 'publish')], next_cursor: 1 });
    if (fail) {
      fail = false;
      return Promise.reject(new Error('offline'));
    }
    return Promise.resolve({ events: [entry(6, 'feedback')], next_cursor: null });
  };
  render(<Harness api={api} initial={session} View={History} />);
  await user().click(await screen.findByRole('button', { name: 'Load later history' }));
  await screen.findByRole('alert');
  await user().click(screen.getByRole('button', { name: 'Load later history' }));
  await screen.findByText(/v6 · feedback/);
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  const again = await screen.findByRole('button', { name: 'Load later history' });
  await user().click(again);
  await vi.waitFor(() => {
    expect(screen.getAllByText(/v6 · feedback/)).toHaveLength(1);
  });
});

/** History pages 0 → [v1], 1 → [v2], 2 → [v3]; each cursor asked for is recorded. */
function paged(api: ReturnType<typeof fakeSessionsApi>) {
  const pages: Record<number, HistoryPage> = {
    0: { events: [entry(1, 'create')], next_cursor: 1 },
    1: { events: [entry(2, 'add_item')], next_cursor: 2 },
    2: { events: [entry(3, 'publish')], next_cursor: null },
  };
  const asked: number[] = [];
  const held = new Map<number, () => void>();
  const control = { hold: false, asked, held };
  api.history = (_id, cursor) => {
    asked.push(cursor);
    const page = pages[cursor] ?? { events: [], next_cursor: null };
    if (!control.hold) return Promise.resolve(page);
    return new Promise((resolve) => {
      held.set(cursor, () => {
        resolve(page);
      });
    });
  };
  return control;
}

const shown = () =>
  screen.getAllByRole('listitem').map((li) => Number(/^v(\d+)/.exec(li.textContent)?.[1]));

test('while a reload re-reads the first page, Load later asks for nothing, then pages on afresh', async () => {
  const session = museumRound2();
  const api = fakeSessionsApi(session);
  const history = paged(api);
  render(<Harness api={api} initial={session} View={History} />);
  await user().click(await screen.findByRole('button', { name: 'Load later history' }));
  await screen.findByText(/v2 · add_item/);
  history.hold = true;
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  await vi.waitFor(() => {
    expect(history.held.has(0)).toBe(true);
  });
  await user().click(screen.getByRole('button', { name: 'Load later history' }));
  // Refused while the first page is re-read: cursor 2, which belongs to the old list, is not asked.
  expect(history.asked).toEqual([0, 1, 0]);
  history.held.get(0)?.();
  await vi.waitFor(() => {
    expect(shown()).toEqual([1]);
  });
  history.hold = false;
  await user().click(screen.getByRole('button', { name: 'Load later history' }));
  await vi.waitFor(() => {
    expect(shown()).toEqual([1, 2]);
  });
  expect(history.asked).toEqual([0, 1, 0, 1]);
});

test('a later page asked for before the reload’s session arrives is dropped, not appended', async () => {
  const session = museumRound2();
  const api = fakeSessionsApi(session);
  const history = paged(api);
  render(<Harness api={api} initial={session} View={History} />);
  await user().click(await screen.findByRole('button', { name: 'Load later history' }));
  await screen.findByText(/v2 · add_item/);
  // The reload's own read of the session is held, so the page asked for next still belongs to the
  // list being replaced.
  history.hold = true;
  let arrive: () => void = () => undefined;
  const arrived = new Promise<void>((resolve) => {
    arrive = resolve;
  });
  const read = api.read.bind(api);
  api.read = async (id) => {
    await arrived;
    return read(id);
  };
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  await user().click(screen.getByRole('button', { name: 'Load later history' }));
  arrive();
  await vi.waitFor(() => {
    expect(history.held.has(0) && history.held.has(2)).toBe(true);
  });
  // The new first page lands, then the old list's page 2 after it.
  history.held.get(0)?.();
  await vi.waitFor(() => {
    expect(shown()).toEqual([1]);
  });
  history.held.get(2)?.();
  await new Promise((resolve) => setTimeout(resolve, 0));
  // Page 2 never joins the new list: that would show v1 then v3, a gap.
  expect(shown()).toEqual([1]);
  history.hold = false;
  await user().click(screen.getByRole('button', { name: 'Load later history' }));
  await vi.waitFor(() => {
    expect(shown()).toEqual([1, 2]);
  });
});

test('a page from before a reload that fails late does not unlock the one asked for after it', async () => {
  const session = museumRound2();
  const api = fakeSessionsApi(session);
  const history = paged(api);
  render(<Harness api={api} initial={session} View={History} />);
  await user().click(await screen.findByRole('button', { name: 'Load later history' }));
  await screen.findByText(/v2 · add_item/);
  // The old list's page 2 will fail, late.
  let fail: () => void = () => undefined;
  const paging = api.history.bind(api);
  api.history = (id, cursor) => {
    if (cursor !== 2) return paging(id, cursor);
    history.asked.push(cursor);
    return new Promise((_resolve, reject) => {
      fail = () => {
        reject(new Error('offline'));
      };
    });
  };
  history.hold = true;
  let arrive: () => void = () => undefined;
  const arrived = new Promise<void>((resolve) => {
    arrive = resolve;
  });
  const read = api.read.bind(api);
  api.read = async (id) => {
    await arrived;
    return read(id);
  };
  // A reload's read is held; page 2 is asked for on the old list (it waits for the read).
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  await user().click(screen.getByRole('button', { name: 'Load later history' }));
  arrive();
  await vi.waitFor(() => {
    expect(history.held.has(0) && history.asked.includes(2)).toBe(true);
  });
  history.held.get(0)?.();
  await vi.waitFor(() => {
    expect(shown()).toEqual([1]);
  });
  // Page 1 is asked for on the new list; it waits for the old request, which then fails.
  await user().click(screen.getByRole('button', { name: 'Load later history' }));
  fail();
  await vi.waitFor(() => {
    expect(history.asked.filter((c) => c === 1)).toHaveLength(2);
  });
  // The old request's end left the new one's lock alone: pressing again asks nothing.
  const again = screen.getByRole('button', { name: 'Load later history' });
  expect(again).toBeDisabled();
  await user().click(again);
  expect(history.asked.filter((c) => c === 1)).toHaveLength(2);
  history.held.get(1)?.();
  await vi.waitFor(() => {
    expect(shown()).toEqual([1, 2]);
  });
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(shown()).toEqual([1, 2]);
});
