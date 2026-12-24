// @vitest-environment node
// The sign-off digest's test vectors, run by a second, independent client: a small serialiser
// here (object keys sorted by UTF-16 code units, strings and numbers as JSON.stringify writes
// them, no whitespace) and SHA-256 of its UTF-8 bytes must give exactly the canonical text and the
// digest the server's vectors record (https://github.com/Richard-Lynch/review-sessions/issues/24).
import { expect, test } from 'vitest';
import { z } from 'zod';

import file from '../../../../../docs/examples/digest-vectors.json';

const { vectors } = z
  .object({
    vectors: z.array(
      z.object({ name: z.string(), input: z.unknown(), canonical: z.string(), digest: z.string() }),
    ),
  })
  .parse(file);

/** RFC 8785 for what JSON can hold: JSON.stringify already writes strings and numbers its way. */
function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(',')}]`;
  if (value !== null && typeof value === 'object') {
    // The default comparison orders strings by UTF-16 code units, as the scheme requires.
    const entries = Object.entries(value).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
    return `{${entries.map(([k, v]) => `${JSON.stringify(k)}:${canonical(v)}`).join(',')}}`;
  }
  return JSON.stringify(value);
}

async function digest(text: string): Promise<string> {
  const hash = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
  const hex = [...new Uint8Array(hash)].map((b) => b.toString(16).padStart(2, '0')).join('');
  return `sha256:${hex}`;
}

test('the vectors file holds both the basic and the extended vector', () => {
  expect(vectors.map((v) => v.name)).toEqual(['basic', 'extended']);
});

test.each(vectors)('the $name vector gives the recorded canonical text and digest', async (v) => {
  const text = canonical(v.input);
  expect(text).toBe(v.canonical);
  expect(await digest(text)).toBe(v.digest);
});
