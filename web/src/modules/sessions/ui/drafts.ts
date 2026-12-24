// One definition of unsaved input. Every form that holds typed input reports it with `useDraft`
// for as long as it is mounted, and the page asks before anything would discard it (leaving a
// session, disconnecting, a link to another session, closing or reloading the tab). A kept retry
// stamp is not a draft: it holds no typed text, and the writer keeps it across a leave.
import { createContext, useContext, useEffect, useId, useMemo, useRef } from 'react';

export interface Drafts {
  /** `typed`: the form with this id holds typed input that is not saved. */
  report(id: string, typed: boolean): void;
  /** Whether any mounted form holds typed input. */
  any(): boolean;
}

export function useDrafts(): Drafts {
  const typed = useRef(new Set<string>());
  return useMemo(
    () => ({
      report(id, now) {
        if (now) typed.current.add(id);
        else typed.current.delete(id);
      },
      any: () => typed.current.size > 0,
    }),
    [],
  );
}

export const DraftsContext = createContext<Drafts | undefined>(undefined);

/** Report whether the calling form holds typed input, for as long as it is mounted. */
export function useDraft(typed: boolean): void {
  const drafts = useContext(DraftsContext);
  const id = useId();
  useEffect(() => {
    drafts?.report(id, typed);
    return () => {
      drafts?.report(id, false);
    };
  }, [drafts, id, typed]);
}

/** A Drafts for one region: forwards every report, and tells `typed` when the region's state flips. */
export function scopedDrafts(parent: Drafts | undefined, typed: (now: boolean) => void): Drafts {
  const ids = new Set<string>();
  return {
    report(id, now) {
      parent?.report(id, now);
      const before = ids.size > 0;
      if (now) ids.add(id);
      else ids.delete(id);
      if (before !== ids.size > 0) typed(ids.size > 0);
    },
    any: () => (parent ? parent.any() : ids.size > 0),
  };
}
