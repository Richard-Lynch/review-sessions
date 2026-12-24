// The user-event instance the UI tests drive the page with. Every event is still sent, in the same
// order, but user-event's own waits are gone: the direct API's default `delay: 0` waited on a real
// timer after each event and each call. One real timer tick per call remains, from the testing
// library's async wrapper, so a walk of one Tab per call still costs a tick per press. A fresh
// instance per test, so no key or pointer state carries from one test to the next.
import type { UserEvent } from '@testing-library/user-event';
import { userEvent } from '@testing-library/user-event';
import { beforeEach } from 'vitest';

let current: UserEvent = userEvent.setup({ delay: null });
beforeEach(() => {
  current = userEvent.setup({ delay: null });
});

/** This test's user-event instance. */
export const user = (): UserEvent => current;
