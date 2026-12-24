// One definition of unsaved input. Every form that holds typed input reports it with `useDraft`
// for as long as it is mounted, and the page asks before anything would discard it (leaving a
// session, disconnecting, a link to another session, closing or reloading the tab). A kept retry
// stamp is not a draft: it holds no typed text, and the writer keeps it across a leave.
import { createContext, useContext, useEffect, useId, useMemo, useRef } from 'react';

export interface Drafts {
  /** The form with this id holds typed input not yet saved, at `place`; null when it holds none. */
  report(id: string, place: string | null): void;
  /** Whether any mounted form holds typed input. */
  any(): boolean;
  /** Where typed input is held, each place once, in the order it was first typed. */
  places(): string[];
}

/** The place's names around a form, outermost first: a tab, then a card or an item. */
export const PlaceContext = createContext<readonly string[]>([]);

export function useDrafts(): Drafts {
  const typed = useRef(new Map<string, string>());
  return useMemo(
    () => ({
      report(id, place) {
        if (place === null) typed.current.delete(id);
        else typed.current.set(id, place);
      },
      any: () => typed.current.size > 0,
      places: () => [...new Set(typed.current.values())],
    }),
    [],
  );
}

export const DraftsContext = createContext<Drafts | undefined>(undefined);

/**
 * Report whether the calling form holds typed input, for as long as it is mounted. `where` names
 * the form as the reader sees it; the places around it (its tab, its card or item) are added.
 */
export function useDraft(typed: boolean, where: string): void {
  const drafts = useContext(DraftsContext);
  const around = useContext(PlaceContext);
  const id = useId();
  const place = [...around, where].join(': ');
  useEffect(() => {
    drafts?.report(id, typed ? place : null);
    return () => {
      drafts?.report(id, null);
    };
  }, [drafts, id, typed, place]);
}

/** A Drafts for one region: forwards every report, and tells `typed` when the region's state flips. */
export function scopedDrafts(parent: Drafts | undefined, typed: (now: boolean) => void): Drafts {
  const ids = new Set<string>();
  return {
    report(id, place) {
      parent?.report(id, place);
      const before = ids.size > 0;
      if (place === null) ids.delete(id);
      else ids.add(id);
      if (before !== ids.size > 0) typed(ids.size > 0);
    },
    any: () => (parent ? parent.any() : ids.size > 0),
    places: () => parent?.places() ?? [],
  };
}
