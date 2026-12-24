// An in-memory SessionsApi for tests (never the app). It follows the server's rules
// (python/src/review_sessions/modules/sessions/application/{service,feedback,decisions}.py), so a
// view that passes here behaves the same way against the real service:
// - a stale version, or a retry key reused with other input, is refused with 409, and an identical
//   retry returns the first answer with no second effect;
// - revision is the last published number (0 for a draft that was never published). publish adds
//   one; revise and any content edit return a published session to draft; reopen makes an
//   archived session a draft again;
// - feedback goes to the latest published revision only. A choice and a comment are two events.
//   Private notes are a stream of their own. Edit, archive and share name only the original
//   comment (with no private flag, choice or anchor), and only a private note can be shared;
// - impacts, readiness, revisions and exports need a published revision (1 or more; 422 below that,
//   404 above the latest). Only a human reviewer signs (SIGNERS), once per revision, and must cover
//   every blocker with an exception of their own (earlier signers' exceptions are not counted);
//   readiness, a read view, does apply them. A choice on a signed revision is refused (409);
// - roles: change commands need an owner or editor; archive, reopen and the portable package need
//   the owner; readers cannot respond; a decision needs a human owner or reviewer. change, discuss
//   and defer answers all block signing;
// - history and feedback pages are oldest first.
import type {
  Change,
  Command,
  Content,
  FeedbackEvent,
  FeedbackInput,
  HistoryPage,
  Impact,
  Item,
  Readiness,
  Session,
  SignException,
} from '../domain/schemas.ts';
import { change, content as contentSchema, portable, recordView } from '../domain/schemas.ts';
import { taskLine, tasks } from '../domain/markdown.ts';
import { memberIds } from '../domain/review.ts';
import type { SessionsApi, Write } from '../ports/SessionsApi.ts';
import { Refusal } from '../ports/SessionsApi.ts';
import { NetworkError } from '../../../common/errors.ts';
import { EDITOR, item as newItem, museum } from './museum.ts';

export interface Call {
  method: string;
  args: unknown[];
}

export interface Fake extends SessionsApi {
  calls: Call[];
  sessions: Map<string, Session>;
  /** The next call (or the next call to `method`) fails with `error`. */
  failNext(error: Error, method?: string): void;
  /** The next call to `method` takes effect, but its answer is lost (a network error). */
  loseNext(method: string): void;
  /** Someone else writes: the session's version moves on. */
  bump(id: string): void;
  /** The reader's private note stream, as stored. */
  notes(id: string): FeedbackEvent[];
  /** Someone else publishes a new revision with `content`. */
  republish(id: string, content: Content): void;
}

const AT = '2026-01-01T12:00:00Z';
export const PAGE = 2;
const DECIDERS = new Set(['owner', 'reviewer']);
const SIGNERS = new Set(['reviewer']);
const WRITERS = new Set(['owner', 'editor']);
/** Answers that still block signing (decisions.py OPEN_CHOICES). */
const OPEN_CHOICES: Record<string, 'open' | 'deferred'> = {
  change: 'open',
  discuss: 'open',
  defer: 'deferred',
};
const denied = () =>
  new Refusal(403, 'Session access denied', 'Ask the owner for a role that allows it.');

function invalid(detail: string): Refusal {
  return new Refusal(422, detail, 'Fix the request and send it again.');
}

function text(data: Record<string, unknown>, name: string): string {
  const value = data[name];
  return typeof value === 'string' ? value : '';
}

function patchItems(items: Item[], command: Command): Item[] {
  const { action, data } = command;
  const id = text(data, 'id');
  switch (action) {
    case 'add_item':
      return [
        ...items,
        { ...newItem(`i${String(items.length + 1)}`, text(data, 'title') || 'Untitled'), ...data },
      ];
    case 'patch_item':
      return items.map((i) => (i.id === id ? { ...i, ...data } : i));
    case 'link': {
      // Children have one parent: linking a child moves it.
      const target = text(data, 'target');
      const before = items.find((i) => i.children.includes(target));
      if (before?.id === id) throw invalid('Already linked');
      if (before?.archived) throw invalid('Restore the previous parent first');
      return items.map((i) => {
        const children = i.children.filter((c) => c !== target);
        return { ...i, children: i.id === id ? [...children, target] : children };
      });
    }
    case 'archive_item':
    case 'restore_item':
      return items.map((i) => (i.id === id ? { ...i, archived: action === 'archive_item' } : i));
    case 'toggle_task': {
      const index = typeof data['index'] === 'number' ? data['index'] : -1;
      return items.map((i) => {
        if (i.id !== id) return i;
        const offset = tasks(i.body)[index];
        if (offset === undefined) throw invalid('Unknown task index');
        if (typeof data['line'] === 'string' && data['line'] !== taskLine(i.body, index)) {
          throw invalid('Task line does not match: refresh and toggle again');
        }
        const mark = i.body[offset] === ' ' ? 'x' : ' ';
        return { ...i, body: i.body.slice(0, offset) + mark + i.body.slice(offset + 1) };
      });
    }
    case 'discuss':
      return items.map((i) =>
        i.id === id
          ? {
              ...i,
              discussion: [
                ...i.discussion,
                // Written on the draft: the server records no revision for it.
                {
                  actor: EDITOR,
                  at: AT,
                  text: text(data, 'text'),
                  revision: null,
                  imported: false,
                },
              ],
            }
          : i,
      );
    default:
      throw invalid(`Unknown action ${action}`);
  }
}

const SIZES = new Set(['XS', 'S', 'M', 'L', 'XL', 'XXL']);
const LINK_LIMIT = 10;

/** One item's quality row, by the server's criteria (domain/backlog.py `criteria`, `score`). */
function quality(item: Item, items: Item[]): Session['report']['items'][string] {
  const filled = (v: string) => v.trim() !== '';
  const some = (v: string[]) => v.some(filled);
  const files =
    item.file_count !== null &&
    (item.file_count >= LINK_LIMIT ||
      (new Set(item.files).size === item.file_count &&
        item.files.length === item.file_count &&
        item.files.every((f) => f.startsWith('https://'))));
  const archived = items.filter((i) => item.blockers.includes(i.id) && i.archived);
  const checks: [string, boolean][] = [
    ['destination', filled(item.repository)],
    ['labels', some(item.labels)],
    ['owner', filled(item.owner)],
    ['milestone', filled(item.milestone)],
    ['status', filled(item.status)],
    ['scope', filled(item.scope)],
    ['acceptance', some(item.acceptance)],
    ['proof', some(item.proof)],
    ['dependencies', archived.length === 0],
    ['changes', item.changes.length > 0 && files],
    ['size', SIZES.has(item.size)],
    ['tokens', Boolean(item.tokens)],
    ['minutes', Boolean(item.minutes)],
  ];
  const missing = checks.filter(([, ok]) => !ok).map(([name]) => name);
  return {
    score: Math.floor((100 * (checks.length - missing.length)) / checks.length),
    criteria: checks.map(([name, pass], i) => ({
      id: `C${String(i + 1)}`,
      name,
      pass,
      evidence: '',
    })),
    missing,
    parent: items.find((i) => i.children.includes(item.id))?.id ?? null,
    totals: { items: 1, minutes: item.minutes ?? 0, tokens: item.tokens ?? 0 },
  };
}

interface Store {
  /** Each seeded item as given, so its seeded report row stands until the item changes. */
  seeded: Map<string, string>;
  /** A fixture's impacts (with their exact changes), kept while their answer stands. */
  impacts: Map<string, Impact>;
  revisions: Content[];
  shared: FeedbackEvent[];
  mine: FeedbackEvent[];
  history: HistoryPage['events'];
  /** Exceptions each signature approved, by revision. */
  exceptions: Map<number, (SignException & { approved_by: Session['actor'] })[]>;
}

/** The record `id`'s fields in `content`, for comparing revisions. */
/** Fields that change without changing what an answer was about (decisions.py VOLATILE). */
const VOLATILE = new Set(['created_at', 'updated_at', 'discussion', 'provided']);

/**
 * The answered record's own changed fields, before and after, as the server's `compare` gives
 * them for the record itself (the server also compares what the record cites).
 */
/** The server's cap on the changes listed per impact (MAX_IMPACT_CHANGES). */
export const MAX_IMPACT_CHANGES = 50;

/** An impact's changes as the server lists them: the first 50, and a count of the rest. */
export function capped(changes: Change[]): Pick<Impact, 'changes' | 'changes_omitted'> {
  return {
    changes: changes.slice(0, MAX_IMPACT_CHANGES),
    changes_omitted: Math.max(changes.length - MAX_IMPACT_CHANGES, 0),
  };
}

function changesOf(id: string, before: Content, after: Content): Change[] {
  const find = (c: Content) =>
    [...c.cards, ...c.items, ...c.references].find((r) => r.id === id) ?? {};
  const a: Record<string, unknown> = find(before);
  const b: Record<string, unknown> = find(after);
  return [...new Set([...Object.keys(a), ...Object.keys(b)])]
    .filter((k) => !VOLATILE.has(k) && JSON.stringify(a[k]) !== JSON.stringify(b[k]))
    .sort()
    .map((field) =>
      change.parse({
        record: id,
        field,
        before: a[field] ?? null,
        after: b[field] ?? null,
        reason: `The question's ${field} changed, so the earlier answer may no longer fit.`,
      }),
    );
}

export function fakeSessionsApi(...seed: Session[]): Fake {
  const sessions = new Map((seed.length ? seed : [museum()]).map((s) => [s.id, s]));
  const stores = new Map<string, Store>();
  const calls: Call[] = [];
  const retries = new Map<string, { input: string; result: Session }>();
  const failures: { error: Error; method: string | undefined }[] = [];
  const lost = new Set<string>();

  function store(id: string): Store {
    const existing = stores.get(id);
    if (existing) return existing;
    const s = get(id);
    const made: Store = {
      seeded: new Map(s.content.items.map((i) => [i.id, JSON.stringify(i)])),
      impacts: new Map(s.feedback.impacts.map((i) => [i.item_id, i])),
      revisions: Array.from({ length: s.revision }, () => s.content),
      shared: s.feedback.events.filter((e) => !e.private),
      mine: s.feedback.events.filter((e) => e.private),
      history: [],
      exceptions: new Map(),
    };
    stores.set(id, made);
    return made;
  }

  function enter(method: string, ...args: unknown[]): void {
    calls.push({ method, args });
    const index = failures.findIndex((f) => f.method === undefined || f.method === method);
    const failure = failures[index];
    if (failure) {
      failures.splice(index, 1);
      throw failure.error;
    }
  }

  function get(id: string): Session {
    const found = sessions.get(id);
    if (!found) throw new Refusal(404, `No session ${id}`, 'Open the session list.');
    return found;
  }

  function published(s: Session, number: number): Content {
    if (number < 1) throw invalid('revision must be 1 or more');
    const content = store(s.id).revisions[number - 1];
    if (!content) {
      throw new Refusal(
        404,
        `Unknown revision ${String(number)}: publish the session first, or pick a published revision.`,
        'Pick a published revision.',
      );
    }
    return content;
  }

  /** Each decision's status at the latest revision, as the server derives it. */
  function impacts(s: Session): Impact[] {
    const kept = store(s.id);
    const latest = kept.revisions.at(-1);
    if (!latest) return [];
    const answers = new Map<string, FeedbackEvent>();
    for (const e of kept.shared) if (e.choice && !e.imported) answers.set(e.item_id, e);
    const questions = latest.cards.filter((c) => c.kind === 'question').map((c) => c.id);
    questions.push(...latest.items.filter((i) => answers.has(i.id)).map((i) => i.id));
    const seeded = kept.impacts;
    return questions.map((id): Impact => {
      const answer = answers.get(id);
      if (!answer)
        return {
          item_id: id,
          status: 'unanswered',
          choice: null,
          baseline: null,
          changes: [],
          changes_omitted: 0,
        };
      const prior = seeded.get(id);
      if (prior?.baseline === answer.revision && prior.choice === answer.choice) return prior;
      const baseline = kept.revisions[answer.revision - 1];
      const changes = baseline === undefined ? [] : changesOf(id, baseline, latest);
      return {
        item_id: id,
        status: changes.length ? 'needs_review' : 'current',
        choice: answer.choice,
        baseline: answer.revision,
        ...capped(changes),
      };
    });
  }

  function blockers(s: Session): Readiness['blockers'] {
    const found: Readiness['blockers'] = [];
    for (const i of impacts(s)) {
      if (i.status === 'retired') continue;
      if (i.status !== 'current') {
        found.push({
          item_id: i.item_id,
          kind: 'decision',
          reason: `${i.item_id} needs a decision.`,
        });
      } else if (i.choice && i.choice in OPEN_CHOICES) {
        const kind = OPEN_CHOICES[i.choice] ?? 'open';
        found.push({ item_id: i.item_id, kind, reason: `${i.item_id} is marked ${i.choice}.` });
      }
    }
    const archived = new Set(s.content.items.filter((i) => i.archived).map((i) => i.id));
    for (const [id, row] of Object.entries(s.report.items)) {
      if (archived.has(id) || row.score === 100) continue;
      const reason = `${id} is missing quality evidence: ${row.missing.join(', ')}.`;
      found.push({ item_id: id, kind: 'quality', reason });
    }
    return found;
  }

  /** The view as the server would send it after a write. */
  function view(given: Session): Session {
    const kept = store(given.id);
    const rows = { ...given.report.items };
    for (const item of given.content.items) {
      if (!(item.id in rows) || kept.seeded.get(item.id) !== JSON.stringify(item)) {
        rows[item.id] = quality(item, given.content.items);
      }
      // As the server, which builds the report on every write: a move changes the parents'
      // children, not the moved item, so its row's parent follows the links.
      const row = rows[item.id];
      const parent = given.content.items.find((i) => i.children.includes(item.id))?.id ?? null;
      if (row && row.parent !== parent) rows[item.id] = { ...row, parent };
    }
    const s = { ...given, report: { ...given.report, items: rows } };
    const revision = kept.revisions.length;
    const events = [...kept.shared, ...kept.mine];
    if (!revision) {
      return { ...s, revision, feedback: { ...s.feedback, events, impacts: [], blockers: [] } };
    }
    const reasons = blockers(s).map((b) => b.reason);
    return {
      ...s,
      revision,
      feedback: { ...s.feedback, events, impacts: impacts(s), blockers: reasons },
    };
  }

  function write(
    id: string,
    w: Write,
    input: unknown,
    apply: (s: Session) => Session,
    action: string,
  ): Session {
    // As the server's fingerprint: the version the write was based on, and its input.
    const key = JSON.stringify([w.version, input]);
    const earlier = retries.get(w.retry_key);
    if (earlier) {
      if (earlier.input === key) return earlier.result;
      throw new Refusal(409, 'Retry key reused with other input', 'Start a new attempt.');
    }
    const current = get(id);
    if (current.version !== w.version) {
      // As the server's StaleVersionError.
      throw new Refusal(
        409,
        'Version conflict: your change was kept for recovery. Refresh and re-apply it.',
        'Refresh, then re-apply your change under the same retry key.',
      );
    }
    const result = view({ ...apply(current), version: current.version + 1 });
    sessions.set(id, result);
    retries.set(w.retry_key, { input: key, result });
    store(id).history.push({
      actor: current.actor,
      at: AT,
      action,
      version: result.version,
      changed: {},
      // The fake keeps no membership or title changes of its own to report.
      session_changed: {},
      imported: false,
    });
    return result;
  }

  function lifecycle(s: Session, command: Command): Session {
    const kept = store(s.id);
    if (!WRITERS.has(s.role)) throw denied();
    if (
      (command.action === 'archive' ||
        command.action === 'reopen' ||
        command.action === 'member') &&
      s.role !== 'owner'
    ) {
      throw denied();
    }
    switch (command.action) {
      case 'publish':
        if (s.state !== 'draft') throw invalid('Invalid transition');
        kept.revisions.push(s.content);
        kept.impacts.clear();
        return { ...s, state: 'published' };
      case 'revise':
        if (s.state !== 'published') throw invalid('Invalid transition');
        return { ...s, state: 'draft' };
      case 'reopen':
        if (s.state !== 'archived') throw invalid('Invalid transition');
        return { ...s, state: 'draft' };
      case 'archive':
        return { ...s, state: 'archived' };
      default: {
        const state = s.state === 'published' ? 'draft' : s.state;
        if (command.action === 'replace') {
          const replaced = contentSchema.parse(command.data);
          return {
            ...s,
            state,
            title: replaced.title,
            content: { ...replaced, items: s.content.items },
          };
        }
        if (command.action === 'member') return s;
        return {
          ...s,
          state,
          content: { ...s.content, items: patchItems(s.content.items, command) },
        };
      }
    }
  }

  function respond(s: Session, input: FeedbackInput): Session {
    const kept = store(s.id);
    if (!WRITERS.has(s.role) && s.role !== 'reviewer') {
      throw new Refusal(403, 'Readers cannot respond', 'Ask the owner for the reviewer role.');
    }
    const latest = kept.revisions.length;
    if (input.choice && s.feedback.signatures.some((g) => g.revision === input.revision)) {
      throw new Refusal(
        409,
        `Revision ${String(input.revision)} is signed, so its decisions are final.`,
        'Revise and publish a new revision to change a decision; comments are still open.',
      );
    }
    if (s.state !== 'published' || input.revision !== latest) {
      throw new Refusal(
        409,
        `Revision ${String(input.revision)} is not open for feedback: the session is ${s.state} at revision ${String(latest)}.`,
        'Refresh and respond to the latest revision.',
      );
    }
    const base = {
      at: AT,
      actor: s.actor,
      item_id: input.item_id,
      revision: input.revision,
      choice: null,
      comment: null,
      comment_id: null,
      anchor: null,
      anchor_status: null,
      private: false,
      imported: false,
    };
    function append(event: Omit<FeedbackEvent, 'id' | 'seq'>): void {
      const stream = event.private ? kept.mine : kept.shared;
      const seq = stream.length + 1;
      const id = `${event.private ? 'P' : 'F'}${String(seq)}`;
      stream.push({
        ...event,
        id,
        seq,
        comment_id: event.comment_id ?? (event.comment ? id : null),
      });
    }
    if (input.action === 'add') {
      if (input.comment_id) throw invalid('A new comment takes no comment_id');
      if (!input.choice && !input.comment) throw invalid('Send a choice, a comment, or both.');
      if ((input.anchor || input.private) && !input.comment) {
        throw invalid('An anchor or private visibility needs comment text.');
      }
      if (input.choice) {
        if (s.actor.kind !== 'human' || !DECIDERS.has(s.role)) {
          throw new Refusal(
            403,
            'Only a human owner or reviewer records a decision',
            'Comment instead.',
          );
        }
        const content = kept.revisions[latest - 1];
        const decidable = [
          ...(content?.cards.filter((c) => c.kind === 'question') ?? []),
          ...(content?.items ?? []),
        ].some((r) => r.id === input.item_id);
        if (!decidable) throw invalid('Decide on a question or a backlog item');
        append({ ...base, action: 'add', choice: input.choice });
      }
      if (input.comment) {
        append({
          ...base,
          action: 'add',
          comment: input.comment,
          anchor: input.anchor ?? null,
          anchor_status: input.anchor ? 'exact' : null,
          private: input.private ?? false,
        });
      }
      return s;
    }
    if (!input.comment_id || input.choice || input.anchor || input.private !== undefined) {
      throw invalid('Edit, archive and share take the original comment_id only');
    }
    if ((input.action === 'edit') !== Boolean(input.comment)) {
      throw invalid('An edit needs the replacement text; archive and share take none.');
    }
    const thread = [...kept.shared, ...kept.mine].filter((e) => e.comment_id === input.comment_id);
    const previous = thread.at(-1);
    if (!previous || previous.imported) throw new Refusal(404, 'Unknown comment', 'Reload.');
    if (previous.action === 'archive') throw invalid('The comment is archived.');
    if (previous.action === 'share') {
      throw invalid('This note was shared: edit the shared copy instead.');
    }
    if (input.action === 'share') {
      if (!previous.private) throw invalid('Only a private note can be shared');
      // Shared copy, then a private mark that freezes the note.
      const text = previous.comment;
      append({
        ...base,
        revision: previous.revision,
        action: 'add',
        comment: text,
        anchor: previous.anchor,
      });
      append({ ...previous, action: 'share', comment: null });
      return s;
    }
    append({
      ...previous,
      action: input.action,
      comment: input.comment ?? null,
      comment_id: previous.comment_id,
    });
    return s;
  }

  return {
    calls,
    sessions,
    failNext(error, method) {
      failures.push({ error, method });
    },
    loseNext(method) {
      lost.add(method);
    },
    notes(id) {
      return [...store(id).mine];
    },
    bump(id) {
      const s = get(id);
      sessions.set(id, { ...s, version: s.version + 1 });
    },
    republish(id, content) {
      const s = get(id);
      store(id).revisions.push(content);
      store(id).impacts.clear();
      sessions.set(id, view({ ...s, content, state: 'published', version: s.version + 1 }));
    },
    list(cursor) {
      return attempt('list', [cursor], () => {
        const all = [...sessions.values()].map(({ id, title, version, state }) => ({
          id,
          title,
          version,
          state,
        }));
        return {
          sessions: all.slice(cursor, cursor + PAGE),
          next_cursor: cursor + PAGE < all.length ? cursor + PAGE : null,
        };
      });
    },
    create(content, retryKey) {
      return attempt('create', [content, retryKey], () => {
        const earlier = retries.get(retryKey);
        if (earlier) return earlier.result;
        const created = museum({
          id: `S${String(sessions.size + 1)}`,
          title: content.title,
          state: 'draft',
          version: 1,
          role: 'owner',
          revision: 0,
          content: contentSchema.parse(content),
          report: {
            items: {},
            totals: { items: 0, minutes: 0, tokens: 0 },
            milestones: {},
            diagnostics: [],
          },
        });
        sessions.set(created.id, created);
        const result = view(created);
        sessions.set(created.id, result);
        retries.set(retryKey, { input: JSON.stringify(content), result });
        return result;
      });
    },
    read(id) {
      return attempt('read', [id], () => get(id));
    },
    change(id, w, command) {
      return attempt('change', [id, w, command], () =>
        write(id, w, command, (s) => lifecycle(s, command), command.action),
      );
    },
    feedback(id, w, input) {
      return attempt('feedback', [id, w, input], () => {
        const kept = store(id);
        const note =
          input.action === 'add'
            ? // As the server: a decision with a private comment is a version-checked write.
              input.private === true && !input.choice
            : input.action !== 'share' && kept.mine.some((e) => e.comment_id === input.comment_id);
        if (!note) return write(id, w, input, (s) => respond(s, input), 'feedback');
        // A write that changes only your notes: checked against notes_seq (how many events your
        // note stream had when you read it), never the version; no version bump, no history.
        // As the server: a retry is answered before anything else is checked, and notes_seq is
        // not part of its fingerprint. A note-only write stores no snapshot, so its replay is
        // the session as it is now.
        const key = JSON.stringify([w.version, { ...input, notes_seq: undefined }]);
        const earlier = retries.get(w.retry_key);
        if (earlier) {
          if (earlier.input === key) return view(get(id));
          throw new Refusal(409, 'Retry key reused with other input', 'Start a new attempt.');
        }
        if (input.notes_seq === undefined && input.action !== 'add') {
          throw invalid(
            'Editing or archiving a private note needs notes_seq: how many note events you read',
          );
        }
        if (input.notes_seq !== undefined && input.notes_seq !== kept.mine.length) {
          throw new Refusal(
            409,
            'Your private notes changed: refresh and try again',
            'Reload, then try again.',
          );
        }
        const result = view(respond(get(id), input));
        sessions.set(id, result);
        retries.set(w.retry_key, { input: key, result });
        return result;
      });
    },
    sign(id, w, revision, exceptions: SignException[]) {
      return attempt('sign', [id, w, revision, exceptions], () =>
        write(
          id,
          w,
          { revision, exceptions },
          (s) => {
            if (s.actor.kind !== 'human' || !SIGNERS.has(s.role)) {
              throw new Refusal(
                403,
                'Only a human reviewer can sign.',
                'Ask the owner for the reviewer role.',
              );
            }
            for (const e of exceptions) {
              if (!memberIds(s).includes(e.owner))
                throw invalid(`Exception owner ${e.owner} is not a member of this session.`);
            }
            if (s.state !== 'published' || revision !== s.revision) {
              throw new Refusal(
                409,
                'Only the latest published revision can be signed',
                'Refresh.',
              );
            }
            if (
              s.feedback.signatures.some(
                (g) => g.revision === revision && g.actor.id === s.actor.id,
              )
            ) {
              throw new Refusal(
                409,
                `You already signed revision ${String(revision)}.`,
                'Publish a new revision.',
              );
            }
            const found = blockers(s);
            const blocking = new Set(found.map((b) => b.item_id));
            const named = exceptions.map((e) => e.item_id);
            if (new Set(named).size !== named.length || named.some((n) => !blocking.has(n))) {
              throw invalid('Name each exception once, and only for an item that blocks sign-off.');
            }
            const remaining = found.filter((b) => !named.includes(b.item_id));
            if (remaining.length) {
              throw invalid(`Not ready to sign: ${remaining.map((b) => b.reason).join('; ')}`);
            }
            const kept = store(s.id);
            kept.exceptions.set(revision, [
              ...(kept.exceptions.get(revision) ?? []),
              ...exceptions.map((e) => ({ ...e, approved_by: s.actor })),
            ]);
            const signatures = [
              ...s.feedback.signatures,
              { revision, actor: s.actor, at: AT, digest: `sha256:r${String(revision)}` },
            ];
            return { ...s, feedback: { ...s.feedback, signatures } };
          },
          'sign',
        ),
      );
    },
    history(id, cursor) {
      return attempt('history', [id, cursor], () => {
        const all = store(id).history;
        const end = cursor + PAGE;
        return { events: all.slice(cursor, end), next_cursor: end < all.length ? end : null };
      });
    },
    revision(id, number) {
      return attempt('revision', [id, number], () => ({
        number,
        at: AT,
        actor: EDITOR,
        content: published(get(id), number),
        imported: false,
      }));
    },
    record(id, recordId, number) {
      return attempt('record', [id, recordId, number], () => {
        const content = published(get(id), number);
        const found = [...content.cards, ...content.items, ...content.references].find(
          (r) => r.id === recordId,
        );
        if (!found) throw new Refusal(404, `No record ${recordId}`, 'Pick another record.');
        return recordView.parse({ revision: number, record: found });
      });
    },
    impacts(id, number) {
      return attempt('impacts', [id, number], () => {
        const s = get(id);
        published(s, number);
        const items = s.feedback.impacts;
        const counts: Record<string, number> = {};
        for (const i of items) counts[i.status] = (counts[i.status] ?? 0) + 1;
        return { revision: number, items, counts, document_changes: [] };
      });
    },
    readiness(id, number) {
      return attempt('readiness', [id, number], () => {
        const s = get(id);
        published(s, number);
        // A read view: earlier signers' exceptions are applied, and listed.
        const recorded = store(id).exceptions.get(number) ?? [];
        const all = blockers(s);
        const covered = new Set(recorded.map((e) => e.item_id));
        const found = all.filter((b) => !covered.has(b.item_id));
        const of = (kinds: string[]): number => found.filter((b) => kinds.includes(b.kind)).length;
        return {
          revision: number,
          ready: found.length === 0,
          blockers: found,
          exceptions: recorded,
          counts: {
            open: of(['open', 'decision', 'link', 'quality']),
            deferred: of(['deferred']),
            changed: s.feedback.impacts.filter((i) => i.status === 'needs_review').length,
            excepted: all.filter((b) => covered.has(b.item_id)).length,
          },
          signed: s.feedback.signatures.some((g) => g.revision === number),
        };
      });
    },
    exportRevision(id, format, number) {
      return attempt('exportRevision', [id, format, number], () => {
        const s = get(id);
        published(s, number);
        const mediaType = format === 'html' ? 'text/html' : 'application/json';
        return {
          blob: new Blob([format === 'html' ? `<h1>${s.title}</h1>` : JSON.stringify(s)], {
            type: mediaType,
          }),
          mediaType,
          filename: `${id}-r${String(number)}.${format}`,
        };
      });
    },
    exportPackage(id) {
      return attempt('exportPackage', [id], () => {
        const s = get(id);
        if (s.role !== 'owner') throw denied();
        // As the server's: content, state and the shared feedback; never anyone's private notes.
        return JSON.stringify({
          format: 'review-sessions/workspace',
          schema_version: 3,
          id: s.id,
          version: s.version,
          state: s.state,
          title: s.title,
          content: s.content,
          revisions: store(id).revisions.map((_, i) => ({ number: i + 1 })),
          feedback: { events: s.feedback.events.filter((e) => !e.private) },
        });
      });
    },
    importPackage(text, retryKey) {
      return attempt('importPackage', [text, retryKey], () => {
        const pack = portable.parse(JSON.parse(text));
        if (pack['schema_version'] !== 3) {
          throw invalid('Unsupported package: export it again from a current server.');
        }
        const id = typeof pack['id'] === 'string' ? pack['id'] : `S${String(sessions.size + 1)}`;
        if (sessions.has(id))
          throw new Refusal(
            409,
            'Session ID collision',
            'A session with this ID already exists: read it.',
          );
        const parsed = contentSchema.safeParse(pack['content']);
        if (!parsed.success) throw invalid('Invalid package content');
        const state = typeof pack['state'] === 'string' ? pack['state'] : 'draft';
        const revisions = Array.isArray(pack['revisions']) ? pack['revisions'].length : 0;
        const version = typeof pack['version'] === 'number' ? pack['version'] + 1 : 1;
        // The importer owns the copy; it keeps the package's ID, state and revisions.
        const actor = sessions.values().next().value?.actor ?? EDITOR;
        const created = museum({
          id,
          title: parsed.data.title,
          state,
          version,
          revision: revisions,
          role: 'owner',
          actor,
          members: { [actor.id]: 'owner' },
          content: parsed.data,
          feedback: { events: [], impacts: [], signatures: [], blockers: [] },
        });
        sessions.set(created.id, created);
        return created;
      });
    },
  };

  function attempt<T>(method: string, args: unknown[], run: () => T): Promise<T> {
    try {
      enter(method, ...args);
      const result = run();
      if (lost.delete(method)) throw new NetworkError(method, new Error('answer lost'));
      return Promise.resolve(result);
    } catch (error) {
      return Promise.reject(error instanceof Error ? error : new Error(String(error)));
    }
  }
}
