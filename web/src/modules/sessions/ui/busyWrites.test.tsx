// While a write is in flight, no other control sends one: each panel holds a write open, then
// types into every empty text box and presses every enabled button, three times over, so forms
// those buttons open are filled and reached too, and buttons an earlier press hid come back. A
// control that wrote around the writer's lock would reach the API here; one that uses the writer
// is told "Busy" (useWriter.test.ts holds that every locked write says so). Typing matters: a save
// with nothing changed, or a post with no text, sends nothing whatever the lock does.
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
  for (let pass = 0; pass < 3; pass += 1) {
    for (const box of screen.queryAllByRole('textbox')) {
      if (!(box instanceof HTMLInputElement || box instanceof HTMLTextAreaElement)) continue;
      if (!box.isConnected || box.readOnly || box.disabled || box.value) continue;
      // A typed quote must be words of the card, so an 'x' there would hold every post back.
      if (box.labels?.[0]?.textContent.startsWith('Quote from')) continue;
      await act(async () => {
        await user().type(box, 'x');
      });
    }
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
