// The optional backlog workspace: a searchable list, hierarchy and dependency views, one item's
// details (source, score breakdown, discussion, tasks, parent) and its dedicated editor. Every
// operation is a contract I change, so each is available headlessly too.
import { backlogSlot } from './slots.ts';
import { Fragment, useEffect, useRef, useState } from 'react';

import { taskLine } from '../domain/markdown.ts';
import type { ItemChange } from '../domain/review.ts';
import {
  diffItems,
  itemGraph,
  itemName,
  matchesQuery,
  own,
  permissions,
} from '../domain/review.ts';
import type { Item } from '../domain/schemas.ts';
import { Blocks } from './Blocks.tsx';
import type { Workspace } from './context.ts';
import { Graph } from './Graph.tsx';
import { FeedbackPanel } from './FeedbackPanel.tsx';
import { ImpactChanges } from './ImpactChanges.tsx';
import { BacklogReport, OtherFields, RolledUp } from './ItemFields.tsx';
import { ItemEditor } from './ItemEditor.tsx';
import { KeptText, NO_LONGER_DRAFT } from './KeptText.tsx';
import { DraftScope } from './DraftScope.tsx';
import { useDraft } from './drafts.ts';
import type { Sent } from './useWriter.ts';

const VIEWS = ['List', 'Hierarchy', 'Dependencies'] as const;
type ViewName = (typeof VIEWS)[number];

type Run = (action: string, data: Record<string, unknown>, saved: string) => Promise<boolean>;
/** As `Run`, saying what became of the write: the item editor needs to know whether it may have
 * landed (useWriter `Sent`). */
type Send = (action: string, data: Record<string, unknown>, saved: string) => Promise<Sent>;

// Read-only on every revision, so a published item's plan and proof can be reviewed in full.
const LIST_FIELDS = [
  ['acceptance', 'Acceptance criteria'],
  ['changes', 'Expected changes'],
  ['proof', 'Completion proof'],
] as const;

function Details({
  ws,
  item,
  run,
  send,
  onEditing,
}: {
  ws: Workspace;
  item: Item;
  run: Run;
  send: Send;
  /** Told when the editor opens or closes, so the backlog keeps it from being discarded. */
  onEditing: (open: boolean) => void;
}) {
  const { session } = ws;
  const [editing, setEditing] = useState(false);
  // Focus returns to Edit item when the editor it opened closes (saved or cancelled), if it was
  // still in the editor: a save that lands after the reader moved on leaves focus where it is.
  // With Edit item gone (the session left draft meanwhile), the item's title takes it.
  const opener = useRef<HTMLButtonElement>(null);
  const title = useRef<HTMLHeadingElement>(null);
  const editorBox = useRef<HTMLDivElement>(null);
  const reopen = useRef(false);
  useEffect(() => {
    if (editing || !reopen.current) return;
    reopen.current = false;
    (opener.current ?? title.current)?.focus();
  }, [editing]);
  useEffect(() => {
    onEditing(editing);
    return () => {
      onEditing(false);
    };
  }, [editing, onEditing]);
  const [text, setText] = useState('');
  useDraft(text.trim() !== '', 'Add to the shared discussion');
  const [target, setTarget] = useState('');
  const items = session.content.items;
  const parentId =
    own(session.report.items, item.id)?.parent ??
    items.find((i) => i.children.includes(item.id))?.id;
  const parent = items.find((i) => i.id === parentId);
  const score = own(session.report.items, item.id);
  // Editing needs both a draft and a role the server lets change items (owner or editor).
  const draft = session.state === 'draft' && permissions(session).edit;
  const body = useRef<HTMLDivElement>(null);
  const impact = session.feedback.impacts.find((i) => i.item_id === item.id);

  const feedback = session.revision > 0 && (
    <FeedbackPanel
      target={{ id: item.id, name: itemName(item), body: item.body, decides: true }}
      impact={impact}
      status={impact?.status ?? 'unanswered'}
      ws={ws}
      source={body}
    />
  );
  if (editing) {
    // The same root and child positions as the view below, so the feedback panel (and any text
    // typed or kept in it) stays mounted while the item is edited.
    // With no feedback panel (revision 0) the editor takes the whole row: a class change, so the
    // root stays the same element.
    return (
      <section
        className={feedback ? 'group' : 'group single'}
        aria-label={`Item ${itemName(item)}`}
        tabIndex={-1}
      >
        <div ref={editorBox}>
          <ItemEditor
            item={item}
            frozen={draft ? undefined : NO_LONGER_DRAFT}
            save={(data) => send('patch_item', { id: item.id, ...data }, `Saved ${itemName(item)}`)}
            close={() => {
              reopen.current = focusWasIn(editorBox.current);
              setEditing(false);
            }}
          />
        </div>
        {text.trim() ? (
          // The discussion box is not shown while the item is edited: its text stays in view.
          <aside className="notice stack" aria-label="Unsent discussion text">
            <p>
              Your discussion text is kept, not sent. It can be edited and posted again once the
              editor closes, if this revision is still a draft; if not, it stays in view to copy.
            </p>
            <label>
              Add to the shared discussion (not sent)
              <textarea readOnly value={text} />
            </label>
          </aside>
        ) : null}
        {feedback}
      </section>
    );
  }
  return (
    // Focusable from script only: the unsent-text notice moves focus to the item it shows.
    <section className="group" aria-label={`Item ${itemName(item)}`} tabIndex={-1}>
      <article>
        <p className="tag">
          {item.kind} · {itemName(item)}
          {item.archived && ' · archived'}
        </p>
        <h3 ref={title} tabIndex={-1}>
          {item.title}
        </h3>
        {impact && <ImpactChanges impact={impact} name={itemName(item)} ws={ws} />}
        <div ref={body}>
          <Blocks
            source={item.body}
            // Task boxes lock while a request is in flight, as every other write control does.
            {...(draft && !ws.writer.busy
              ? {
                  onToggle: (index: number) =>
                    void run(
                      'toggle_task',
                      { id: item.id, index, line: taskLine(item.body, index) },
                      'Task updated',
                    ),
                }
              : {})}
          />
        </div>
        <dl className="fields">
          <dt>Parent</dt>
          <dd>{parent ? `${itemName(parent)} · ${parent.title}` : 'None'}</dd>
          <dt>Owner</dt>
          <dd>{item.owner || '—'}</dd>
          <dt>Repository</dt>
          <dd>{item.repository || '—'}</dd>
          <dt>Labels</dt>
          <dd>{item.labels.join(', ') || '—'}</dd>
          <dt>Milestone</dt>
          <dd>{item.milestone || '—'}</dd>
          <dt>Status</dt>
          <dd>{item.status || '—'}</dd>
          <dt>Files</dt>
          <dd>
            {item.file_count === null ? '—' : `${String(item.file_count)} changed`}
            {item.files.length > 0 && (
              <ul>
                {item.files.map((f) => (
                  <li key={f}>{f}</li>
                ))}
              </ul>
            )}
          </dd>
          <dt>Estimate</dt>
          <dd>{estimate(item)}</dd>
          {score && (
            <>
              <dt>Rolled up</dt>
              <dd>
                <RolledUp of={score.totals} />
              </dd>
            </>
          )}
          <dt>Scope</dt>
          <dd className="prewrap">{item.scope || '—'}</dd>
          {LIST_FIELDS.map(([k, label]) => (
            <Fragment key={k}>
              <dt>{label}</dt>
              <dd>
                {item[k].length ? (
                  <ul>
                    {item[k].map((v, i) => (
                      <li key={i} className="prewrap">
                        {v}
                      </li>
                    ))}
                  </ul>
                ) : (
                  '—'
                )}
              </dd>
            </Fragment>
          ))}
          <OtherFields item={item} session={session} />
        </dl>
        {score && (
          <details open>
            <summary>Quality score {String(score.score)}%</summary>
            <ul>
              {score.criteria.map((c) => (
                <li key={c.id}>
                  <strong>{c.pass ? 'Pass' : 'Missing'}</strong> · {c.id} {c.name}
                  {c.evidence && ` · ${c.evidence}`}
                </li>
              ))}
            </ul>
          </details>
        )}
        <h4>Shared discussion</h4>
        {item.discussion.length ? (
          <ul>
            {item.discussion.map((d, i) => (
              <li key={i}>
                <small>
                  {d.actor.id}
                  {d.actor.kind !== 'unknown' && ` (${d.actor.kind})`} · {d.at}
                  {d.revision !== null && ` · on R${String(d.revision)}`}
                  {d.imported && ' · imported'}
                </small>
                <p>{d.text}</p>
              </li>
            ))}
          </ul>
        ) : (
          <p className="muted">No discussion yet.</p>
        )}
      </article>
      <aside aria-label={`Actions for ${itemName(item)}`}>
        {draft ? (
          <div className="stack">
            <div className="actions">
              <button
                ref={opener}
                type="button"
                onClick={() => {
                  setEditing(true);
                }}
              >
                Edit item
              </button>
              <button
                type="button"
                disabled={ws.writer.busy}
                onClick={() =>
                  void run(
                    item.archived ? 'restore_item' : 'archive_item',
                    { id: item.id },
                    item.archived ? 'Item restored' : 'Item archived',
                  )
                }
              >
                {item.archived ? 'Restore item' : 'Archive item'}
              </button>
            </div>
            <label>
              New parent
              <select
                value={target}
                onChange={(e) => {
                  setTarget(e.target.value);
                }}
              >
                <option value="">Choose a parent</option>
                {items
                  .filter((i) => i.id !== item.id && i.id !== parent?.id)
                  .map((i) => (
                    <option key={i.id} value={i.id}>
                      {itemName(i)} · {i.title}
                    </option>
                  ))}
              </select>
            </label>
            <button
              type="button"
              disabled={!target || ws.writer.busy}
              onClick={() =>
                void run(
                  'link',
                  { id: target, relation: 'children', target: item.id },
                  'Item moved',
                ).then((ok) => {
                  if (ok) setTarget((now) => (now === target ? '' : now));
                })
              }
            >
              Move item
            </button>
            <label>
              Add to the shared discussion
              <textarea
                value={text}
                onChange={(e) => {
                  setText(e.target.value);
                }}
              />
            </label>
            <button
              type="button"
              disabled={!text.trim() || ws.writer.busy}
              onClick={() => {
                const sent = text;
                void run('discuss', { id: item.id, text: sent }, 'Posted to the discussion').then(
                  (ok) => {
                    // Clear only what was posted; text typed while it saved stays as the draft.
                    if (ok) setText((now) => (now === sent ? '' : now));
                  },
                );
              }}
            >
              Post to discussion
            </button>
          </div>
        ) : (
          <>
            {text.trim() && (
              <KeptText
                label="Add to the shared discussion"
                text={text}
                reason={NO_LONGER_DRAFT}
                dismiss={() => {
                  setText('');
                }}
              />
            )}
            <p className="muted">
              {session.state !== 'draft'
                ? 'This revision is frozen. Start a revision in Handover to edit it.'
                : 'Only the owner and editors change the backlog; use the feedback below.'}
            </p>
          </>
        )}
      </aside>
      {feedback}
    </section>
  );
}

function Compare({
  changes,
  close,
  title,
}: {
  changes: ItemChange[];
  close: () => void;
  title: string;
}) {
  return (
    <section className="notice" aria-label={title}>
      <h4>{title}</h4>
      <p>
        {String(changes.length)} field{changes.length === 1 ? '' : 's'} changed.
      </p>
      {changes.length > 0 && (
        <div className="scroll" tabIndex={0} role="group" aria-label="Changed fields">
          <table>
            <thead>
              <tr>
                <th scope="col">Item</th>
                <th scope="col">Field</th>
                <th scope="col">Before</th>
                <th scope="col">After</th>
              </tr>
            </thead>
            <tbody>
              {changes.map((c) => (
                <tr key={`${c.id}-${c.field}`}>
                  <td>{c.label}</td>
                  <td>{c.field}</td>
                  <td>{c.before}</td>
                  <td>{c.after}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <button type="button" onClick={close}>
        Close comparison
      </button>
    </section>
  );
}

/** Size, tokens and minutes, leaving out what is not set; a dash when none is. */
function estimate(item: Item): string {
  const parts = [
    item.size,
    item.tokens === null ? '' : `${String(item.tokens)} tokens`,
    item.minutes === null ? '' : `${String(item.minutes)} minutes`,
  ].filter(Boolean);
  return parts.join(' · ') || '—';
}

/** Whether focus is in `box`, or nowhere in particular (the page itself). */
function focusWasIn(box: HTMLElement | null): boolean {
  const active = document.activeElement;
  return !active || active === document.body || Boolean(box?.contains(active));
}

export function Backlog({ ws }: { ws: Workspace }) {
  const { session } = ws;
  const [mode, setMode] = useState<ViewName>('List');
  const [search, setSearch] = useState('');
  const [selected, setSelected] = useState<string>();
  // An open item editor is never discarded by choosing another item or resetting the view.
  const [editorOpen, setEditorOpen] = useState(false);
  const [held, setHeld] = useState('');
  // Every item chosen so far keeps its details mounted (hidden while another is chosen), so its
  // unsaved discussion text and feedback drafts (comment, quote, comment edit) survive choosing
  // another item and coming back, as Review keeps a filtered-out card's draft.
  const [visited, setVisited] = useState<string[]>([]);
  // Items holding unsent text: one not shown is named in a notice, never only in the leave prompt.
  const [holding, setHolding] = useState<string[]>([]);
  const choose = (id: string | undefined, then?: () => void) => {
    if (editorOpen && id !== selected) {
      setHeld('Save or cancel the open edit first; it is kept until you do.');
      return;
    }
    setHeld('');
    setSelected(id);
    if (id !== undefined) setVisited((all) => (all.includes(id) ? all : [...all, id]));
    then?.();
  };
  // An item shown from the unsent-text notice takes focus once it is in view (its button goes).
  const boxes = useRef(new Map<string, HTMLDivElement>());
  const reveal = useRef<string | undefined>(undefined);
  useEffect(() => {
    const id = reveal.current;
    if (id === undefined) return;
    reveal.current = undefined;
    boxes.current.get(id)?.querySelector<HTMLElement>('section[aria-label]')?.focus();
  });
  const [creating, setCreating] = useState(false);
  // Focus returns to New item when the editor it opened closes, if it was still in the editor;
  // with New item gone (the session left draft meanwhile), the backlog's heading takes it.
  const newItem = useRef<HTMLButtonElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const newBox = useRef<HTMLDivElement>(null);
  const backToNew = useRef(false);
  useEffect(() => {
    if (creating || !backToNew.current) return;
    backToNew.current = false;
    (newItem.current ?? heading.current)?.focus();
  }, [creating]);
  const [changes, setChanges] = useState<{ title: string; rows: ItemChange[] }>();
  // What to compare the backlog with: the revision a draft started from, or the one before the
  // published revision.
  const base = session.state === 'draft' ? session.revision : session.revision - 1;
  const items = session.content.items;
  const visible = items.filter((i) =>
    matchesQuery(search, i.key, i.id, i.title, i.owner, i.body, ...i.labels),
  );
  const current = items.find((i) => i.id === selected);

  const send: Send = (action, data, saved) => {
    const command = { action, data };
    return ws.writer.send(
      backlogSlot(action, data),
      session,
      command,
      async (w) => {
        const next = await ws.api.change(session.id, w, command);
        setChanges({ title: 'Affected records', rows: diffItems(items, next.content.items) });
        ws.update(next);
      },
      saved,
    );
  };
  const run: Run = async (action, data, saved) => (await send(action, data, saved)) === 'saved';

  const graph =
    mode === 'List'
      ? undefined
      : itemGraph(visible, mode === 'Hierarchy' ? 'children' : 'blockers');

  return (
    <div className="stack">
      <div className="line">
        <h3 ref={heading} tabIndex={-1}>
          Backlog · {String(visible.length)} of {String(items.length)} items
        </h3>
        {session.state === 'draft' && permissions(session).edit && !creating && (
          <button
            ref={newItem}
            type="button"
            className="primary"
            onClick={() => {
              setCreating(true);
            }}
          >
            New item
          </button>
        )}
      </div>
      <BacklogReport session={session} />
      {creating && (
        <div ref={newBox}>
          <ItemEditor
            item={undefined}
            frozen={
              session.state === 'draft' && permissions(session).edit ? undefined : NO_LONGER_DRAFT
            }
            save={(data) => send('add_item', data, 'Item added')}
            close={() => {
              backToNew.current = focusWasIn(newBox.current);
              setCreating(false);
            }}
          />
        </div>
      )}
      <div className="filters" role="search">
        <label>
          Search the backlog
          <input
            type="search"
            value={search}
            onChange={(e) => {
              setSearch(e.target.value);
            }}
          />
        </label>
        <fieldset>
          <legend>View</legend>
          <div className="actions">
            {VIEWS.map((m) => (
              <button
                key={m}
                type="button"
                aria-pressed={mode === m}
                onClick={() => {
                  setMode(m);
                }}
              >
                {m}
              </button>
            ))}
            <button
              type="button"
              onClick={() => {
                choose(undefined, () => {
                  setSearch('');
                  setMode('List');
                });
              }}
            >
              Reset backlog view
            </button>
          </div>
        </fieldset>
      </div>
      {base >= 1 && items.length > 0 && (
        <button
          type="button"
          onClick={() =>
            void ws.writer.read(async () => {
              const earlier = await ws.api.revision(session.id, base);
              setChanges({
                title: `Changes since revision ${String(base)}`,
                rows: diffItems(earlier.content.items, items),
              });
            })
          }
        >
          Compare with revision {String(base)}
        </button>
      )}
      {changes && (
        <Compare
          title={changes.title}
          changes={changes.rows}
          close={() => {
            setChanges(undefined);
          }}
        />
      )}
      {!items.length ? (
        <p className="muted">No backlog items in this session.</p>
      ) : graph ? (
        <Graph
          label={mode === 'Hierarchy' ? 'Parents and children' : 'Dependencies'}
          verb={mode === 'Hierarchy' ? 'contains' : 'is blocked by'}
          nodes={graph.nodes}
          edges={graph.edges}
          selected={selected}
          onSelect={choose}
        />
      ) : (
        <div className="scroll" tabIndex={0} role="group" aria-label="Backlog items">
          <table>
            <thead>
              <tr>
                <th scope="col">Item</th>
                <th scope="col">Owner</th>
                <th scope="col">Labels</th>
                <th scope="col">Children</th>
                <th scope="col">Blocked by</th>
              </tr>
            </thead>
            <tbody>
              {visible.map((i) => (
                <tr key={i.id}>
                  <td>
                    <button
                      type="button"
                      aria-pressed={i.id === selected}
                      onClick={() => {
                        choose(i.id);
                      }}
                    >
                      {itemName(i)} · {i.title}
                    </button>
                  </td>
                  <td>{i.owner}</td>
                  <td>{i.labels.join(', ')}</td>
                  <td>{i.children.join(', ')}</td>
                  <td>{i.blockers.join(', ')}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {held && <p role="alert">{held}</p>}
      {/* Always mounted, so the notice is announced when it appears. */}
      <div role="status">
        {(() => {
          const unseen = items.filter((i) => i.id !== current?.id && holding.includes(i.id));
          return (
            unseen.length > 0 && (
              <section className="notice" aria-label="Unsent text out of view">
                <p>Unsent text is kept on an item not shown now:</p>
                <div className="actions">
                  {unseen.map((i) => (
                    <button
                      key={i.id}
                      type="button"
                      onClick={() => {
                        reveal.current = i.id;
                        choose(i.id);
                      }}
                    >
                      Show {itemName(i)}
                    </button>
                  ))}
                </div>
              </section>
            )
          );
        })()}
      </div>
      {visited.map((id) => {
        const item = items.find((i) => i.id === id);
        return (
          item && (
            <div
              key={id}
              hidden={id !== current?.id}
              ref={(el) => {
                if (el) boxes.current.set(id, el);
                else boxes.current.delete(id);
              }}
            >
              <DraftScope id={id} name={`Item ${itemName(item)}`} holding={setHolding}>
                <Details ws={ws} item={item} run={run} send={send} onEditing={setEditorOpen} />
              </DraftScope>
            </div>
          )
        );
      })}
    </div>
  );
}
