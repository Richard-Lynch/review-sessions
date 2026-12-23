// The session the page shows, and the one rule for replacing it: its version never moves
// backwards. A replayed retry answers with the snapshot the server first committed, which can be
// older than what a reload has shown since. That answer is not shown; the latest is read instead.
// Every answer shown counts in `loaded`, so a reload of an unchanged session still refetches what
// failed.
import { useCallback, useRef, useState } from 'react';

import type { Session } from '../domain/schemas.ts';
import type { SessionsApi } from '../ports/SessionsApi.ts';

export interface Latest {
  current: { session: Session; loaded: number } | undefined;
  /** Show `next`, unless it is older than the session shown; then read the latest instead. */
  show: (next: Session) => void;
  /** Show nothing (the reader left for the index). */
  forget: () => void;
}

/** `wanted(id)` says whether an answer for `id` is still for the session the reader is on. */
export function useLatest(
  api: SessionsApi,
  wanted: (id: string) => boolean,
  initial?: Session,
): Latest {
  const [current, setCurrent] = useState(initial && { session: initial, loaded: 0 });
  const newest = useRef(initial);
  const accept = useCallback(
    (next: Session): boolean => {
      if (!wanted(next.id)) return false;
      const shown = newest.current;
      if (shown?.id === next.id && next.version < shown.version) return false;
      newest.current = next;
      setCurrent((was) => ({ session: next, loaded: (was?.loaded ?? 0) + 1 }));
      return true;
    },
    [wanted],
  );
  const show = useCallback(
    (next: Session) => {
      if (accept(next) || !wanted(next.id)) return;
      // Older than what is shown: keep the newer view and read the latest.
      void api.read(next.id).then(accept, () => undefined); // on failure the newer view stays
    },
    [accept, api, wanted],
  );
  const forget = useCallback(() => {
    newest.current = undefined;
    setCurrent(undefined);
  }, []);
  return { current, show, forget };
}
