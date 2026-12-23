import type { Session } from '../domain/schemas.ts';
import type { SessionsApi } from '../ports/SessionsApi.ts';
import type { Writer } from './useWriter.ts';

/** What every workspace view gets: the port, the session as last read, and how to write. */
export interface Workspace {
  api: SessionsApi;
  session: Session;
  writer: Writer;
  /** Show the session the server answered with. */
  update: (next: Session) => void;
  /** Counts every read or write answer shown, so a view can refetch on a reload of the same version. */
  loaded: number;
}
