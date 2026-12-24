// While a write is in flight, no other control sends one: each panel holds a write open, then
// presses every enabled button (twice, so forms those buttons open are reached too). A control that
// wrote around the writer's lock would reach the API here; one that uses the writer is told
// "Busy" (useWriter.test.ts holds that every locked write says so).
import { act, render, screen, within } from '@testing-library/react';
import type { ComponentType } from 'react';
import { expect, test } from 'vitest';

import type { Session } from '../domain/schemas.ts';
import type { Fake } from '../test/fakeSessionsApi.ts';
import { fakeSessionsApi } from '../test/fakeSessionsApi.ts';
import { item, museum } from '../test/museum.ts';
import { Backlog } from './Backlog.tsx';
import { Handover } from './Handover.tsx';
import { Harness } from './Harness.tsx';
import { Review } from './Review.tsx';
import type { Workspace } from './context.ts';
import { user } from '../test/user.ts';

const WRITES = new Set(['create', 'change', 'feedback', 'sign', 'importPackage']);
const writes = (api: Fake) => api.calls.filter((c) => WRITES.has(c.method));

/** Every write hangs: the first one holds the writer's lock for the rest of the test. */
function holding(session: Session): Fake {
  const api = fakeSessionsApi(session);
  const hang = () => new Promise<never>(() => undefined);
  api.change = (...args) => {
    api.calls.push({ method: 'change', args });
    return hang();
  };
  api.feedback = (...args) => {
    api.calls.push({ method: 'feedback', args });
    return hang();
  };
  api.sign = (...args) => {
    api.calls.push({ method: 'sign', args });
    return hang();
  };
  return api;
}

/** An owner's draft holding `items`. */
function draft(items: Session['content']['items']): Session {
  const base = museum({ state: 'draft', role: 'owner', revision: 0 });
  return { ...base, content: { ...base.content, items } };
}

async function pressEverything() {
  for (let pass = 0; pass < 2; pass += 1) {
    for (const button of screen.queryAllByRole('button')) {
      if (!button.isConnected || button.hasAttribute('disabled')) continue;
      await act(async () => {
        await user().click(button);
      });
    }
  }
}

const cases: [string, Session, ComponentType<{ ws: Workspace }>, () => Promise<void>][] = [
  [
    'Review',
    museum(),
    Review,
    async () => {
      const q1 = screen.getByRole('complementary', { name: 'Feedback on Q1' });
      await user().type(within(q1).getByLabelText('Comment on Q1'), 'Held');
      await user().click(within(q1).getByRole('button', { name: 'Post comment' }));
    },
  ],
  [
    'Backlog',
    draft([item('i1', 'Signs'), item('i2', 'Maps')]),
    Backlog,
    async () => {
      await user().click(screen.getByRole('button', { name: /· Signs/ }));
      await user().click(screen.getByRole('button', { name: 'Archive item' }));
    },
  ],
  [
    'Handover',
    draft([]),
    Handover,
    async () => {
      await user().click(await screen.findByRole('button', { name: 'Publish for review' }));
    },
  ],
];

test.each(cases)(
  '%s: while a write is in flight, no control sends another',
  async (_, session, View, start) => {
    const api = holding(session);
    render(<Harness api={api} initial={session} View={View} />);
    await start();
    expect(writes(api)).toHaveLength(1);
    await pressEverything();
    expect(writes(api)).toHaveLength(1);
  },
);
