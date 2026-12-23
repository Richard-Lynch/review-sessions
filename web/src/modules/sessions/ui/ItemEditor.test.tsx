import { render, screen, within } from '@testing-library/react';
import { userEvent } from '@testing-library/user-event';
import { useState } from 'react';
import { expect, test, vi } from 'vitest';

import { item } from '../test/museum.ts';
import { ItemEditor } from './ItemEditor.tsx';

/** Opens and closes the editor as the backlog does; `save` answers when the test says so. */
function Host({ save }: { save: () => Promise<boolean> }) {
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

function delayed() {
  let answer: (ok: boolean) => void = () => undefined;
  const save = () =>
    new Promise<boolean>((resolve) => {
      answer = resolve;
    });
  return {
    save,
    answer: (ok: boolean) => {
      answer(ok);
    },
  };
}

test('Cancel is locked while a save is in flight', async () => {
  const pending = delayed();
  render(<Host save={pending.save} />);
  const form = screen.getByRole('form', { name: /Edit/ });
  await userEvent.type(within(form).getByLabelText('Title'), ' (draft)');
  await userEvent.click(within(form).getByRole('button', { name: 'Save item' }));
  expect(within(form).getByRole('button', { name: 'Cancel' })).toBeDisabled();
  pending.answer(true);
  await screen.findByRole('button', { name: 'Toggle editor' });
  await vi.waitFor(() => {
    expect(screen.queryByRole('form', { name: /Edit/ })).toBeNull();
  });
});

test("a save's late answer never closes an editor opened after it", async () => {
  const pending = delayed();
  render(<Host save={pending.save} />);
  const first = screen.getByRole('form', { name: /Edit/ });
  await userEvent.type(within(first).getByLabelText('Title'), ' (first)');
  await userEvent.click(within(first).getByRole('button', { name: 'Save item' }));
  // The editor goes away while its save is in flight, and a new one opens with a new draft.
  await userEvent.click(screen.getByRole('button', { name: 'Toggle editor' }));
  await userEvent.click(screen.getByRole('button', { name: 'Toggle editor' }));
  const second = screen.getByRole('form', { name: /Edit/ });
  await userEvent.clear(within(second).getByLabelText('Owner'));
  await userEvent.type(within(second).getByLabelText('Owner'), 'Ada');
  pending.answer(true);
  await new Promise((resolve) => setTimeout(resolve, 20));
  const still = screen.getByRole('form', { name: /Edit/ });
  expect(within(still).getByLabelText('Owner')).toHaveValue('Ada');
});
