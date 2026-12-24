// The user-event instance the UI tests drive the page with. Every event is still sent, in the same
// order, but back to back: the direct API's default `delay: 0` waits on a real timer after each
// event, which on a busy host made long keyboard sequences (a journey's Tab walks run to thousands
// of presses) slower than their limits while checking nothing more. A fresh instance per test, so
// no key or pointer state carries from one test to the next.
import { userEvent } from '@testing-library/user-event';
import { beforeEach } from 'vitest';

type User = ReturnType<typeof userEvent.setup>;

let current: User = userEvent.setup({ delay: null });
beforeEach(() => {
  current = userEvent.setup({ delay: null });
});

/** This test's user-event instance. */
export const user = (): User => current;
