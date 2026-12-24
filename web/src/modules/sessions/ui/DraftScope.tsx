// One region of the page (a card, a backlog item) that tells its owner whether it holds unsent
// text, so text kept in a hidden region can be named where the reader can see it. Every report
// still reaches the page's own drafts, which the leave prompt asks about.
import type { Dispatch, ReactNode, SetStateAction } from 'react';
import { useContext, useMemo } from 'react';

import { DraftsContext, scopedDrafts } from './drafts.ts';

/** Marks `id` in `holding` while anything inside holds unsent text. */
export function DraftScope({
  id,
  holding,
  children,
}: {
  id: string;
  holding: Dispatch<SetStateAction<string[]>>;
  children: ReactNode;
}) {
  const parent = useContext(DraftsContext);
  const drafts = useMemo(
    () =>
      scopedDrafts(parent, (now) => {
        holding((all) => {
          const rest = all.filter((x) => x !== id);
          return now ? [...rest, id] : rest;
        });
      }),
    [parent, id, holding],
  );
  return <DraftsContext value={drafts}>{children}</DraftsContext>;
}
