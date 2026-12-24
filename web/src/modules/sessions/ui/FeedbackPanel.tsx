// The feedback beside one record (a question card or a backlog item): the current decision and who
// made it, a draft comment with an optional quote (selected in the record's rendered text, or
// typed), a private-note switch, decisions that save the comment with them, and the record's
// comment threads with their edit, archive and share actions.
import type { RefObject } from 'react';
import { useEffect, useRef, useState } from 'react';

import { anchorFor, selectionRange, typedRange } from '../domain/anchors.ts';
import type { RowStatus, Thread } from '../domain/review.ts';
import { latestAnswer, notesSeq, permissions, threads } from '../domain/review.ts';
import type { Anchor, Choice, FeedbackInput, Impact } from '../domain/schemas.ts';
import { CHOICES } from '../domain/schemas.ts';
import type { Workspace } from './context.ts';
import { useDraft } from './drafts.ts';
import type { Keep } from './KeptText.tsx';
import { KeptText, NO_LONGER_OPEN, NOT_SENT } from './KeptText.tsx';

type Post = (intent: string, input: Partial<FeedbackInput>, saved: string) => Promise<boolean>;

function ThreadView({
  thread,
  ws,
  post,
  keep,
}: {
  thread: Thread;
  ws: Workspace;
  post: Post;
  keep?: ((text: string) => void) | undefined;
}) {
  const [edit, setEdit] = useState<string>();
  useDraft(edit !== undefined && edit !== thread.text, 'Feedback being edited');
  const last = useRef({ unsent: '', keep });
  useEffect(() => {
    last.current = { unsent: edit !== undefined && edit !== thread.text ? edit : '', keep };
  });
  useEffect(
    () => () => {
      const { unsent, keep: hand } = last.current;
      if (unsent) hand?.(unsent);
    },
    [],
  );
  const { root } = thread;
  const mine = root.actor.id === ws.session.actor.id && !root.imported;
  const open = ws.session.state === 'published';
  // An edit left open when its comment is archived or shared can no longer be saved: its text
  // stays in view, read-only, with Cancel, rather than as a hidden draft or a box without Save.
  const unsent = edit !== undefined && edit !== thread.text;
  const cancel = () => {
    setEdit(undefined);
  };
  if (thread.archived) {
    return (
      <li className="thread archived">
        <small>
          {root.actor.id} archived a comment from R{String(root.revision)}
        </small>
        {unsent && (
          <KeptText
            label="Edit comment"
            text={edit}
            reason={`That comment was archived, so this edit can no longer be saved. ${NOT_SENT}`}
            dismiss={cancel}
            dismissLabel="Cancel"
          />
        )}
      </li>
    );
  }
  // Edit, archive and share name the original comment only: it keeps its visibility and anchor.
  const send = (input: Partial<FeedbackInput>, label: string) =>
    post(
      `thread:${root.id}:${label}`,
      {
        comment_id: root.comment_id ?? root.id,
        revision: ws.session.revision,
        // A private note is checked against the note stream as read, not the session version.
        ...(root.private ? { notes_seq: notesSeq(ws.session) } : {}),
        ...input,
      },
      label,
    );
  return (
    <li className="thread">
      <small>
        {root.actor.id} · R{String(root.revision)} · {root.private ? 'Private note' : 'Shared'}
        {thread.edits > 0 && ` · edited ${String(thread.edits)}×`}
        {root.imported && ' · imported'}
      </small>
      {root.anchor && (
        <blockquote>
          {root.anchor.quote}
          {root.anchor_status === 'stale' && (
            <span className="notice">The text this quotes has changed since.</span>
          )}
        </blockquote>
      )}
      {edit === undefined || (thread.shared && !unsent) ? (
        <p>{thread.text}</p>
      ) : !open || thread.shared ? (
        // The revision moved on, or a copy was shared, while this edit was open: the text stays,
        // read-only, and Cancel.
        <KeptText
          label="Edit comment"
          text={edit}
          reason={
            open
              ? `A copy of this note was shared, so this edit can no longer be saved; edit the shared copy instead. ${NOT_SENT}`
              : NO_LONGER_OPEN
          }
          dismiss={cancel}
          dismissLabel="Cancel"
        />
      ) : (
        <label>
          Edit comment
          <textarea
            value={edit}
            onChange={(e) => {
              setEdit(e.target.value);
            }}
          />
        </label>
      )}
      {thread.shared && (
        <small className="muted">Shared as a copy below; edit the shared copy instead.</small>
      )}
      {mine && !thread.shared && open && (
        <div className="actions">
          {edit === undefined ? (
            <button
              type="button"
              onClick={() => {
                setEdit(thread.text);
              }}
            >
              Edit
            </button>
          ) : (
            <>
              <button
                type="button"
                disabled={!edit.trim() || ws.writer.busy}
                onClick={() => {
                  const sent = edit;
                  void send({ action: 'edit', comment: sent }, 'Comment edited').then((ok) => {
                    // Close only if nothing was typed while it saved; newer text stays open.
                    if (ok) setEdit((now) => (now === sent ? undefined : now));
                  });
                }}
              >
                Save edit
              </button>
              <button
                type="button"
                onClick={() => {
                  setEdit(undefined);
                }}
              >
                Cancel
              </button>
            </>
          )}
          <button
            type="button"
            disabled={ws.writer.busy}
            onClick={() => void send({ action: 'archive' }, 'Comment archived')}
          >
            Archive
          </button>
          {root.private && (
            <button
              type="button"
              disabled={ws.writer.busy}
              onClick={() => void send({ action: 'share' }, 'Shared copy posted')}
            >
              Share a copy
            </button>
          )}
        </div>
      )}
    </li>
  );
}

export interface Target {
  id: string;
  /** What people call it in labels and messages (an item's key; a card's ID). */
  name: string;
  /** The source text a quote anchors into (the record's `body`). */
  body: string;
  /** Whether the record takes a decision (a question card or a backlog item). */
  decides: boolean;
}

export function FeedbackPanel({
  target,
  impact,
  status,
  ws,
  source,
  keep,
}: {
  target: Target;
  impact: Impact | undefined;
  status: RowStatus;
  ws: Workspace;
  /** The element showing `target.body`, where a selection becomes a quote. */
  source: RefObject<HTMLElement | null>;
  /** Takes the unsent text when this panel goes because its card left the session. */
  keep?: Keep | undefined;
}) {
  const { session } = ws;
  const [comment, setComment] = useState('');
  const [personal, setPersonal] = useState(false);
  const [anchor, setAnchor] = useState<Anchor>();
  const [typed, setTyped] = useState('');
  useDraft(comment.trim() !== '' || typed.trim() !== '', 'Feedback');
  const unsent =
    comment.trim() || typed.trim()
      ? [comment, (anchor?.quote ?? typed) && `Quote: ${anchor?.quote ?? typed}`]
          .filter(Boolean)
          .join('\n\n')
      : '';
  const last = useRef({ unsent, label: `Comment on ${target.name}`, keep });
  useEffect(() => {
    last.current = { unsent, label: `Comment on ${target.name}`, keep };
  });
  useEffect(
    () => () => {
      const { unsent: text, label, keep: hand } = last.current;
      if (text) hand?.(label, text);
    },
    [],
  );
  // A selection in the text that could not be mapped to the source: say so, never fail silently.
  const [unquoted, setUnquoted] = useState(false);
  const may = permissions(session);
  const canRespond = may.respond;
  const answer = latestAnswer(session.feedback.events, target.id);
  const answeredBy = answer?.actor.id === session.actor.id ? 'you' : answer?.actor.id;

  const post: Post = (intent, input, saved) => {
    const full: FeedbackInput = {
      action: 'add',
      item_id: target.id,
      revision: session.revision,
      ...input,
    };
    // A retry's identity is what the server fingerprints: everything but notes_seq, which a
    // reload may move on while an unchanged edit is retried (the server checks the retry first).
    const identity: FeedbackInput = { ...full };
    delete identity.notes_seq;
    return ws.writer.write(
      `${target.id}:${intent}`,
      session,
      identity,
      // The session it applied goes back to the writer, which tells a replayed receipt apart.
      async (w) => {
        const next = await ws.api.feedback(session.id, w, full);
        ws.update(next);
        return next;
      },
      saved,
    );
  };

  useEffect(() => {
    const body = target.body;
    function fromSelection() {
      // Read the element now, not when the effect ran: it is replaced while the panel stays
      // mounted (an item's editor opened and cancelled renders a new body element).
      const node = source.current;
      const selection = window.getSelection();
      if (!selection?.rangeCount || selection.isCollapsed || !node) return;
      const range = selection.getRangeAt(0);
      if (!node.contains(range.commonAncestorContainer)) return;
      const before = range.cloneRange();
      before.selectNodeContents(node);
      before.setEnd(range.startContainer, range.startOffset);
      // The rendered text differs from the source (Markdown): each rendered character maps to
      // the source character it shows (visibleText), so the range maps back unit by unit.
      const start = before.toString().length;
      const at = selectionRange(body, node.textContent, start, start + range.toString().length);
      const found = at && anchorFor('body', body, at[0], at[1]);
      if (found) {
        setTyped('');
        setAnchor(found);
      }
      setUnquoted(!found);
    }
    // Any way of selecting (mouse, keyboard, touch) changes the document's selection.
    document.addEventListener('selectionchange', fromSelection);
    return () => {
      document.removeEventListener('selectionchange', fromSelection);
    };
  }, [source, target.body]);

  function fromTyped() {
    // Leaving the field with nothing typed keeps a quote made by selection.
    if (!typed) return;
    const at = typedRange(target.body, typed);
    setUnquoted(false);
    setAnchor(at && anchorFor('body', target.body, at[0], at[1]));
  }

  // What the form holds now, read when a save returns: only what was sent is cleared.
  const latest = useRef({ comment, anchor, typed, personal });
  useEffect(() => {
    latest.current = { comment, anchor, typed, personal };
  }, [comment, anchor, typed, personal]);

  // A typed quote that is not in the text would be dropped from the post: refuse it instead.
  const [quoteRefused, setQuoteRefused] = useState(false);
  const quoteMissing = typed.trim() !== '' && !anchor;
  function submit(choice?: Choice) {
    if (quoteMissing) {
      setQuoteRefused(true);
      return;
    }
    const sent = { comment, anchor, typed, personal };
    // The quote goes only with a comment; a quote that was not sent is kept.
    const quoteSent = Boolean(comment.trim() && anchor);
    const input: Partial<FeedbackInput> = {
      ...(choice ? { choice } : {}),
      ...(comment.trim() ? { comment, ...(personal ? { private: true } : {}) } : {}),
      ...(comment.trim() && anchor ? { anchor } : {}),
    };
    void post(
      'draft',
      input,
      choice ? `Saved ${choice} for ${target.name}` : 'Comment posted',
    ).then((ok) => {
      const now = latest.current;
      const untouched =
        now.comment === sent.comment &&
        now.anchor === sent.anchor &&
        now.typed === sent.typed &&
        now.personal === sent.personal;
      // Anything typed while the save was in flight is a new draft: keep it.
      if (ok && untouched) {
        setComment('');
        if (quoteSent) {
          setAnchor(undefined);
          setTyped('');
        }
        setPersonal(false);
      }
    });
  }

  return (
    <aside aria-label={`Feedback on ${target.name}`}>
      {impact?.choice && answer && (
        <p>
          {status === 'current'
            ? answeredBy === 'you'
              ? 'Your answer'
              : `Current answer (by ${answer.actor.id})`
            : `Earlier answer (R${String(impact.baseline ?? 0)}, by ${answeredBy ?? 'someone'})`}
          : <strong>{impact.choice}</strong>
        </p>
      )}
      {!canRespond && unsent && (
        <KeptText
          label={`Comment on ${target.name}`}
          text={unsent}
          reason={NO_LONGER_OPEN}
          dismiss={() => {
            setComment('');
            setAnchor(undefined);
            setTyped('');
            setPersonal(false);
          }}
        />
      )}
      {canRespond && (
        <div className="stack">
          <label>
            Comment on {target.name}
            <textarea
              value={comment}
              onChange={(e) => {
                setComment(e.target.value);
              }}
            />
          </label>
          <label>
            Quote from {target.name} (select text above, or type it)
            <input
              value={anchor?.quote ?? typed}
              aria-invalid={quoteRefused && quoteMissing}
              aria-describedby={quoteRefused && quoteMissing ? `quote-why-${target.id}` : undefined}
              onChange={(e) => {
                setAnchor(undefined);
                setTyped(e.target.value);
                setQuoteRefused(false);
              }}
              onBlur={fromTyped}
            />
          </label>
          {quoteRefused && quoteMissing ? (
            <small role="alert" id={`quote-why-${target.id}`}>
              This quote is not in the text, so nothing was sent. Fix the wording or clear the
              quote.
            </small>
          ) : (
            typed && !anchor && <small>Not found in the text yet: check the exact wording.</small>
          )}
          {unquoted && !typed && !anchor && (
            <small role="status">
              That selection could not be quoted. Type the words to quote instead.
            </small>
          )}
          {anchor && (
            <small>
              Quoting characters {String(anchor.start)}–{String(anchor.end)}.{' '}
              <button
                type="button"
                onClick={() => {
                  setAnchor(undefined);
                  setTyped('');
                }}
              >
                Remove quote
              </button>
            </small>
          )}
          <label>
            <input
              type="checkbox"
              checked={personal}
              onChange={(e) => {
                setPersonal(e.target.checked);
              }}
            />{' '}
            Private note (only you see it)
          </label>
          <button
            type="button"
            disabled={!comment.trim() || ws.writer.busy}
            onClick={() => {
              submit();
            }}
          >
            Post comment
          </button>
          {target.decides && !may.decide && (
            <p className="muted">
              {may.signed
                ? `Revision ${String(session.revision)} is signed, so its decisions are final; comments are still open.`
                : 'Only a reviewer or the owner records a decision here; your comment is still heard.'}
            </p>
          )}
          {target.decides && may.decide && (
            <fieldset>
              <legend>Answer {target.name} (also saves the comment above)</legend>
              <div className="actions">
                {CHOICES.map((c) => (
                  <button
                    key={c}
                    type="button"
                    disabled={ws.writer.busy}
                    aria-pressed={status === 'current' && impact?.choice === c}
                    onClick={() => {
                      submit(c);
                    }}
                  >
                    {c}
                  </button>
                ))}
              </div>
            </fieldset>
          )}
        </div>
      )}
      <ul className="threads" aria-label={`Comments on ${target.name}`}>
        {threads(session.feedback.events, target.id).map((t) => (
          <ThreadView
            key={t.root.id}
            thread={t}
            ws={ws}
            post={post}
            keep={
              keep &&
              ((text) => {
                keep(`Edit comment on ${target.name}`, text);
              })
            }
          />
        ))}
      </ul>
    </aside>
  );
}
