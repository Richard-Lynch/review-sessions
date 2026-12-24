// The sessions API's shapes (contract I, /api/sessions/v1), one zod schema per answer. The UI's
// types are inferred from these; nothing is cast.
import { z } from 'zod';

const strings = z.array(z.string());
const count = z.number().int().nonnegative();
/**
 * An ID the server accepts (its IDENTIFIER): 1 to 128 characters, none of them whitespace, a
 * control character, `/`, `?`, `#`, `%` or `\`.
 */
export const IDENTIFIER = /^[^\s\p{Cc}/?#%\\]{1,128}$/u;
const cursor = count.nullable();

export const actor = z.object({ id: z.string(), kind: z.string() });

/** GET /api/sessions/v1 · one row of the session index. */
export const summary = z.object({
  id: z.string(),
  title: z.string(),
  version: count,
  state: z.string(),
});
export const catalog = z.object({ sessions: z.array(summary), next_cursor: cursor });

/** A text anchor: Unicode scalar offsets into `field`'s text, end-exclusive. */
export const anchor = z
  .object({ field: z.string(), start: count, end: count, quote: z.string() })
  .refine((a) => a.start <= a.end, { error: 'anchor start after end' });

export const choice = z.enum(['accept', 'change', 'discuss', 'defer']);
export const CHOICES = choice.options;

/** One feedback event. Edits and archives are new events that point at `comment_id`. */
export const response = z.object({
  id: z.string(),
  seq: count,
  at: z.string(),
  actor,
  item_id: z.string(),
  revision: count,
  action: z.enum(['add', 'edit', 'archive', 'share']),
  choice: choice.nullable(),
  comment: z.string().nullable(),
  comment_id: z.string().nullable(),
  anchor: anchor.nullable(),
  anchor_status: z.enum(['exact', 'stale']).nullable(),
  private: z.boolean(),
  imported: z.boolean(),
});

export const change = z.object({
  record: z.string(),
  field: z.string(),
  before: z.json(),
  after: z.json(),
  reason: z.string(),
  /** A value over the server's limit is clipped; the record route has it whole. */
  truncated: z.boolean().default(false),
});

export const IMPACT_STATUSES = [
  'current',
  'needs_review',
  'unresolved_baseline',
  'retired',
  'unanswered',
] as const;

/** What a revision did to one item's earlier answer. */
export const impact = z.object({
  item_id: z.string(),
  status: z.enum(IMPACT_STATUSES),
  choice: choice.nullable(),
  baseline: count.nullable(),
  changes: z.array(change),
  /** At most 50 changes are listed, in cited order; this many more were left out (absent from
   * older servers). Read the records for the rest. */
  changes_omitted: count.default(0),
});

export const signature = z.object({
  revision: count,
  actor: z.union([actor, z.string().transform((id) => ({ id, kind: 'unknown' }))]),
  at: z.string(),
  digest: z.string(),
});

const card = z.looseObject({
  id: z.string(),
  title: z.string(),
  kind: z.enum(['question', 'section', 'checklist']).default('question'),
  body: z.string().default(''),
  recommendation: z.string().default(''),
  alternatives: strings.default([]),
  evidence: strings.default([]),
  depends_on: strings.default([]),
});

// `imported`: the entry came in a package; its actor is a name from the other server, not a
// member here. `revision`: the published revision it was posted on, null on a draft (and on
// entries written before entries carried one).
const discussion = z.object({
  actor,
  at: z.string(),
  text: z.string(),
  revision: count.nullable().default(null),
  imported: z.boolean().default(false),
});

const item = z.looseObject({
  id: z.string(),
  key: z.string().default(''),
  kind: z.enum(['epic', 'issue', 'task', 'custom']).default('issue'),
  title: z.string().default(''),
  body: z.string().default(''),
  owner: z.string().default(''),
  repository: z.string().default(''),
  labels: strings.default([]),
  milestone: z.string().default(''),
  children: strings.default([]),
  blockers: strings.default([]),
  size: z.string().default(''),
  scope: z.string().default(''),
  status: z.string().default(''),
  file_count: z.number().int().nonnegative().nullable().default(null),
  files: strings.default([]),
  created_at: z.string().default(''),
  updated_at: z.string().default(''),
  tokens: z.number().nullable().default(null),
  minutes: z.number().nullable().default(null),
  archived: z.boolean().default(false),
  acceptance: strings.default([]),
  changes: strings.default([]),
  proof: strings.default([]),
  discussion: z.array(discussion).default([]),
});

const reference = z.looseObject({
  id: z.string(),
  title: z.string(),
  locator: z.string().default(''),
  excerpt: z.string().default(''),
  version: z.string().default(''),
});

/** The session's document. Every list may be absent: a text-only proposal has just a title. */
export const content = z.looseObject({
  title: z.string(),
  cards: z.array(card).default([]),
  items: z.array(item).default([]),
  references: z.array(reference).default([]),
});

/** One quality criterion; on a failed one, `evidence` says why. */
const criterion = z.looseObject({
  id: z.string(),
  name: z.string(),
  pass: z.boolean(),
  evidence: z.string().default(''),
});

const totals = z.looseObject({
  items: count.default(0),
  minutes: count.default(0),
  tokens: count.default(0),
});

const itemReport = z.looseObject({
  score: z.number(),
  criteria: z.array(criterion),
  missing: strings.default([]),
  parent: z.string().nullable().default(null),
  totals: totals.default({ items: 0, minutes: 0, tokens: 0 }),
});

const report = z.looseObject({
  items: z.record(z.string(), itemReport).default({}),
  totals: totals.default({ items: 0, minutes: 0, tokens: 0 }),
  milestones: z.record(z.string(), totals).default({}),
  diagnostics: strings.default([]),
});

/** The full session view that every read and write answers with. */
export const session = summary.extend({
  members: z.json(),
  role: z.string(),
  actor,
  content,
  revision: count,
  feedback: z.object({
    events: z.array(response),
    impacts: z.array(impact),
    signatures: z.array(signature),
    blockers: strings,
  }),
  report,
});

/** GET …/{sid}/feedback · one page of a feedback stream. */
export const feedbackPage = z.object({ events: z.array(response), next_cursor: cursor });

/** GET …/{sid}/history · one page of the session's own history. */
// An imported session's redacted events may carry no actor or time.
export const historyPage = z.object({
  events: z.array(
    z.object({
      actor: actor.nullable(),
      at: z.string().nullable(),
      action: z.string(),
      version: count,
      changed: z.json(),
      /** What changed on the session itself: `members` ("id: role" or "id: removed"), `title`
       * (the new title), `order` (the lists reordered). Absent when nothing did. */
      session_changed: z.record(z.string(), z.array(z.string())).default({}),
      imported: z.boolean().default(false),
    }),
  ),
  next_cursor: cursor,
});

/**
 * One record of one revision, whole (a change's clipped values are complete here). `revision` is
 * null when the record was read from the live draft (no revision asked for); this client always
 * asks for one, but the server's type allows both.
 */
export const recordView = z.object({
  revision: count.nullable(),
  record: z.record(z.string(), z.json()),
});

/** GET …/{sid}/revisions/{number} · one immutable revision. */
export const revision = z.object({
  number: count,
  at: z.string(),
  actor,
  content,
  imported: z.boolean().default(false),
});

/** GET …/{sid}/impacts · the impact of one revision on earlier answers. */
export const impacts = z.object({
  revision: count,
  items: z.array(impact),
  counts: z.record(z.string(), count),
  document_changes: z.array(change),
});

/** GET …/{sid}/readiness · whether a revision can be signed. */
export const readiness = z.object({
  revision: count,
  ready: z.boolean(),
  blockers: z.array(z.object({ item_id: z.string(), kind: z.string(), reason: z.string() })),
  counts: z.object({ open: count, deferred: count, changed: count, excepted: count }),
  signed: z.boolean(),
  /** Exceptions earlier signers approved, already applied above; a new signer approves their own. */
  exceptions: z
    .array(
      z.object({
        item_id: z.string(),
        owner: z.string(),
        reason: z.string(),
        date: z.string(),
        scope: z.string(),
        approved_by: actor,
      }),
    )
    .default([]),
});

/** The body of every refusal (401, 403, 404, 409, 422). */
export const problem = z.object({ detail: z.string(), recovery: z.string() });

/** GET …/{sid}/package · a portable package is opaque JSON to the client: exported, then imported unchanged. */
export const portable = z.record(z.string(), z.json());

export type Actor = z.infer<typeof actor>;
export type Summary = z.infer<typeof summary>;
export type Catalog = z.infer<typeof catalog>;
export type Anchor = z.infer<typeof anchor>;
export type Choice = z.infer<typeof choice>;
export type FeedbackEvent = z.infer<typeof response>;
export type Change = z.infer<typeof change>;
export type Impact = z.infer<typeof impact>;
export type ImpactStatus = Impact['status'];
export type Signature = z.infer<typeof signature>;
export type Content = z.infer<typeof content>;
/** What a client sends for a new session: the service fills every default. */
export type ContentInput = z.input<typeof content>;
export type Card = z.infer<typeof card>;
export type Item = z.infer<typeof item>;
export type Reference = z.infer<typeof reference>;
export type Session = z.infer<typeof session>;
export type FeedbackPage = z.infer<typeof feedbackPage>;
export type HistoryPage = z.infer<typeof historyPage>;
export type Revision = z.infer<typeof revision>;
export type RecordView = z.infer<typeof recordView>;
export type Impacts = z.infer<typeof impacts>;
export type Readiness = z.infer<typeof readiness>;
export type Problem = z.infer<typeof problem>;
export type Portable = z.infer<typeof portable>;

/** What a reviewer sends with a choice, a comment, or both. */
export interface FeedbackInput {
  item_id: string;
  revision: number;
  action: 'add' | 'edit' | 'archive' | 'share';
  choice?: Choice;
  comment?: string;
  private?: boolean;
  anchor?: Anchor;
  comment_id?: string;
  /** How many events your private-note stream had when you read it: required to share, edit or
   * archive a private note, checked in place of the version by a write that changes only your
   * notes. */
  notes_seq?: number;
}

/** An exception recorded with a signature. */
export interface SignException {
  item_id: string;
  owner: string;
  reason: string;
  date: string;
  scope: string;
}

/** POST …/{sid}/change · one change to the session's document. */
export interface Command {
  action: string;
  data: Record<string, unknown>;
}
