import { render, screen, within } from '@testing-library/react';
import { useState } from 'react';
import { expect, test, vi } from 'vitest';

import { item } from '../test/museum.ts';
import { ItemEditor } from './ItemEditor.tsx';
import type { Sent } from './useWriter.ts';
import { user } from '../test/user.ts';

/** Opens and closes the editor as the backlog does; `save` answers when the test says so. */
function Host({ save }: { save: () => Promise<Sent> }) {
  const [open, setOpen] = useState(true);
  return (
    <>
      <button
        type="button"
        onClick={() => {
          setOpen(!open);
        }}
      >
        Toggle editor
      </button>
      {open && (
        <ItemEditor
          item={item('hours', 'Hours copy')}
          save={save}
          close={() => {
            setOpen(false);
          }}
        />
      )}
    </>
  );
}

/** A save answering each press in turn: 'unknown' may have landed; 'refused' and 'busy' did not. */
function answers(...each: Sent[]) {
  let n = 0;
  return vi.fn((): Promise<Sent> => {
    const next = each[Math.min(n++, each.length - 1)];
    if (next === undefined) throw new Error('answers() needs at least one answer');
    return Promise.resolve(next);
  });
}

function delayed() {
  let answer: (sent: Sent) => void = () => undefined;
  const save = () =>
    new Promise<Sent>((resolve) => {
      answer = resolve;
    });
  return {
    save,
    answer: (sent: Sent) => {
      answer(sent);
    },
  };
}

test('Cancel is locked while a save is in flight', async () => {
  const pending = delayed();
  render(<Host save={pending.save} />);
  const form = screen.getByRole('form', { name: /Edit/ });
  await user().type(within(form).getByLabelText('Title'), ' (draft)');
  await user().click(within(form).getByRole('button', { name: 'Save item' }));
  expect(within(form).getByRole('button', { name: 'Cancel' })).toBeDisabled();
  pending.answer('saved');
  await screen.findByRole('button', { name: 'Toggle editor' });
  await vi.waitFor(() => {
    expect(screen.queryByRole('form', { name: /Edit/ })).toBeNull();
  });
});

test("a save's late answer never closes an editor opened after it", async () => {
  const pending = delayed();
  render(<Host save={pending.save} />);
  const first = screen.getByRole('form', { name: /Edit/ });
  await user().type(within(first).getByLabelText('Title'), ' (first)');
  await user().click(within(first).getByRole('button', { name: 'Save item' }));
  // The editor goes away while its save is in flight, and a new one opens with a new draft.
  await user().click(screen.getByRole('button', { name: 'Toggle editor' }));
  await user().click(screen.getByRole('button', { name: 'Toggle editor' }));
  const second = screen.getByRole('form', { name: /Edit/ });
  await user().clear(within(second).getByLabelText('Owner'));
  await user().type(within(second).getByLabelText('Owner'), 'Ada');
  pending.answer('saved');
  await new Promise((resolve) => setTimeout(resolve, 20));
  const still = screen.getByRole('form', { name: /Edit/ });
  expect(within(still).getByLabelText('Owner')).toHaveValue('Ada');
});

test('a save that landed but whose answer was lost is not reported as someone else’s change', async () => {
  const before = item('hours', 'Hours copy');
  const save = answers('unknown'); // the answer was lost: the form stays open
  const close = vi.fn();
  const { rerender } = render(<ItemEditor item={before} save={save} close={close} />);
  const title = screen.getByLabelText('Title');
  await user().clear(title);
  await user().type(title, 'Opening hours');
  await user().click(screen.getByRole('button', { name: 'Save item' }));
  expect(save).toHaveBeenCalledTimes(1);
  // A reload shows the save did land: the item now holds the reader's own title.
  rerender(<ItemEditor item={{ ...before, title: 'Opening hours' }} save={save} close={close} />);
  await user().click(screen.getByRole('button', { name: 'Save item' }));
  expect(screen.queryByText(/Someone else changed/)).toBeNull();
  expect(save).toHaveBeenCalledTimes(2);
});

test('a clash notice already shown goes once a reload shows the reader’s own lost-answer save', async () => {
  const before = item('hours', 'Hours copy');
  const save = answers('unknown');
  const close = vi.fn();
  const { rerender } = render(<ItemEditor item={before} save={save} close={close} />);
  const title = screen.getByLabelText('Title');
  await user().clear(title);
  await user().type(title, 'Mine');
  // Another client saved first: the first press shows the clash and sends nothing.
  rerender(<ItemEditor item={{ ...before, title: 'Theirs' }} save={save} close={close} />);
  await user().click(screen.getByRole('button', { name: 'Save item' }));
  expect(screen.getByText(/Someone else changed title/)).toBeInTheDocument();
  expect(save).not.toHaveBeenCalled();
  // Save again replaces theirs: it lands, but the answer is lost; the reload shows "Mine".
  await user().click(screen.getByRole('button', { name: 'Save item' }));
  expect(save).toHaveBeenCalledTimes(1);
  rerender(<ItemEditor item={{ ...before, title: 'Mine' }} save={save} close={close} />);
  expect(screen.queryByText(/Someone else changed/)).toBeNull();
});

test('the reader’s own landed value is not blamed on someone else when the field is edited again', async () => {
  const before = item('hours', 'Hours copy');
  const save = answers('unknown');
  const close = vi.fn();
  const { rerender } = render(<ItemEditor item={before} save={save} close={close} />);
  const title = screen.getByLabelText('Title');
  await user().clear(title);
  await user().type(title, 'Opening hours');
  await user().click(screen.getByRole('button', { name: 'Save item' }));
  rerender(<ItemEditor item={{ ...before, title: 'Opening hours' }} save={save} close={close} />);
  await user().clear(title);
  await user().type(title, 'Opening Hours');
  await user().click(screen.getByRole('button', { name: 'Save item' }));
  expect(screen.queryByText(/Someone else changed/)).toBeNull();
  expect(save).toHaveBeenCalledTimes(2);
});

test('a change by someone else after the reader’s lost-answer save is still reported', async () => {
  const before = item('hours', 'Hours copy');
  const save = answers('unknown');
  const close = vi.fn();
  const { rerender } = render(<ItemEditor item={before} save={save} close={close} />);
  const title = screen.getByLabelText('Title');
  await user().clear(title);
  await user().type(title, 'Opening hours');
  await user().click(screen.getByRole('button', { name: 'Save item' }));
  rerender(<ItemEditor item={{ ...before, title: 'Gallery times' }} save={save} close={close} />);
  await user().click(screen.getByRole('button', { name: 'Save item' }));
  expect(screen.getByText(/Someone else changed title/)).toBeInTheDocument();
  expect(save).toHaveBeenCalledTimes(1);
});

test.each([
  ['never sent because the writer was busy', 'busy'],
  ['refused as a stale version', 'refused'],
  ['refused as invalid', 'refused'],
] as const)(
  'a value whose save was %s, then saved by someone else, is still reported as their change',
  async (_row, first) => {
    const before = item('hours', 'Hours copy');
    const save = answers(first, 'saved');
    const close = vi.fn();
    const { rerender } = render(<ItemEditor item={before} save={save} close={close} />);
    const title = screen.getByLabelText('Title');
    await user().clear(title);
    await user().type(title, 'Opening hours');
    await user().click(screen.getByRole('button', { name: 'Save item' }));
    // That press never landed; another editor then saved the same title.
    rerender(<ItemEditor item={{ ...before, title: 'Opening hours' }} save={save} close={close} />);
    await user().clear(title);
    await user().type(title, 'Gallery hours');
    await user().click(screen.getByRole('button', { name: 'Save item' }));
    expect(screen.getByText(/Someone else changed title/)).toBeInTheDocument();
    expect(save).toHaveBeenCalledTimes(1);
  },
);

test('a lost-answer value stays the reader’s own after a later save of the field is refused', async () => {
  const before = item('hours', 'Hours copy');
  const save = answers('unknown', 'refused', 'saved');
  const close = vi.fn();
  const { rerender } = render(<ItemEditor item={before} save={save} close={close} />);
  const title = screen.getByLabelText('Title');
  await user().clear(title);
  await user().type(title, 'Opening hours'); // lands, answer lost
  await user().click(screen.getByRole('button', { name: 'Save item' }));
  await user().clear(title);
  await user().type(title, 'Opening Hours'); // refused as stale
  await user().click(screen.getByRole('button', { name: 'Save item' }));
  // The reload shows the first value, which was the reader's own.
  rerender(<ItemEditor item={{ ...before, title: 'Opening hours' }} save={save} close={close} />);
  await user().click(screen.getByRole('button', { name: 'Save item' }));
  expect(screen.queryByText(/Someone else changed/)).toBeNull();
  expect(save).toHaveBeenCalledTimes(3);
  expect(close).toHaveBeenCalled();
});

test('after several lost-answer saves a different value from someone else is still reported', async () => {
  const before = item('hours', 'Hours copy');
  const save = answers('unknown', 'refused');
  const close = vi.fn();
  const { rerender } = render(<ItemEditor item={before} save={save} close={close} />);
  const title = screen.getByLabelText('Title');
  await user().clear(title);
  await user().type(title, 'Opening hours');
  await user().click(screen.getByRole('button', { name: 'Save item' }));
  await user().clear(title);
  await user().type(title, 'Opening Hours');
  await user().click(screen.getByRole('button', { name: 'Save item' }));
  rerender(<ItemEditor item={{ ...before, title: 'Gallery times' }} save={save} close={close} />);
  await user().click(screen.getByRole('button', { name: 'Save item' }));
  expect(screen.getByText(/Someone else changed title/)).toBeInTheDocument();
  expect(save).toHaveBeenCalledTimes(2);
});

test('a save that landed closes the editor, and what it sent is not kept', async () => {
  const save = answers('saved');
  const close = vi.fn();
  render(<ItemEditor item={item('hours', 'Hours copy')} save={save} close={close} />);
  const title = screen.getByLabelText('Title');
  await user().clear(title);
  await user().type(title, 'Opening hours');
  await user().click(screen.getByRole('button', { name: 'Save item' }));
  expect(close).toHaveBeenCalledTimes(1);
});

test('an earlier lost-answer value is still the reader’s own after a later one, while others are reported', async () => {
  const before = item('hours', 'Hours copy');
  const close = vi.fn();
  // Two saves of different values, both without an answer: either may have landed.
  const twice = async (save: ReturnType<typeof answers>) => {
    const view = render(<ItemEditor item={before} save={save} close={close} />);
    const title = screen.getByLabelText('Title');
    await user().clear(title);
    await user().type(title, 'Opening hours');
    await user().click(screen.getByRole('button', { name: 'Save item' }));
    await user().clear(title);
    await user().type(title, 'Opening Hours');
    await user().click(screen.getByRole('button', { name: 'Save item' }));
    return { ...view, title };
  };
  // The reload shows the first value: the reader's own, so a new value saves with no notice.
  const mine = answers('unknown', 'unknown', 'saved');
  const first = await twice(mine);
  first.rerender(
    <ItemEditor item={{ ...before, title: 'Opening hours' }} save={mine} close={close} />,
  );
  await user().clear(first.title);
  await user().type(first.title, 'Gallery hours');
  await user().click(screen.getByRole('button', { name: 'Save item' }));
  expect(screen.queryByText(/Someone else changed/)).toBeNull();
  expect(mine).toHaveBeenCalledTimes(3);
  first.unmount();
  // The reload shows a value neither save sent: someone else's, so the notice appears.
  const theirs = answers('unknown', 'unknown');
  const second = await twice(theirs);
  second.rerender(
    <ItemEditor item={{ ...before, title: 'Visitor times' }} save={theirs} close={close} />,
  );
  await user().click(screen.getByRole('button', { name: 'Save item' }));
  expect(screen.getByText(/Someone else changed title/)).toBeInTheDocument();
  expect(theirs).toHaveBeenCalledTimes(2);
});

test('remembered lost-answer values are kept apart per field', async () => {
  const before = item('hours', 'Hours copy');
  const save = answers('unknown');
  const close = vi.fn();
  const { rerender } = render(<ItemEditor item={before} save={save} close={close} />);
  const title = screen.getByLabelText('Title');
  const owner = screen.getByLabelText('Owner');
  await user().clear(title);
  await user().type(title, 'Opening hours');
  await user().clear(owner);
  await user().type(owner, 'ada');
  await user().click(screen.getByRole('button', { name: 'Save item' }));
  // The reload shows the reader's own title, and an owner someone else set to the very text the
  // reader sent as the title: remembered for title only, it is still their change to owner.
  rerender(
    <ItemEditor
      item={{ ...before, title: 'Opening hours', owner: 'Opening hours' }}
      save={save}
      close={close}
    />,
  );
  await user().click(screen.getByRole('button', { name: 'Save item' }));
  const notice = screen.getByText(/Someone else changed/);
  expect(notice).toHaveTextContent('Someone else changed owner since');
  expect(notice).not.toHaveTextContent('title');
  expect(save).toHaveBeenCalledTimes(1);
});
