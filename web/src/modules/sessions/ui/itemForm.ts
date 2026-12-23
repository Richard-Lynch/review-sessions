// The item editor's fields, and which of them a submitted form changed.
import type { Item } from '../domain/schemas.ts';

export const FIELDS = [
  ['key', 'Display key'],
  ['kind', 'Kind'],
  ['title', 'Title'],
  ['owner', 'Owner'],
  ['repository', 'Repository'],
  ['milestone', 'Milestone'],
  ['status', 'Status'],
  ['size', 'Size'],
] as const;
/**
 * Fields with a fixed set of values, as the server's item model has them (models.py `Item`: `kind`
 * a Literal; `size` scored only within backlog.py `SIZES`). A new item's kind is the server's
 * default unless changed, so an untouched form sends none.
 */
export const CHOICES = {
  kind: ['epic', 'issue', 'task', 'custom'],
  size: ['', 'XS', 'S', 'M', 'L', 'XL', 'XXL'],
} as const;
const DEFAULTS: Partial<Record<string, string>> = { kind: 'issue' };

/** Free text that may span lines: a textarea, sent as typed. */
export const TEXTS = [['scope', 'Scope']] as const;
export const NUMBERS = [
  ['tokens', 'Agent tokens'],
  ['minutes', 'Active minutes'],
  ['file_count', 'Files changed (count)'],
] as const;
export const LINES = [
  ['acceptance', 'Acceptance criteria'],
  ['changes', 'Expected changes'],
  ['proof', 'Completion proof'],
  ['files', 'Changed files (one https:// link per line)'],
] as const;
export const LISTS = [
  ['labels', 'Labels'],
  ['blockers', 'Blocked by (item IDs)'],
] as const;

function value(form: FormData, name: string): string {
  const v = form.get(name);
  return typeof v === 'string' ? v : '';
}

/**
 * A stored value as its control gives it back (checked in Chromium): a textarea turns "\r\n" and a
 * lone "\r" into "\n", and a single-line input drops line breaks. An untouched field is compared
 * in that form, so it never counts as edited; the server keeps the stored value as sent.
 */
const asTextarea = (text: string) => text.replace(/\r\n?/g, '\n');
const asInput = (text: string) => text.replace(/[\r\n]/g, '');

/** A list field as the editor shows it, so an untouched field compares equal as text. */
export function shown(
  item: Item | undefined,
  k: (typeof LINES)[number][0] | (typeof LISTS)[number][0],
) {
  const list = item?.[k] ?? [];
  return LINES.some(([name]) => name === k) ? list.join('\n') : list.join(', ');
}

/**
 * The fields of `form` that differ from `item` (all of them for a new item). A list field is
 * parsed only when its text was edited, so an untouched one is never re-split (a label holding a
 * comma, an entry holding a line break) or sent.
 */
export function changedFields(form: FormData, item: Item | undefined, body: string) {
  const data: Record<string, unknown> = {};
  for (const [k] of FIELDS) {
    const v = value(form, k);
    if (v !== asInput(item?.[k] ?? DEFAULTS[k] ?? '')) data[k] = v;
  }
  for (const [k] of TEXTS) {
    const v = value(form, k);
    if (v !== asTextarea(item?.[k] ?? '')) data[k] = v;
  }
  for (const [k] of NUMBERS) {
    const v = value(form, k).trim();
    const n = v === '' ? null : Number(v);
    if (n !== (item?.[k] ?? null)) data[k] = n;
  }
  for (const [k] of LINES) {
    const text = value(form, k);
    if (text !== asTextarea(shown(item, k))) data[k] = text.split('\n').filter((l) => l.trim());
  }
  for (const [k] of LISTS) {
    const text = value(form, k);
    if (text !== asInput(shown(item, k))) {
      data[k] = text
        .split(',')
        .map((s) => s.trim())
        .filter(Boolean);
    }
  }
  if (body !== (item?.body ?? '')) data['body'] = body;
  return data;
}
