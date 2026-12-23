// Stable links to a session, and the import box's parsing: shared by the index and the page.
import type { Portable } from '../domain/schemas.ts';
import { portable } from '../domain/schemas.ts';

export function link(id: string): string {
  return `#session=${encodeURIComponent(id)}`;
}

/** The package in `source`, or why it is not one. */
export function parsePackage(source: string): Portable | string {
  let json: unknown;
  try {
    json = JSON.parse(source);
  } catch {
    return 'This is not JSON. Paste the exported package unchanged.';
  }
  const parsed = portable.safeParse(json);
  return parsed.success ? parsed.data : 'A package is a JSON object.';
}

/** The session id in a #session=<id> link, if any. */
export function linked(hash: string): string | undefined {
  const m = /^#session=(.+)$/.exec(hash);
  if (!m?.[1]) return undefined;
  try {
    return decodeURIComponent(m[1]);
  } catch {
    // A malformed escape (a mistyped or truncated link) opens the index, not an error.
    return undefined;
  }
}
