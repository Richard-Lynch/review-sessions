// Lifecycle and handover: publish, revise, reopen, readiness, signing one exact revision (each
// human reviewer once, with an owned exception for any blocker they accept; owners and agents do
// not sign), and exports (the signed handover by its real MIME type, and the portable package).
// Before the first publish there is no revision to check, sign or export.
import { useEffect, useId, useRef, useState } from 'react';
import { approvalKey, memberIds, permissions, reapproved } from '../domain/review.ts';

import type { Readiness, SignException } from '../domain/schemas.ts';
import type { Workspace } from './context.ts';
import { save } from './download.ts';
import { useDraft } from './drafts.ts';
import { KeptText, NOT_SENT } from './KeptText.tsx';

type Draft = Omit<SignException, 'item_id'>;
/** Exception text typed for a revision the session has since left: shown, never sent. */
interface Kept {
  revision: number;
  item_id: string;
  text: string;
}

/** An exception's typed text, as it is kept in view. */
function describe(d: Draft): string {
  return [
    d.reason && `Why it is acceptable now: ${d.reason}`,
    d.scope && `Scope: ${d.scope}`,
    d.date && `Due by: ${d.date}`,
    d.owner && `Owner: ${d.owner}`,
  ]
    .filter(Boolean)
    .join('\n');
}

const emptyDraft: Draft = { owner: '', reason: '', date: '', scope: '' };
const typedText = (d: Draft) => Boolean(d.reason.trim() || d.scope.trim() || d.date);

/**
 * Handover for the revision in view. Its drafts belong to that revision (Handover is keyed by
 * it), so on a new revision typed exception text is not carried over: it stays here, read-only
 * against the revision it was written for, until the reader dismisses it.
 */
export function HandoverPanel({ ws }: { ws: Workspace }) {
  const [kept, setKept] = useState<Kept[]>([]);
  useDraft(kept.length > 0, 'Unsent exception text');
  return (
    <div className="stack">
      {kept.map((k, i) => (
        <KeptText
          key={`${String(k.revision)}:${k.item_id}:${String(i)}`}
          label={`Exception for ${k.item_id} (revision ${String(k.revision)})`}
          text={k.text}
          reason={`Written for revision ${String(k.revision)}; the session is now at revision ${String(ws.session.revision)}, so it is not carried over. ${NOT_SENT}`}
          dismiss={() => {
            setKept((all) => all.filter((x) => x !== k));
          }}
        />
      ))}
      <Handover
        key={ws.session.revision}
        ws={ws}
        keep={(more) => {
          setKept((all) => [...all, ...more]);
        }}
      />
    </div>
  );
}

export function Handover({ ws, keep }: { ws: Workspace; keep?: (kept: Kept[]) => void }) {
  const { session, api, writer } = ws;
  const [readiness, setReadiness] = useState<Readiness>();
  const [failed, setFailed] = useState(false);
  // Keyed by item ID, which the server allows to be any string (`toString`, `constructor`): a
  // Map, never an object, so no ID collides with a prototype's property.
  const [excepted, setExcepted] = useState<ReadonlyMap<string, Draft>>(new Map());
  // An exception's typed text is a draft; a ticked box alone is not.
  useDraft([...excepted.values()].some(typedText), 'Exceptions being written');
  // When this revision's Handover goes (the session moved to another revision), its typed text is
  // handed to the panel to keep in view, never dropped unseen.
  const last = useRef({ excepted, revision: session.revision, keep });
  useEffect(() => {
    last.current = { excepted, revision: session.revision, keep };
  });
  useEffect(
    () => () => {
      const { excepted: typed, revision, keep: hand } = last.current;
      const kept = [...typed]
        .filter(([, d]) => typedText(d))
        .map(([item_id, d]) => ({
          revision,
          item_id,
          text: describe(d),
        }));
      if (kept.length) hand?.(kept);
    },
    [],
  );
  // Earlier signers' exceptions this reader has explicitly approved. None by default: a signature
  // is its signer's own judgement, so each one waits for this reader's deliberate approval.
  // Each approval is bound to the revision and the exact terms shown (approvalKey).
  const [approved, setApproved] = useState<string[]>([]);
  // While a signature is in flight, its exceptions are read-only: its success clears them, so text
  // typed meanwhile would be lost. Read-only, not disabled, so focus and the tab order stay.
  const [signing, setSigning] = useState(false);
  const pending = signing ? 'sign-pending' : undefined;
  const published = session.revision > 0;
  const signed = session.feedback.signatures.filter((s) => s.revision === session.revision);
  const mine = signed.some((s) => s.actor.id === session.actor.id);
  // Only what the server would accept is offered (domain/review.ts `permissions`).
  const may = permissions(session);
  const writes = may.edit;
  const signs = may.sign;
  const people = memberIds(session);
  // Element ids for the notes below: built from this panel and a position, never from text the
  // server sent, so an id never holds a space.
  const ids = useId();

  useEffect(() => {
    if (!published) return;
    let live = true;
    api.readiness(session.id, session.revision).then(
      (r) => {
        if (!live) return;
        setFailed(false);
        setReadiness(r);
      },
      () => {
        if (!live) return;
        // Never show the last readiness as current: fall back to the session's own blockers.
        setFailed(true);
        setReadiness(undefined);
      },
    );
    return () => {
      live = false;
    };
    // `ws.loaded` too: a reload retries a failed check even when the version has not moved.
  }, [api, published, session.id, session.revision, session.version, ws.loaded]);

  const act = (action: string, saved: string) =>
    void writer.write(
      // Publish, revise and reopen all set the session's lifecycle, so they share a slot: see
      // useWriter's invariants.
      'lifecycle',
      session,
      action,
      async (w) => {
        ws.update(await api.change(session.id, w, { action, data: {} }));
      },
      saved,
    );
  const exportAs = (format: 'html' | 'json') =>
    void writer.read(async () => {
      save(await api.exportRevision(session.id, format, session.revision));
    });
  const exportPackage = () =>
    void writer.read(async () => {
      // The bytes as the server sent them: re-serialising could change numbers in the package.
      const text = await api.exportPackage(session.id);
      save({
        blob: new Blob([text], { type: 'application/json' }),
        mediaType: 'application/json',
        filename: `${session.id}-package.json`,
      });
    });

  const found = readiness?.blockers ?? [];
  // One exception covers an item, however many blockers it has: group them, one form per item.
  const items = [...new Set(found.map((b) => b.item_id))].map((item_id) => ({
    item_id,
    reasons: found.filter((b) => b.item_id === item_id).map((b) => b.reason),
  }));
  const blockers = readiness ? found.map((b) => b.reason) : session.feedback.blockers;
  // Readiness applies earlier signers' exceptions, but a signature must carry its own: show each
  // with its reason and approver, and send only those this reader approves.
  // Only drafts for items that block signing now are sent: a draft never goes out unseen.
  const blocking = new Set(items.map((i) => i.item_id));
  // An earlier signer's exception whose owner is no longer a member can't be approved (the server
  // refuses it): this signer may write a replacement for its item instead.
  const orphaned = (readiness?.exceptions ?? []).filter(
    (e) => e.approved_by.id !== session.actor.id && !people.includes(e.owner),
  );
  const replaceable = new Set(orphaned.map((e) => e.item_id));
  // Without readiness (loading, or it failed) the forms are hidden, so nothing is sent.
  const drafts = readiness
    ? [...excepted].filter(([item_id]) => blocking.has(item_id) || replaceable.has(item_id))
    : [];
  const drafted = new Set(drafts.map(([item_id]) => item_id));
  // An earlier signer's exception is set aside only for an item whose own draft will be sent;
  // otherwise it stays listed, to approve, so every exception this signer needs has a control.
  const earlier = (readiness?.exceptions ?? []).filter(
    (e) => e.approved_by.id !== session.actor.id && !drafted.has(e.item_id),
  );
  const member = (e: { owner: string }) => people.includes(e.owner);
  const again = reapproved(session.revision, earlier.filter(member), approved);
  // Replacements being written, for items no blocker form covers.
  const replacing = drafts.filter(([item_id]) => !blocking.has(item_id));
  const replaced = new Set(replacing.map(([item_id]) => item_id));
  // Listed: every earlier exception still to decide on, and those being replaced, which keep their
  // place (with the replacement's toggle and form) rather than moving while the reader works.
  const listed = (readiness?.exceptions ?? []).filter(
    (e) =>
      e.approved_by.id !== session.actor.id &&
      (!drafted.has(e.item_id) || (replaced.has(e.item_id) && !member(e))),
  );
  // One replacement form per item, under the first of its exceptions whose owner has left.
  const formAt = new Map<string, number>();
  listed.forEach((e, i) => {
    if (!member(e) && !formAt.has(e.item_id)) formAt.set(e.item_id, i);
  });
  const exceptions: SignException[] = [
    ...drafts.map(([item_id, d]) => ({ item_id, ...d })),
    ...again.send,
  ];
  const complete = exceptions.every((e) => e.owner && e.reason.trim() && e.date && e.scope.trim());
  // Counted per item, not per exception: an item an earlier signer excepted is covered once this
  // signer approves one of its exceptions whose owner is a member (or writes a draft for it, which
  // takes it out of `earlier`). An exception whose owner has left covers nothing by itself.
  const approvedItems = new Set(again.send.map((e) => e.item_id));
  const leftEarlier = [...new Set(earlier.map((e) => e.item_id))].filter(
    (item_id) => !approvedItems.has(item_id),
  );
  const uncovered = readiness
    ? items.filter((i) => !drafted.has(i.item_id)).length + leftEarlier.length
    : blockers.length;
  // Sign waits for readiness: without it, what blocks signing is not known.
  const ready = readiness !== undefined && uncovered === 0 && complete;
  // Typed exception text whose form is not shown (readiness failed, or the item no longer blocks
  // signing and has nothing to replace): kept in view, read-only, and never sent.
  const hidden =
    failed || readiness
      ? [...excepted].filter(([item_id, d]) => typedText(d) && !drafted.has(item_id))
      : [];
  const setDraft = (id: string, patch: Partial<Draft>) => {
    setExcepted((all) => {
      const current = all.get(id);
      return current ? new Map(all).set(id, { ...current, ...patch }) : all;
    });
  };

  const toggle = (item_id: string, draft: Draft | undefined, label: string) => (
    <label>
      <input
        type="checkbox"
        checked={Boolean(draft)}
        onChange={(e) => {
          const on = e.target.checked;
          setExcepted((all) => {
            const next = new Map(all);
            if (on) {
              next.set(item_id, { owner: people[0] ?? '', reason: '', date: '', scope: '' });
            } else {
              next.delete(item_id);
            }
            return next;
          });
        }}
      />{' '}
      {label}
    </label>
  );
  const exceptionForm = (item_id: string, draft: Draft) => (
    <fieldset>
      <legend>Exception for {item_id}</legend>
      <label>
        Owner of the open work
        <select
          required
          value={draft.owner}
          aria-readonly={signing || undefined}
          aria-describedby={pending}
          onChange={(e) => {
            if (signing) return;
            setDraft(item_id, { owner: e.target.value });
          }}
        >
          {people.map((p) => (
            <option key={p} value={p}>
              {p}
            </option>
          ))}
        </select>
      </label>
      <label>
        Why it is acceptable now
        <textarea
          required
          value={draft.reason}
          readOnly={signing}
          aria-describedby={pending}
          onChange={(e) => {
            setDraft(item_id, { reason: e.target.value });
          }}
        />
      </label>
      <label>
        Due by
        <input
          type="date"
          required
          value={draft.date}
          readOnly={signing}
          aria-describedby={pending}
          onChange={(e) => {
            setDraft(item_id, { date: e.target.value });
          }}
        />
      </label>
      <label>
        Scope
        <input
          required
          value={draft.scope}
          readOnly={signing}
          aria-describedby={pending}
          onChange={(e) => {
            setDraft(item_id, { scope: e.target.value });
          }}
        />
      </label>
    </fieldset>
  );

  if (!published) {
    return (
      <div className="stack">
        <h3>Not published yet</h3>
        <p className="muted">
          Publish the draft to open revision 1 for review. Readiness, signing and the handover
          exports start from there.
        </p>
        <div className="actions">
          {writes && session.state === 'draft' && (
            <button
              type="button"
              disabled={ws.writer.busy}
              onClick={() => {
                act('publish', 'Published for review');
              }}
            >
              Publish for review
            </button>
          )}
          {may.own && session.state === 'archived' && (
            <button
              type="button"
              disabled={ws.writer.busy}
              onClick={() => {
                act('reopen', 'Reopened');
              }}
            >
              Reopen as a draft
            </button>
          )}
          {may.own && (
            <button type="button" onClick={exportPackage}>
              Export portable package
            </button>
          )}
        </div>
      </div>
    );
  }

  return (
    <div className="stack">
      <h3>Revision {String(session.revision)}</h3>
      {failed && (
        <p className="muted">
          Readiness could not be loaded.
          {session.feedback.blockers.length > 0 && ' Showing the session’s blockers.'}
        </p>
      )}
      {hidden.map(([item_id, d]) => (
        <KeptText
          key={item_id}
          label={`Exception for ${item_id}`}
          text={describe(d)}
          reason={
            !readiness
              ? `Readiness could not be loaded, so this exception's form is hidden and it is not sent. ${NOT_SENT}`
              : listed.some((e) => e.item_id === item_id && member(e))
                ? // True for both causes: the earlier owner is a member again, or another signer
                  // has since signed with an exception of their own for the item.
                  `An earlier signer's exception for ${item_id} can be approved below, under Exceptions earlier signers approved, so this exception is not sent. ${NOT_SENT}`
                : `${item_id} no longer blocks signing, so this exception is not sent. ${NOT_SENT}`
          }
          dismiss={() => {
            setExcepted((all) => {
              const rest = new Map(all);
              rest.delete(item_id);
              return rest;
            });
          }}
        />
      ))}
      {readiness && (
        <p>
          Open {String(readiness.counts.open)} · deferred {String(readiness.counts.deferred)} ·
          changed {String(readiness.counts.changed)} · excepted {String(readiness.counts.excepted)}
        </p>
      )}
      {listed.length > 0 && (
        <fieldset>
          <legend>Exceptions earlier signers approved</legend>
          <p className="muted">
            Readiness counts these as covered by someone else&apos;s signature. Yours covers only
            what you approve: read each one and approve it yourself, or resolve the blocker.
          </p>
          <ul aria-label="Earlier exceptions" className="stack">
            {listed.map((e, i) => (
              <li key={approvalKey(session.revision, e)}>
                <label>
                  <input
                    type="checkbox"
                    checked={member(e) && approved.includes(approvalKey(session.revision, e))}
                    aria-disabled={!member(e) || undefined}
                    aria-describedby={member(e) ? undefined : `${ids}-gone-${String(i)}`}
                    onChange={(ev) => {
                      if (!member(e)) return; // the server refuses it: see the note below
                      const key = approvalKey(session.revision, e);
                      const on = ev.target.checked;
                      setApproved((all) => (on ? [...all, key] : all.filter((k) => k !== key)));
                    }}
                  />{' '}
                  I approve this exception: {e.item_id}, owned by {e.owner}, due {e.date} ({e.scope}
                  ). Approved by {e.approved_by.id}: {e.reason}
                </label>
                {!member(e) && (
                  <>
                    <p className="muted" id={`${ids}-gone-${String(i)}`}>
                      {e.owner} is no longer a member, so this exception can&apos;t be approved.
                      Write your own for {e.item_id} instead.
                    </p>
                    {formAt.get(e.item_id) === i && (
                      <>
                        {toggle(
                          e.item_id,
                          excepted.get(e.item_id),
                          `Write a replacement exception for ${e.item_id}`,
                        )}
                        {replaced.has(e.item_id) &&
                          exceptionForm(e.item_id, excepted.get(e.item_id) ?? emptyDraft)}
                      </>
                    )}
                  </>
                )}
              </li>
            ))}
          </ul>
        </fieldset>
      )}
      {readiness && found.length > 0 ? (
        <ul aria-label="Blockers" className="stack">
          {items.map((b) => {
            const draft = excepted.get(b.item_id);
            return (
              <li key={b.item_id} className="notice">
                {b.reasons.map((r) => (
                  <p key={r}>{r}</p>
                ))}
                {toggle(b.item_id, draft, `Sign with an owned exception for ${b.item_id}`)}
                {draft && exceptionForm(b.item_id, draft)}
              </li>
            );
          })}
        </ul>
      ) : blockers.length > 0 ? (
        <ul aria-label="Blockers">
          {blockers.map((b) => (
            <li key={b} className="notice">
              {b}
            </li>
          ))}
        </ul>
      ) : !readiness ? (
        !failed && <p>Checking readiness…</p>
      ) : listed.length === 0 ? (
        <p>Nothing blocks signing this revision.</p>
      ) : signs && !mine && leftEarlier.length > 0 ? (
        <p>
          {(() => {
            // An item left is approved (one of its exceptions has a member owner) or replaced
            // (none has): say which the reader must do.
            const approvable = leftEarlier.filter((id) =>
              listed.some((e) => e.item_id === id && member(e)),
            ).length;
            const left = `(${String(leftEarlier.length)} left)`;
            return approvable === leftEarlier.length
              ? `Only earlier signers' exceptions cover this revision: approve each one above to sign ${left}.`
              : approvable === 0
                ? `The earlier exceptions left can't be approved, as their owners are no longer members: write a replacement for each one above to sign ${left}.`
                : `Only earlier signers' exceptions cover this revision: approve each one above, or write a replacement where it can't be approved, to sign ${left}.`;
          })()}
        </p>
      ) : signs && !mine && replacing.length > 0 ? (
        <p>
          What blocks signing is covered by the exceptions you approved or are writing; Sign waits
          until each one you are writing is complete.
        </p>
      ) : signs && !mine ? (
        <p>Every blocker is covered by an exception you approved.</p>
      ) : (
        <p>Every blocker is covered by an earlier signer&apos;s exception.</p>
      )}
      {signed.map((s) => (
        <p key={`${s.actor.id}:${s.digest}`}>
          Signed by {s.actor.id} at {s.at} · <code>{s.digest}</code>
        </p>
      ))}
      <p className="muted">
        Signing approves the exact content of revision {String(session.revision)}. It does not
        publish anywhere or run the proposed changes.
      </p>
      <div className="actions">
        {writes && session.state === 'draft' && (
          <button
            type="button"
            disabled={ws.writer.busy}
            onClick={() => {
              act('publish', 'Published for review');
            }}
          >
            Publish revision {String(session.revision + 1)} for review
          </button>
        )}
        {session.state === 'published' && (
          <>
            {writes && (
              <button
                type="button"
                disabled={ws.writer.busy}
                onClick={() => {
                  act('revise', 'New draft revision started');
                }}
              >
                Start a new revision
              </button>
            )}
            {signing && (
              <p className="muted" id="sign-pending" role="status">
                Sending the signature: its exceptions can&apos;t be changed until it is answered.
              </p>
            )}
            {signs && !mine && !readiness && (
              <p className="muted" id="sign-wait">
                Sign stays disabled until readiness loads: use Reload to try again.
              </p>
            )}
            {signs && !mine && uncovered > 0 && (
              <p className="muted" id="sign-why">
                Sign stays disabled until each blocker is resolved or covered by an exception you
                approve ({String(uncovered)} left).
              </p>
            )}
            {signs && !mine && !complete && (
              <p className="muted" id="sign-incomplete">
                Sign stays disabled until every exception you are signing with has an owner, a
                reason, a due date and a scope.
              </p>
            )}
            {signs && (
              <button
                type="button"
                className="primary"
                disabled={!ready || mine || writer.busy}
                aria-describedby={
                  [
                    !readiness && 'sign-wait',
                    uncovered > 0 && 'sign-why',
                    !complete && 'sign-incomplete',
                  ]
                    .filter(Boolean)
                    .join(' ') || undefined
                }
                onClick={() => {
                  setSigning(true);
                  void writer
                    .write(
                      'sign',
                      session,
                      [session.revision, exceptions],
                      async (w) => {
                        ws.update(await api.sign(session.id, w, session.revision, exceptions));
                        // Only what was sent is cleared: a draft whose form is hidden stays.
                        setExcepted((all) => {
                          const rest = new Map(all);
                          for (const [item_id] of drafts) rest.delete(item_id);
                          return rest;
                        });
                        setApproved([]);
                      },
                      `Signed revision ${String(session.revision)}`,
                    )
                    .finally(() => {
                      setSigning(false);
                    });
                }}
              >
                {mine
                  ? `You signed revision ${String(session.revision)}`
                  : `Sign revision ${String(session.revision)}`}
              </button>
            )}
          </>
        )}
        {may.own && session.state === 'archived' && (
          <button
            type="button"
            disabled={ws.writer.busy}
            onClick={() => {
              act('reopen', 'Reopened');
            }}
          >
            Reopen as a draft
          </button>
        )}
      </div>
      <div className="actions">
        <button
          type="button"
          onClick={() => {
            exportAs('html');
          }}
        >
          Download handover (HTML)
        </button>
        <button
          type="button"
          onClick={() => {
            exportAs('json');
          }}
        >
          Download handover (JSON)
        </button>
        {may.own && (
          <button type="button" onClick={exportPackage}>
            Export portable package
          </button>
        )}
      </div>
    </div>
  );
}
