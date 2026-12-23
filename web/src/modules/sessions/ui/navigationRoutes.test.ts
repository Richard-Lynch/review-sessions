// Every route that changes what the page shows (and so unmounts the forms in view) goes through
// the leave guard, or says in a `leave-guard:` comment why it does not ask. A new route that
// skips both fails here, naming its line. This reads the source: it holds the routes written in
// SessionsPage and SessionIndex, the only places that change the view.
//
// Its limit: it is a source check, not a proof. A call counts as guarded when `leave(` or a
// `leave-guard:` reason appears within the 8 lines up to it, so a route written just below a
// guarded one could pass unguarded, and a route added in another file is not seen.
import { expect, test } from 'vitest';

import index from './SessionIndex.tsx?raw';
import page from './SessionsPage.tsx?raw';

/**
 * The calls that change the view: open or list a session, change the wanted one, disconnect. (A
 * tab's `choose` is not one: every panel stays mounted.)
 */
const ROUTE = /\b(index|open|disconnect|setWanted|setApi)\(|=\{index\}/;
/** How far back an enclosing `leave(` or a reason may sit. */
const WINDOW = 8;

function unguarded(source: string, defined: string[]): string[] {
  const lines = source.split('\n');
  const out: string[] = [];
  let inside: string | null = null;
  let depth = 0;
  lines.forEach((line, i) => {
    // The routes' own bodies (`function open(...) { ... }`) are the routes, not callers.
    const def = defined.find((name) => new RegExp(`^\\s*(export )?function ${name}\\(`).test(line));
    if (def) {
      inside = def;
      depth = 0;
    }
    if (inside) {
      depth += (line.match(/\{/g) ?? []).length - (line.match(/\}/g) ?? []).length;
      if (depth <= 0 && !def) inside = null;
      return;
    }
    if (!ROUTE.test(line) || /^\s*(\/\/|\*|\/\*\*)/.test(line)) return;
    if (/^\s*(\w+\??: |const \w+ = useCallback)/.test(line)) return; // a prop type or definition
    const before = lines.slice(Math.max(0, i - WINDOW), i + 1).join('\n');
    if (before.includes('leave(') || before.includes('leave-guard:')) return;
    out.push(`${String(i + 1)}: ${line.trim()}`);
  });
  return out;
}

test('every route in the sessions page asks first or says why not', () => {
  expect(unguarded(page, ['open', 'index', 'leave', 'SessionsPage'])).toEqual([]);
});

test('the index opens a session only through finish (asking first) or choose', () => {
  // `open` here follows a sent create or import, in `finish`, which asks through the page's guard
  // when the other form holds text; an existing session is opened by `choose`, which the page
  // guards.
  const start = index.indexOf('  function finish(');
  const end = index.indexOf('\n  }\n', start);
  const lines = index.split('\n');
  let at = 0;
  const outside = lines.filter((line) => {
    const here = at;
    at += line.length + 1;
    return /\bopen\(/.test(line) && (here < start || here > end);
  });
  expect(start).toBeGreaterThan(0);
  expect(outside).toEqual([]);
  expect(index.slice(start, end)).toMatch(/ask\(/);
  expect(index).toMatch(/choose\(s\.id\)/);
});

test('the check finds a route that skips the guard', () => {
  const bad = ['function Thing() {', '  return <button onClick={index}>Go</button>;', '}'].join(
    '\n',
  );
  expect(unguarded(bad, [])).toEqual(['2: return <button onClick={index}>Go</button>;']);
});
