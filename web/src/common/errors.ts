// managed by template-core: the errors an adapter raises, whatever the transport. A module's UI shows
// them with `describe`, and its tests assert on the class, never on a transport's own error.

/** The server answered, but not with success. */
export class HttpError extends Error {
  override name = 'HttpError';
  readonly url: string;
  readonly status: number;

  constructor(url: string, status: number) {
    super(`${url}: HTTP ${String(status)}`);
    this.url = url;
    this.status = status;
  }
}

/** The server's answer did not have the shape the module's domain schema says. */
export class ResponseShapeError extends Error {
  override name = 'ResponseShapeError';
  readonly url: string;
  readonly issues: string;

  constructor(url: string, issues: string) {
    super(`${url}: unexpected response (${issues})`);
    this.url = url;
    this.issues = issues;
  }
}

/** No answer at all: the network, or the server being down. */
export class NetworkError extends Error {
  override name = 'NetworkError';
  readonly url: string;

  constructor(url: string, cause: unknown) {
    super(`${url}: unreachable`, { cause });
    this.url = url;
  }
}

/** One line for a person: what went wrong, in the words of the error classes above. */
export function describe(error: unknown): string {
  if (error instanceof HttpError) {
    return `The server refused the request (HTTP ${String(error.status)}).`;
  }
  if (error instanceof ResponseShapeError) {
    return 'The server answered with something unexpected.';
  }
  if (error instanceof NetworkError) {
    return 'The server could not be reached.';
  }
  return 'Something went wrong.';
}
