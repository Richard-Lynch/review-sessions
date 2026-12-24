// The session index: one page at a time (cursor), stable links, a new draft and an import.
import { useEffect, useRef, useState } from 'react';
import { flushSync } from 'react-dom';

import type { Catalog, ContentInput, Session } from '../domain/schemas.ts';
import type { SessionsApi } from '../ports/SessionsApi.ts';
import { link, packageIdentity, parsePackage } from './links.ts';
import type { Writer } from './useWriter.ts';
import { useDraft } from './drafts.ts';

export function SessionIndex({
  api,
  writer,
  open,
  choose,
  ask,
  prompting,
  departed,
}: {
  api: SessionsApi;
  writer: Writer;
  /** Show a session this index just made (a create or an import): its input was sent. */
  open: (session: Session) => void;
  /** Open an existing session from the list: the page asks first while input is typed. */
  choose: (id: string, again: () => void) => void;
  /** The page's leave guard: ask before `go`, or call `stay` if the reader stays. */
  ask: (go: () => void, stay: () => void) => void;
  /** Whether the page's leave prompt is open now (the reader asked to go somewhere else). */
  prompting: () => boolean;
  /** How many times the page has left (or opened a session) so far: an answer to a create or an
   * import sent before the latest of those is not acted on. */
  departed: () => number;
}) {
  // Where the shown list is (its cursor and the cursors of the pages before it), and the page
  // asked for. The shown position moves only when the asked-for page arrives, so a failed read
  // leaves the list, Previous and Next as they were.
  const [shown, setShown] = useState<Position>({ cursor: 0, pages: [] });
  const [asked, setAsked] = useState<Position & { attempt: number }>({
    cursor: 0,
    pages: [],
    attempt: 0,
  });
  const [failed, setFailed] = useState(false);
  const [list, setList] = useState<Catalog>();
  const [title, setTitle] = useState('');
  const [question, setQuestion] = useState('');
  const [source, setSource] = useState('');
  useDraft(Boolean(title.trim() || question.trim()), 'New session');
  useDraft(Boolean(source.trim()), 'Import a package');
  // The forms as typed now, read when a create or an import returns.
  // A form is read-only while its own request is in flight: the page moves to the new session when
  // it succeeds, so text typed meanwhile would be lost. Read-only, not disabled, keeps focus.
  const [creating, setCreating] = useState(false);
  const [importing, setImporting] = useState(false);
  const typed = useRef({ title, question, source });
  useEffect(() => {
    typed.current = { title, question, source };
  }, [title, question, source]);
  const [invalid, setInvalid] = useState('');
  const nextCursor = list?.next_cursor ?? null;

  // A create or an import made `made`. Opening it unmounts the index, so text typed in the other
  // form is asked about first; staying keeps the index, its list read again to show what was made.
  function finish(made: Session, other: boolean, ticket: number) {
    // The reader has left since this was sent (they chose to, after the prompt or with nothing
    // typed): the answer neither navigates, nor asks, nor writes the address. What was made is in
    // the list when the reader next sees it.
    if (departed() !== ticket) return;
    // The reader asked to go elsewhere while this was in flight, and is being asked about it: the
    // answer neither navigates nor replaces that question. Its text is cleared already (so the
    // prompt no longer lists it) and the list is read again so what was made shows; Stay keeps
    // the reader here, Discard and leave goes where they asked.
    if (prompting()) {
      setAsked((now) => ({ ...now, attempt: now.attempt + 1 }));
      return;
    }
    if (!other) {
      open(made);
      return;
    }
    ask(
      () => {
        open(made);
      },
      () => {
        setAsked((now) => ({ ...now, attempt: now.attempt + 1 }));
      },
    );
  }

  // Set by a failed open: the list is then read without the writer, whose success would clear
  // the page's notice of that failure before the reader has read it.
  const quietly = useRef(false);
  useEffect(() => {
    // Only the latest page asked for is shown: an earlier read that answers later is dropped.
    let live = true;
    const load = async () => {
      const page = await api.list(asked.cursor);
      if (!live) return;
      setList(page);
      setShown({ cursor: asked.cursor, pages: asked.pages });
    };
    const quiet = quietly.current;
    quietly.current = false;
    void (
      quiet
        ? load().then(
            () => true,
            () => false,
          )
        : writer.read(load)
    ).then((ok) => {
      if (live) setFailed(!ok);
    });
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `writer` is a new object each render; read again only for a new page or a retry
  }, [api, asked]);

  return (
    <div className="stack">
      <h2>Sessions</h2>
      {failed && (
        <p>
          <button
            type="button"
            disabled={writer.busy}
            onClick={() => {
              setAsked((now) => ({ ...now, attempt: now.attempt + 1 }));
            }}
          >
            Load the list again
          </button>
        </p>
      )}
      {list && !list.sessions.length && <p className="muted">No sessions yet. Start one below.</p>}
      {list && list.sessions.length > 0 && (
        <ul className="tiles" aria-label="Sessions">
          {list.sessions.map((s) => (
            <li key={s.id}>
              <article>
                <p className="tag">
                  {s.state} · version {String(s.version)}
                </p>
                <h3>
                  <a
                    href={link(s.id)}
                    onClick={(e) => {
                      e.preventDefault();
                      // If the session cannot be read, the list is read again (a draft made
                      // meanwhile then shows).
                      choose(s.id, () => {
                        quietly.current = true;
                        setAsked((now) => ({ ...now, attempt: now.attempt + 1 }));
                      });
                    }}
                  >
                    {s.title}
                  </a>
                </h3>
              </article>
            </li>
          ))}
        </ul>
      )}
      <nav aria-label="Session pages" className="actions">
        <button
          type="button"
          disabled={writer.busy || !shown.pages.length}
          onClick={() => {
            setAsked((now) => ({
              cursor: shown.pages.at(-1) ?? 0,
              pages: shown.pages.slice(0, -1),
              attempt: now.attempt + 1,
            }));
          }}
        >
          Previous page
        </button>
        <button
          type="button"
          disabled={writer.busy || nextCursor === null}
          onClick={() => {
            if (nextCursor === null) return;
            setAsked((now) => ({
              cursor: nextCursor,
              pages: [...shown.pages, shown.cursor],
              attempt: now.attempt + 1,
            }));
          }}
        >
          Next page
        </button>
      </nav>
      <div className="tiles">
        <form
          className="panel stack"
          aria-label="New session"
          onSubmit={(e) => {
            e.preventDefault();
            let made: Session | undefined;
            // Set only once this press holds the writer (`work` runs then), and released only by
            // it: a second press, refused as busy, neither unlocks the fields nor claims a send.
            let mine = false;
            const content: ContentInput = {
              title,
              cards: question.trim() ? [{ id: 'Q1', title: question, kind: 'question' }] : [],
            };
            const ticket = departed();
            void writer
              .write(
                'create',
                { id: '', version: 0 }, // no session yet: only the retry key is sent
                content,
                async (w) => {
                  mine = true;
                  setCreating(true);
                  // The service fills each card's defaults; the client sends only what was typed.
                  made = await api.create(content, w.retry_key);
                },
                'Draft created',
              )
              .finally(() => {
                if (mine) setCreating(false);
              })
              .then((ok) => {
                if (!ok || !made) return;
                // Cleared and reported before the page is asked to leave: the sent text is not a
                // draft any more, so the leave prompt never lists it.
                flushSync(() => {
                  setTitle((now) => (now === title ? '' : now));
                  setQuestion((now) => (now === question ? '' : now));
                });
                finish(made, typed.current.source.trim() !== '', ticket);
              });
          }}
        >
          <h3>New session</h3>
          <label>
            Title
            <input
              required
              value={title}
              readOnly={creating}
              aria-describedby={creating ? 'create-pending' : undefined}
              onChange={(e) => {
                setTitle(e.target.value);
              }}
            />
          </label>
          <label>
            First question (optional)
            <input
              value={question}
              readOnly={creating}
              aria-describedby={creating ? 'create-pending' : undefined}
              onChange={(e) => {
                setQuestion(e.target.value);
              }}
            />
          </label>
          {creating && (
            <p className="muted" id="create-pending" role="status">
              Creating the draft: these fields can&apos;t be changed until it is answered.
            </p>
          )}
          <button className="primary">Create draft</button>
        </form>
        <form
          className="panel stack"
          aria-label="Import a package"
          onSubmit={(e) => {
            e.preventDefault();
            const sent = source;
            const pack = parsePackage(sent);
            if (typeof pack === 'string') {
              setInvalid(pack);
              return;
            }
            setInvalid('');
            let made: Session | undefined;
            let mine = false; // as for create: only the press that was sent locks and unlocks
            const ticket = departed();
            void writer
              .write(
                'import',
                { id: '', version: 0 }, // no session yet: only the retry key is sent
                // The identity is the text sent, not its parsed value: two pastes JavaScript reads
                // alike (an integer above 2^53, 1.0 and 1) are different packages to the server.
                // Whitespace between tokens is not: the server reads past it, and so does this.
                packageIdentity(sent),
                async (w) => {
                  mine = true;
                  setImporting(true);
                  made = await api.importPackage(sent, w.retry_key);
                },
                'Package imported',
              )
              .finally(() => {
                if (mine) setImporting(false);
              })
              .then((ok) => {
                if (!ok || !made) return;
                flushSync(() => {
                  setSource((now) => (now === sent ? '' : now));
                });
                const other = typed.current;
                finish(made, Boolean(other.title.trim() || other.question.trim()), ticket);
              });
          }}
        >
          <h3>Import a package</h3>
          <label>
            Portable package (JSON)
            <textarea
              required
              value={source}
              aria-invalid={invalid !== ''}
              readOnly={importing}
              aria-describedby={
                [invalid && 'import-error', importing && 'import-pending']
                  .filter(Boolean)
                  .join(' ') || undefined
              }
              onChange={(e) => {
                setSource(e.target.value);
              }}
            />
          </label>
          {invalid && (
            <p id="import-error" className="notice">
              {invalid}
            </p>
          )}
          {importing && (
            <p className="muted" id="import-pending" role="status">
              Importing the package: it can&apos;t be changed until it is answered.
            </p>
          )}
          <button>Import package</button>
        </form>
      </div>
    </div>
  );
}

interface Position {
  cursor: number;
  pages: number[];
}
