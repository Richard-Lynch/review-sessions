// What the sessions UI needs from the service (contract I). Every write carries the version the
// reader last saw and a retry key, so a retry has one effect and a stale write is refused (409).
import type {
  Catalog,
  Command,
  ContentInput,
  FeedbackInput,
  HistoryPage,
  Impacts,
  Readiness,
  RecordView,
  Revision,
  Session,
  SignException,
} from '../domain/schemas.ts';

/** Who may write and what they last read: sent with every write. */
export interface Write {
  version: number;
  retry_key: string;
}

/** A download, typed by the MIME type the server actually sent. */
export interface Download {
  blob: Blob;
  mediaType: string;
  filename: string;
}

export interface SessionsApi {
  /** GET /api/sessions/v1 · one page of sessions from `cursor`. */
  list(cursor: number): Promise<Catalog>;
  /** POST /api/sessions/v1 · a new draft session. */
  create(content: ContentInput, retryKey: string): Promise<Session>;
  /** GET …/{sid} · the full view of one session. */
  read(id: string): Promise<Session>;
  /** POST …/{sid}/change · one change: a lifecycle action (publish, revise, archive, reopen) or a document edit. */
  change(id: string, write: Write, command: Command): Promise<Session>;
  /** POST …/{sid}/feedback · a choice, a comment, or both, saved together or not at all. */
  feedback(id: string, write: Write, input: FeedbackInput): Promise<Session>;
  /** POST …/{sid}/sign · sign one exact revision. */
  sign(id: string, write: Write, revision: number, exceptions: SignException[]): Promise<Session>;
  /** GET …/{sid}/history · one page of the session's history. */
  history(id: string, cursor: number): Promise<HistoryPage>;
  /** GET …/{sid}/revisions/{number} · one immutable revision. */
  revision(id: string, number: number): Promise<Revision>;
  /** One record of a revision, whole. */
  record(id: string, recordId: string, revision: number): Promise<RecordView>;
  /** GET …/{sid}/impacts · what a revision changed for earlier answers. */
  impacts(id: string, revision: number): Promise<Impacts>;
  /** GET …/{sid}/readiness · whether a revision can be signed, and why not. */
  readiness(id: string, revision: number): Promise<Readiness>;
  /** GET …/{sid}/export · the signed handover of a revision, as HTML or JSON. */
  exportRevision(id: string, format: 'html' | 'json', revision: number): Promise<Download>;
  /** GET …/{sid}/package · the portable package of the whole session, as the exact text the
   * server sent: never re-serialised, so large integers, number forms and key order survive. */
  exportPackage(id: string): Promise<string>;
  /** POST /api/sessions/v1/import · a new session from a package's text, sent as given. */
  importPackage(text: string, retryKey: string): Promise<Session>;
}

/** The service refused a request and said why, and how to recover. */
export class Refusal extends Error {
  override name = 'Refusal';
  readonly status: number;
  readonly detail: string;
  readonly recovery: string;

  constructor(status: number, detail: string, recovery: string) {
    super(`HTTP ${String(status)}: ${detail}`);
    this.status = status;
    this.detail = detail;
    this.recovery = recovery;
  }

  /** A stale version, or a retry key reused with other input. */
  get conflict(): boolean {
    return this.status === 409;
  }

  /**
   * A write refused because the version had moved on. The server keeps the change for recovery
   * under its retry key and settles it when a write under that key commits, so the client
   * re-applies it with the same key. Never true for a retry key reused with other input. Only the
   * server's StaleVersionError details start with this prefix, and a server test pins it.
   */
  get stale(): boolean {
    return this.status === 409 && this.detail.startsWith('Version conflict:');
  }
}

/** Builds the port for one reader's Bearer token; the UI never names an actor. */
export type Connect = (token: string) => SessionsApi;
