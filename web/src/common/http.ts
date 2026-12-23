// managed by template-core: the HTTP client every module's adapters use. It calls the app's own
// origin (in dev, the Vite server proxies /api to the python app), parses each answer with the
// module's zod schema, and turns every failure into one of common/errors.ts's classes.
import type { z } from 'zod';

import { HttpError, NetworkError, ResponseShapeError } from './errors.ts';

export type Query = Record<string, string>;

export interface HttpClient {
  /** GET `path` (with `query`), parsed by `schema`. */
  get<T>(path: string, schema: z.ZodType<T>, query?: Query): Promise<T>;
  /** POST `body` as JSON to `path`, the answer parsed by `schema`. */
  post<T>(path: string, body: unknown, schema: z.ZodType<T>): Promise<T>;
}

/** A client over `send` (the global fetch by default; tests pass their own). */
export function createHttpClient(
  send: typeof fetch = (input, init) => fetch(input, init),
): HttpClient {
  async function request<T>(url: string, init: RequestInit, schema: z.ZodType<T>): Promise<T> {
    let response: Response;
    try {
      response = await send(url, init);
    } catch (error) {
      throw new NetworkError(url, error);
    }
    if (!response.ok) {
      throw new HttpError(url, response.status);
    }
    const parsed = schema.safeParse(await response.json().catch(() => undefined));
    if (!parsed.success) {
      throw new ResponseShapeError(url, parsed.error.message);
    }
    return parsed.data;
  }

  return {
    get: (path, schema, query) => {
      const url = query ? `${path}?${new URLSearchParams(query).toString()}` : path;
      return request(url, { headers: { accept: 'application/json' } }, schema);
    },
    post: (path, body, schema) =>
      request(
        path,
        {
          method: 'POST',
          headers: { accept: 'application/json', 'content-type': 'application/json' },
          body: JSON.stringify(body),
        },
        schema,
      ),
  };
}
