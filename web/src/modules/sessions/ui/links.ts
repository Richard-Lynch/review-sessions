// Stable links to a session, and the import box's parsing: shared by the index and the page.
import type { Portable } from '../domain/schemas.ts';
import { portable } from '../domain/schemas.ts';

export function link(id: string): string {
  return `#session=${encodeURIComponent(id)}`;
}

/**
 * A pasted package's retry identity: the text with JSON-insignificant whitespace outside strings
 * removed. The server fingerprints the parsed package, so a re-paste that differs only there (a
 * trailing newline, re-indentation) is the same import; number lexemes, everything inside strings
 * and key order are left exactly as pasted, since JavaScript would read some of them alike.
 */
export function packageIdentity(text: string): string {
  let out = '';
  let inString = false;
  let escaped = false;
  for (const ch of text) {
    if (inString) {
      out += ch;
      if (escaped) escaped = false;
      else if (ch === '\\') escaped = true;
      else if (ch === '"') inString = false;
    } else if (ch === '"') {
      inString = true;
      out += ch;
    } else if (ch !== ' ' && ch !== '\t' && ch !== '\n' && ch !== '\r') {
      out += ch;
    }
  }
  return out;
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
