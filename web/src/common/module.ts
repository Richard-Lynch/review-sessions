// managed by template-core: what a web module is. Each src/modules/<name>/module.tsx default-exports
// one; App.tsx finds them all (import.meta.glob), so adding or deleting a module is the whole change.
import type { ComponentType } from 'react';

export interface WebModule {
  /** The module's heading in the app. */
  title: string;
  /** What the module renders. */
  Component: ComponentType;
}

/** Every module found, ordered by title. */
export function sortModules(found: Record<string, { default: WebModule }>): WebModule[] {
  return Object.values(found)
    .map((module) => module.default)
    .sort((a, b) => a.title.localeCompare(b.title));
}
