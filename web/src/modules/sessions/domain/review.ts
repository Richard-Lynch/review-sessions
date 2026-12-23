// What the review page derives from a session: one row per card, its status, the filters and their
// totals, comment threads and the dependency graph. Pure, so the page and its tests agree.
import type { Card, FeedbackEvent, Impact, ImpactStatus, Item, Session } from './schemas.ts';

/** A card's status: its decision's, or `no_decision` for a section or checklist, which take none. */
export type RowStatus = ImpactStatus | 'no_decision';

export interface Row {
  card: Card;
  impact: Impact | undefined;
  status: RowStatus;
}

export const FILTERS = ['All', 'Unresolved', 'Changed', 'Answered'] as const;
export type Filter = (typeof FILTERS)[number];

export function rows(session: Session): Row[] {
  return session.content.cards.map((card) => {
    const impact = session.feedback.impacts.find((i) => i.item_id === card.id);
    const status = card.kind === 'question' ? (impact?.status ?? 'unanswered') : 'no_decision';
    return { card, impact, status };
  });
}

/** Whether a row's earlier answer was invalidated by a change. */
export function isChanged(row: Row): boolean {
  return row.status === 'needs_review' || row.status === 'unresolved_baseline';
}

export function matchesFilter(filter: Filter, row: Row): boolean {
  switch (filter) {
    case 'All':
      return true;
    case 'Answered':
      return row.status === 'current';
    case 'Changed':
      return isChanged(row);
    case 'Unresolved':
      return !['current', 'retired', 'no_decision'].includes(row.status);
  }
}

/** Whether a row takes a decision at all (question cards do; sections and checklists don't). */
export function isDecision(row: Row): boolean {
  return row.status !== 'no_decision';
}

/** The latest decision on `itemId`, with who made it. */
export function latestAnswer(events: FeedbackEvent[], itemId: string): FeedbackEvent | undefined {
  return events.filter((e) => e.item_id === itemId && e.choice && !e.private).at(-1);
}

export function matchesQuery(query: string, ...fields: string[]): boolean {
  const needle = query.trim().toLowerCase();
  return !needle || fields.join(' ').toLowerCase().includes(needle);
}

export interface View {
  /** The rows the page shows, in document order. */
  visible: Row[];
  /** For each filter, how many rows it would show with the same query and graph selection. */
  totals: Record<Filter, number>;
}

/**
 * Whether `row` passes the combined filters `chosen` (none, or 'All', shows every row). Pressed
 * filters widen each other: a row shows if any of them matches it. So each pressed button's total
 * is the rows it matches, all of them on the page; rows two pressed filters both match are shown
 * once, so the totals can add up to more than the page shows. No combination shows counts but
 * no rows.
 */
export function matchesFilters(chosen: readonly Filter[], row: Row): boolean {
  return !chosen.length || chosen.includes('All') || chosen.some((f) => matchesFilter(f, row));
}

/**
 * The rows shown for a query, combined filters and a graph selection (a card and its direct
 * dependencies), with each filter's own total over the same query and selection, so they agree.
 */
export function view(
  all: Row[],
  query: string,
  chosen: readonly Filter[],
  selected?: string,
): View {
  const near = selected ? neighbours(all, selected) : undefined;
  const scoped = all.filter(
    ({ card }) =>
      matchesQuery(query, card.id, card.title, card.body) && (!near || near.has(card.id)),
  );
  const total = (f: Filter) => scoped.filter((r) => matchesFilter(f, r)).length;
  const totals = {
    All: total('All'),
    Unresolved: total('Unresolved'),
    Changed: total('Changed'),
    Answered: total('Answered'),
  };
  return { visible: scoped.filter((r) => matchesFilters(chosen, r)), totals };
}

function neighbours(all: Row[], id: string): Set<string> {
  const near = new Set([id]);
  for (const { card } of all) {
    if (card.id === id) card.depends_on.forEach((d) => near.add(d));
    if (card.depends_on.includes(id)) near.add(card.id);
  }
  return near;
}

export interface Thread {
  root: FeedbackEvent;
  /** The text as last edited. */
  text: string;
  edits: number;
  archived: boolean;
  /** A private note shared as a copy: frozen from then on (edit the shared copy). */
  shared: boolean;
}

/** Comment threads on one item: each added comment with its later edits and archive applied. */
export function threads(events: FeedbackEvent[], itemId: string): Thread[] {
  // By time: shared and private events number their streams independently, so seq alone would
  // interleave them out of order (a shared copy above the note it was shared from). Ties keep the
  // private stream first, then seq, so the order is stable.
  const mine = events
    .filter((e) => e.item_id === itemId)
    .sort(
      (a, b) =>
        Date.parse(a.at) - Date.parse(b.at) ||
        Number(b.private) - Number(a.private) ||
        a.seq - b.seq,
    );
  return mine
    .filter((e) => e.action === 'add' && e.comment !== null)
    .map((root) => {
      const id = root.comment_id ?? root.id;
      const later = mine.filter(
        (e) => e.comment_id === id && e.id !== root.id && e.private === root.private,
      );
      const edits = later.filter((e) => e.action === 'edit');
      return {
        root,
        text: edits.at(-1)?.comment ?? root.comment ?? '',
        edits: edits.length,
        archived: later.some((e) => e.action === 'archive'),
        shared: later.some((e) => e.action === 'share'),
      };
    });
}

/** An item's display key, or its local ID while it has none. */
export function itemName(item: { key: string; id: string }): string {
  return item.key || item.id;
}

export interface Node {
  id: string;
  label: string;
}
export interface Edge {
  from: string;
  to: string;
}

/** The card graph: an edge from each card to every card it depends on. */
export function cardGraph(all: Row[]): { nodes: Node[]; edges: Edge[] } {
  const ids = new Set(all.map((r) => r.card.id));
  return {
    nodes: all.map(({ card }) => ({ id: card.id, label: card.title })),
    edges: all.flatMap(({ card }) =>
      card.depends_on.filter((d) => ids.has(d)).map((to) => ({ from: card.id, to })),
    ),
  };
}

/** The backlog graph: parent to child, or blocked item to its blocker. */
export function itemGraph(
  items: Item[],
  kind: 'children' | 'blockers',
): { nodes: Node[]; edges: Edge[] } {
  const ids = new Set(items.map((i) => i.id));
  return {
    nodes: items.map((i) => ({ id: i.id, label: `${itemName(i)} · ${i.title}` })),
    edges: items.flatMap((i) =>
      i[kind].filter((d) => ids.has(d)).map((to) => ({ from: i.id, to })),
    ),
  };
}

export interface ItemChange {
  id: string;
  label: string;
  field: string;
  before: string;
  after: string;
}

// Bookkeeping the server sets on writes (timestamps, and which fields were supplied or cleared):
// not a change anyone made.
const STAMPS = new Set(['created_at', 'updated_at', 'provided', 'cleared']);

const shown = (v: unknown) => (typeof v === 'string' ? v : JSON.stringify(v));

/** Every field that differs between two versions of the backlog, item by item. */
export function diffItems(before: Item[], after: Item[]): ItemChange[] {
  const ids = [...new Set([...before.map((i) => i.id), ...after.map((i) => i.id)])];
  return ids.flatMap((id) => {
    const a = before.find((i) => i.id === id);
    const b = after.find((i) => i.id === id);
    const either = b ?? a;
    const label = either ? `${itemName(either)} · ${either.title}` : id;
    if (!a || !b) {
      return [
        {
          id,
          label,
          field: 'item',
          before: a ? 'present' : 'absent',
          after: b ? 'present' : 'absent',
        },
      ];
    }
    const fields = [...new Set([...Object.keys(a), ...Object.keys(b)])];
    return fields
      .filter((f) => !STAMPS.has(f) && shown(a[f]) !== shown(b[f]))
      .map((field) => ({ id, label, field, before: shown(a[field]), after: shown(b[field]) }));
  });
}

/** Each node's layer: 0 for nodes nothing points at, then one more than the deepest parent. */
export function layers(nodes: Node[], edges: Edge[]): Map<string, number> {
  const depth = new Map(nodes.map((n) => [n.id, 0]));
  // Longest path, bounded by the node count so a cycle cannot loop forever.
  let pass = 0;
  while (pass < nodes.length) {
    pass += 1;
    let moved = false;
    for (const { from, to } of edges) {
      const next = (depth.get(from) ?? 0) + 1;
      if (next > (depth.get(to) ?? 0) && next < nodes.length) {
        depth.set(to, next);
        moved = true;
      }
    }
    if (!moved) break;
  }
  return depth;
}

/** What the caller may do on this session, by the server's own rules (application/service.py,
 * feedback.py, decisions.py): controls the server would refuse are not offered. */
export interface Permissions {
  /** Change commands: lifecycle (publish, revise), content, items and discussion. */
  edit: boolean;
  /** Owner-only: reopen and the portable package. (The server also keeps archive and
   * membership to owners; this client offers neither control.) */
  own: boolean;
  /** Comment on the published revision (owners, editors and reviewers). */
  respond: boolean;
  /** Record a decision: a human owner or reviewer, while this revision is not signed. */
  decide: boolean;
  /** Sign this revision: a human reviewer only (the server refuses any other signer). */
  sign: boolean;
  /** This revision has a signature, so its decisions are final. */
  signed: boolean;
}

export function permissions(session: Session): Permissions {
  const { role, state } = session;
  const human = session.actor.kind === 'human';
  const published = state === 'published';
  const signed = session.feedback.signatures.some((s) => s.revision === session.revision);
  return {
    edit: role === 'owner' || role === 'editor',
    own: role === 'owner',
    respond: published && (role === 'owner' || role === 'editor' || role === 'reviewer'),
    decide: published && human && (role === 'owner' || role === 'reviewer') && !signed,
    sign: published && human && role === 'reviewer',
    signed,
  };
}

/** The member IDs of `session` (its `members` map), for an exception's owner. */
export function memberIds(session: Session): string[] {
  const { members } = session;
  return members && typeof members === 'object' && !Array.isArray(members)
    ? Object.keys(members)
    : [];
}

/** How many events this reader's private-note stream has, as read (the view lists only theirs). */
export function notesSeq(session: Session): number {
  return session.feedback.events.filter((e) => e.private).length;
}

/** An exception as an earlier signer approved it (readiness `exceptions`). */
export interface Approved {
  item_id: string;
  owner: string;
  reason: string;
  date: string;
  scope: string;
  approved_by: { id: string };
}

/**
 * What one approval is bound to: the revision and every term the reader was shown. If any of it
 * changes (another revision, new wording), the old approval no longer matches anything.
 */
export function approvalKey(revision: number, e: Approved): string {
  return JSON.stringify([
    revision,
    e.approved_by.id,
    e.item_id,
    e.owner,
    e.reason,
    e.date,
    e.scope,
  ]);
}

/**
 * From earlier signers' exceptions and the keys this reader approved: the exceptions to send (at
 * most one per item, exactly the terms approved) and the items still uncovered.
 */
export function reapproved(
  revision: number,
  earlier: Approved[],
  approvals: readonly string[],
): { send: Omit<Approved, 'approved_by'>[]; uncovered: string[] } {
  const send: Omit<Approved, 'approved_by'>[] = [];
  for (const e of earlier) {
    if (!approvals.includes(approvalKey(revision, e))) continue;
    if (send.some((x) => x.item_id === e.item_id)) continue;
    const { item_id, owner, reason, date, scope } = e;
    send.push({ item_id, owner, reason, date, scope });
  }
  const items = [...new Set(earlier.map((e) => e.item_id))];
  return { send, uncovered: items.filter((i) => !send.some((x) => x.item_id === i)) };
}

/**
 * `record[key]` only if `record` has it as its own property. Keys from the server (item IDs,
 * field names) may be any string, `toString` and `constructor` included, which a plain lookup
 * would find on the prototype.
 */
export function own<T>(record: Readonly<Record<string, T>>, key: string): T | undefined {
  return Object.hasOwn(record, key) ? record[key] : undefined;
}
