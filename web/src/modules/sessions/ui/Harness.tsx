// A workspace around one view, for the views' tests: the session as last answered, the real
// writer and its status line, over whatever port the test gives.
import type { ComponentType } from 'react';

import type { Session } from '../domain/schemas.ts';
import type { SessionsApi } from '../ports/SessionsApi.ts';
import type { Workspace } from './context.ts';
import { useLatest } from './useLatest.ts';
import { useWriter } from './useWriter.ts';

const always = () => true;

export function Harness({
  api,
  initial,
  View,
}: {
  api: SessionsApi;
  initial: Session;
  View: ComponentType<{ ws: Workspace }>;
}) {
  const writer = useWriter();
  const { current, show: setSession } = useLatest(api, always, initial);
  const { session, loaded } = current ?? { session: initial, loaded: 0 };
  const { outcome } = writer;
  return (
    <>
      <p role="status">
        {outcome.kind === 'saved' || outcome.kind === 'note'
          ? outcome.message
          : outcome.kind === 'working' && outcome.refused
            ? outcome.refused
            : outcome.kind}
      </p>
      {(outcome.kind === 'conflict' || outcome.kind === 'failed') && (
        <p role="alert">
          {outcome.message} {outcome.recovery}
        </p>
      )}
      <p data-testid="version">{String(session.version)}</p>
      <button
        type="button"
        onClick={() =>
          void writer.read(async () => {
            setSession(await api.read(session.id));
          })
        }
      >
        Reload session
      </button>
      <View ws={{ api, session, writer, update: setSession, loaded }} />
    </>
  );
}
