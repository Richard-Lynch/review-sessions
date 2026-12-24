// The fictional museum guide review (the skills' worked example), as contract I's session view.
// For tests only.
import type { Content, FeedbackEvent, Item, Session } from '../domain/schemas.ts';

export const EDITOR = { id: 'editor', kind: 'human' };

export const ROUTE_R1 =
  'Take the stairs to level two and turn left. A map is available at the desk.';
export const ROUTE_R2 =
  'Take the lift beside the desk to level two and turn left. A map is available at the desk.';

function card(
  id: string,
  title: string,
  body: string,
  extra: Partial<Content['cards'][0]> = {},
): Content['cards'][0] {
  return {
    id,
    title,
    kind: 'question',
    body,
    recommendation: '',
    alternatives: [],
    evidence: [],
    depends_on: [],
    ...extra,
  };
}

export function item(id: string, title: string, extra: Partial<Item> = {}): Item {
  return {
    id,
    key: id.toUpperCase(),
    kind: 'issue',
    title,
    body: '',
    owner: 'editor',
    repository: 'museum/guide',
    labels: [],
    milestone: '',
    children: [],
    blockers: [],
    size: 'S',
    scope: '',
    status: '',
    file_count: null,
    files: [],
    created_at: '2026-01-01T09:00:00Z',
    updated_at: '2026-01-01T09:00:00Z',
    tokens: null,
    minutes: null,
    archived: false,
    acceptance: [],
    changes: [],
    proof: [],
    discussion: [],
    ...extra,
  };
}

export function content(route = ROUTE_R1): Content {
  return {
    title: 'Visitor guide',
    cards: [
      card('Q1', 'How should the guide direct visitors to the gallery?', route, {
        recommendation: 'Lead with walking directions and offer the map as a backup.',
        alternatives: ['Lead with the map and leave visitors to choose a route.'],
        evidence: ['E1'],
      }),
      card('Q2', 'Where should visitors check opening hours?', 'Check the entrance board.', {
        recommendation: 'Refer to the entrance board to avoid outdated times.',
        evidence: ['E2'],
        depends_on: ['Q1'],
      }),
    ],
    items: [],
    references: [
      {
        id: 'E1',
        title: 'Guide draft v1',
        locator: 'paragraph 1',
        excerpt: 'The map does not show the first turn.',
        version: 'v1',
      },
      {
        id: 'E2',
        title: 'Visitor policy v2',
        locator: 'hours',
        excerpt: 'The entrance board is updated daily.',
        version: 'v2',
      },
    ],
  };
}

export function event(seq: number, extra: Partial<FeedbackEvent> = {}): FeedbackEvent {
  const id = extra.id ?? `${extra.private ? 'P' : 'F'}${String(seq)}`;
  return {
    comment_id: extra.comment ? id : null,
    id,
    seq,
    at: '2026-01-01T10:00:00Z',
    actor: EDITOR,
    item_id: 'Q1',
    revision: 1,
    action: 'add',
    choice: null,
    comment: null,
    anchor: null,
    anchor_status: null,
    private: false,
    imported: false,
    ...extra,
  };
}

export function museum(extra: Partial<Session> = {}): Session {
  return {
    id: 'G1',
    title: 'Visitor guide',
    version: 3,
    state: 'published',
    members: [],
    role: 'reviewer',
    actor: EDITOR,
    content: content(),
    revision: 1,
    feedback: { events: [], impacts: [], signatures: [], blockers: [] },
    report: {
      items: {},
      totals: { items: 0, minutes: 0, tokens: 0 },
      milestones: {},
      diagnostics: [],
    },
    ...extra,
  };
}

/** Round 2: the route changed, so Q1 needs review again; the hours answer stays current. */
export function museumRound2(): Session {
  return museum({
    version: 7,
    revision: 2,
    content: content(ROUTE_R2),
    feedback: {
      events: [
        event(1, {
          choice: 'change',
          comment: 'Give directions visitors can follow without stairs.',
          anchor: { field: 'body', start: 0, end: 15, quote: 'Take the stairs' },
          anchor_status: 'stale',
        }),
        event(2, { item_id: 'Q2', choice: 'accept' }),
      ],
      impacts: [
        {
          item_id: 'Q1',
          status: 'needs_review',
          choice: 'change',
          baseline: 1,
          changes: [
            {
              record: 'Q1',
              field: 'body',
              before: ROUTE_R1,
              after: ROUTE_R2,
              reason: 'New route',
              truncated: false,
            },
          ],
          changes_omitted: 0,
        },
        {
          item_id: 'Q2',
          status: 'current',
          choice: 'accept',
          baseline: 1,
          changes: [],
          changes_omitted: 0,
        },
      ],
      signatures: [],
      blockers: ['Q1 needs review'],
    },
  });
}
