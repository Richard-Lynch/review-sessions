// The sessions port over /api/sessions/v1 and common/http.ts. The reader's Bearer token goes on
// every request; the server maps it to the actor, so no request names one.
//
// common/http.ts reports a refusal as a bare status and parses only JSON, while contract I sends
// {detail, recovery} with every refusal and exports by actual MIME type. So `send` reads a
// refusal's body itself and throws a Refusal (which http.ts wraps as a NetworkError's cause, unwrapped
// below), and downloads go through `send` directly. Template report:
// https://github.com/Richard-Lynch/template-core/issues/241
import { createHttpClient } from '../../../common/http.ts';
import { NetworkError, ResponseShapeError } from '../../../common/errors.ts';
import {
  IDENTIFIER,
  catalog,
  historyPage,
  impacts,
  portable,
  problem,
  readiness,
  recordView,
  revision,
  session,
} from '../domain/schemas.ts';
import type { Connect, Download, Write } from '../ports/SessionsApi.ts';
import { Refusal } from '../ports/SessionsApi.ts';

export const BASE = '/api/sessions/v1';

/** A refusal's own words, or the status alone when its body is not contract I's. */
async function refusal(response: Response): Promise<Refusal> {
  const body = problem.safeParse(await response.json().catch(() => undefined));
  return body.success
    ? new Refusal(response.status, body.data.detail, body.data.recovery)
    : new Refusal(response.status, `HTTP ${String(response.status)}`, 'Reload and try again.');
}

function unwrap(error: unknown): never {
  throw error instanceof NetworkError && error.cause instanceof Refusal ? error.cause : error;
}

const FILENAME = /filename="?([^";]+)"?/;

/** Whether `text` is one JSON object: only then is it embedded, unchanged, in a request body. */
function isPackage(text: string): boolean {
  try {
    return portable.safeParse(JSON.parse(text)).success;
  } catch {
    return false;
  }
}

export function httpSessionsApi(fetcher: typeof fetch = (i, init) => fetch(i, init)): Connect {
  return (token) => {
    const send: typeof fetch = async (url, init) => {
      const headers = new Headers(init?.headers);
      headers.set('authorization', `Bearer ${token}`);
      const response = await fetcher(url, { ...init, headers, cache: 'no-store' });
      if (!response.ok) throw await refusal(response);
      return response;
    };
    const http = createHttpClient(send);
    /** `send` for a body read here: a refusal stays one, anything else is a network failure. */
    const raw = async (url: string, init: RequestInit) => {
      try {
        return await send(url, init);
      } catch (error) {
        if (error instanceof Refusal) throw error;
        throw new NetworkError(url, error);
      }
    };
    // Every segment is an ID the server would accept (IDENTIFIER: no `/`, `\`, `?`, `#`, `%`,
    // whitespace or control character) and not a dot segment, which URL parsing resolves; it is
    // then encoded. So no ID, however it arrived (a crafted #session= link), reaches another route.
    const segment = (part: string) => {
      if (part === '.' || part === '..' || !IDENTIFIER.test(part)) {
        throw new Refusal(404, `No record ${JSON.stringify(part)}`, 'Pick another record.');
      }
      return encodeURIComponent(part);
    };
    const at = (id: string, ...rest: string[]) => [BASE, ...[id, ...rest].map(segment)].join('/');
    // Each request builds its path inside the promise, so a refused ID rejects like any refusal.
    const run = <T>(request: () => Promise<T>) => Promise.resolve().then(request).catch(unwrap);
    const post = (path: () => string, body: unknown) => run(() => http.post(path(), body, session));
    const write = (w: Write) => ({ version: w.version, retry_key: w.retry_key });

    return {
      list: (cursor) => http.get(BASE, catalog, { cursor: String(cursor) }).catch(unwrap),
      create: (content, retryKey) => post(() => BASE, { content, retry_key: retryKey }),
      read: (id) => run(() => http.get(at(id), session)),
      change: (id, w, command) => post(() => at(id, 'change'), { ...write(w), command }),
      feedback: (id, w, input) => post(() => at(id, 'feedback'), { ...write(w), ...input }),
      sign: (id, w, number, exceptions) =>
        post(() => at(id, 'sign'), { ...write(w), revision: number, exceptions }),
      history: (id, cursor) =>
        run(() => http.get(at(id, 'history'), historyPage, { cursor: String(cursor) })),
      revision: (id, number) => run(() => http.get(at(id, 'revisions', String(number)), revision)),
      record: (id, recordId, number) =>
        run(() => http.get(at(id, 'records', recordId), recordView, { revision: String(number) })),
      impacts: (id, number) =>
        run(() => http.get(at(id, 'impacts'), impacts, { revision: String(number) })),
      readiness: (id, number) =>
        run(() => http.get(at(id, 'readiness'), readiness, { revision: String(number) })),
      async exportRevision(id, format, number): Promise<Download> {
        const query = new URLSearchParams({ format, revision: String(number) });
        const url = `${at(id, 'export')}?${query.toString()}`;
        let response: Response;
        try {
          response = await send(url, { headers: { accept: 'text/html, application/json' } });
        } catch (error) {
          if (error instanceof Refusal) throw error;
          throw new NetworkError(url, error);
        }
        const mediaType = (response.headers.get('content-type') ?? '').split(';')[0]?.trim() ?? '';
        const expected = format === 'html' ? 'text/html' : 'application/json';
        if (mediaType !== expected)
          throw new ResponseShapeError(url, `sent ${mediaType || 'no type'}`);
        const named = FILENAME.exec(response.headers.get('content-disposition') ?? '')?.[1];
        return {
          blob: await response.blob(),
          mediaType,
          filename: named ?? `${id}-r${String(number)}.${format}`,
        };
      },
      // A package is passed on as text, never parsed and re-serialised: JavaScript numbers would
      // round an integer above 2^53 and turn 1.0 into 1, and the server compares both.
      exportPackage: (id) =>
        run(async () => {
          const url = at(id, 'package');
          const text = await raw(url, { headers: { accept: 'application/json' } }).then((r) =>
            r.text(),
          );
          if (!isPackage(text)) throw new ResponseShapeError(url, 'not a JSON object');
          return text;
        }),
      importPackage: (text, retryKey) =>
        run(async () => {
          const url = `${BASE}/import`;
          if (!isPackage(text)) {
            throw new Refusal(
              422,
              'A package is a JSON object.',
              'Paste the exported package unchanged.',
            );
          }
          const response = await raw(url, {
            method: 'POST',
            headers: { accept: 'application/json', 'content-type': 'application/json' },
            body: `{"package":${text},"retry_key":${JSON.stringify(retryKey)}}`,
          });
          const made = session.safeParse(await response.json().catch(() => undefined));
          if (!made.success) throw new ResponseShapeError(url, made.error.message);
          return made.data;
        }),
    };
  };
}
