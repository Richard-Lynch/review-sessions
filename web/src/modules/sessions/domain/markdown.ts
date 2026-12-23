// Supplied Markdown as typed blocks for a safe preview: the UI renders each block as plain text
// elements, so no supplied HTML runs and no asset is fetched. Anything unrecognised stays text.

export type Inline = { kind: 'text'; text: string } | { kind: 'link'; text: string; href: string };

export type Block =
  | { kind: 'heading'; level: number; text: string }
  | { kind: 'paragraph'; inlines: Inline[] }
  | { kind: 'list'; items: Inline[][] }
  | { kind: 'tasks'; items: { done: boolean; text: string; index: number }[] }
  | { kind: 'table'; header: string[]; rows: string[][] }
  | { kind: 'code'; language: string; text: string };

// One rule shared with the server (python domain/backlog.py), so the Nth
// checkbox shown is the Nth the server toggles:
// - list numbers are ASCII digits only (`[0-9]`, never `\d`: Python's matches any Unicode digit);
// - a fence opens with 3+ backticks or tildes (an info string may follow) and closes only with the
//   same character, at least as long, and nothing but spaces or tabs after it;
// - lines split on "\n" only; each "\n" counts 1, and a trailing "\r" stays in its line.
const TASK = /^[ \t]*(?:[-*+]|[0-9]+[.)])[ \t]+\[([ xX])\]/;
const FENCE = /^[ \t]{0,3}(`{3,}|~{3,})/;
const CLOSING = /^[ \t]{0,3}(`{3,}|~{3,})[ \t]*\r?$/;
const BULLET = /^[ \t]*(?:[-*+]|[0-9]+[.)])[ \t]+(.*)$/s;

/** `source` split on "\n", each line with its width including the break. */
function lines(source: string): { line: string; width: number }[] {
  const parts = source.split('\n');
  if (parts.at(-1) === '') parts.pop();
  return parts.map((line) => ({ line, width: line.length + 1 }));
}
const HEADING = /^(#{1,6}) (.*)$/;
const ROW = /^\|(.*)\|\s*$/;
const RULE = /^\|?\s*:?-{3,}/;

/** Item `i` of a list or a match, or '' past its end (regex groups and lines alike). */
export function at(list: ArrayLike<string | undefined>, i: number): string {
  return list[i] ?? '';
}

/** One `[text](address)` link found in a string, by its UTF-16 offsets. */
export interface LinkMatch {
  index: number;
  length: number;
  text: string;
  href: string;
}

/**
 * Every `[text](address)` link in `text`, in one linear pass (fields can hold 200,000 characters,
 * and a regular expression over many unclosed "[" is quadratic). Neither the text nor the
 * address may contain "[", so each scan stops at the next one and no character is scanned more
 * than twice; the address has no whitespace. `meter`, for tests, counts the characters scanned.
 */
export function links(text: string, meter?: { steps: number }): LinkMatch[] {
  const out: LinkMatch[] = [];
  const n = text.length;
  let steps = 0;
  let i = 0;
  while (i < n) {
    if (text[i] !== '[') {
      i += 1;
      steps += 1;
      continue;
    }
    let j = i + 1;
    while (j < n && text[j] !== ']' && text[j] !== '[') {
      j += 1;
      steps += 1;
    }
    if (j >= n || text[j] === '[') {
      i = j;
      continue;
    }
    // text[j] is "]": a link needs a non-empty text and "(" right after.
    if (j === i + 1 || text[j + 1] !== '(') {
      i = j + 1;
      continue;
    }
    let k = j + 2;
    while (k < n && text[k] !== ')' && text[k] !== '[' && !/\s/.test(text.charAt(k))) {
      k += 1;
      steps += 1;
    }
    if (k < n && text[k] === ')' && k > j + 2) {
      out.push({
        index: i,
        length: k + 1 - i,
        text: text.slice(i + 1, j),
        href: text.slice(j + 2, k),
      });
      i = k + 1;
    } else {
      i = j + 1;
    }
  }
  if (meter) meter.steps += steps;
  return out;
}

export function inlines(text: string): Inline[] {
  const out: Inline[] = [];
  let last = 0;
  for (const match of links(text)) {
    if (match.index > last) out.push({ kind: 'text', text: text.slice(last, match.index) });
    out.push({ kind: 'link', text: match.text, href: match.href });
    last = match.index + match.length;
  }
  if (last < text.length || !out.length) out.push({ kind: 'text', text: text.slice(last) });
  return out;
}

const cells = (line: string) =>
  line
    .trim()
    .replace(/^\||\|$/g, '')
    .split('|')
    .map((c) => c.trim());

/** Whether `line` closes the fence `opener`: the same character, at least as many, nothing after. */
function closes(line: string, opener: string): boolean {
  const m = CLOSING.exec(line);
  return Boolean(m && at(m, 1).startsWith(opener.charAt(0)) && at(m, 1).length >= opener.length);
}

/**
 * The offset of each task checkbox's mark in `source`, skipping fenced code: the Nth is the task a
 * toggle with index N flips.
 */
export function tasks(source: string): number[] {
  const offsets: number[] = [];
  let fence = '';
  let position = 0;
  for (const { line, width } of lines(source)) {
    const opening = FENCE.exec(line);
    if (fence) {
      if (closes(line, fence)) fence = '';
    } else if (opening) {
      fence = at(opening, 1);
    } else {
      const task = TASK.exec(line);
      if (task) offsets.push(position + task[0].length - 2);
    }
    position += width;
  }
  return offsets;
}

/**
 * The whole line holding task `index` (without its "\n", with any trailing "\r"), sent with a
 * toggle so the server flips it only if its parser finds the same line (domain/backlog.py toggle).
 */
export function taskLine(source: string, index: number): string | undefined {
  const offset = tasks(source)[index];
  if (offset === undefined) return undefined;
  const start = source.lastIndexOf('\n', offset) + 1;
  const end = source.indexOf('\n', offset);
  return source.slice(start, end < 0 ? source.length : end);
}

// Blocks are re-rendered often and fields can be large: parse each source string once.
const parsed = new Map<string, Block[]>();
const PARSED_LIMIT = 64;

/** `source` as blocks, memoised per source string (the most recent few are kept). */
export function blocks(source: string): Block[] {
  const known = parsed.get(source);
  if (known) return known;
  const found = parseBlocks(source);
  if (parsed.size >= PARSED_LIMIT) {
    const oldest = parsed.keys().next();
    if (!oldest.done) parsed.delete(oldest.value);
  }
  parsed.set(source, found);
  return found;
}

/** The blocks of `source`, uncached. `meter`, for tests, counts the lines a fence scan looks at. */
export function parseBlocks(source: string, meter?: { steps: number }): Block[] {
  return parse(source, new Visible(false), meter);
}

/**
 * The text the preview shows for `source` (what the rendered element's `textContent` is), with
 * the source offset of each of its UTF-16 units: -1 for one the renderer adds (a task's space, the
 * brackets around an unsafe link's address). A paragraph's line break shows as a space and maps to
 * that "\n". Built by the same pass that builds the blocks, so it is one definition of what a
 * reader sees, never a second guess at the hidden syntax.
 */
export function visibleText(source: string): { text: string; map: number[] } {
  const known = shownCache.get(source);
  if (known) return known;
  const seen = new Visible(true);
  parse(source, seen);
  const found = { text: seen.text, map: seen.map };
  if (shownCache.size >= PARSED_LIMIT) {
    const oldest = shownCache.keys().next();
    if (!oldest.done) shownCache.delete(oldest.value);
  }
  shownCache.set(source, found);
  return found;
}
const shownCache = new Map<string, { text: string; map: number[] }>();

/** Collects the shown text in render order (the order Blocks.tsx renders each block's text). */
class Visible {
  text = '';
  map: number[] = [];
  /** Off when only the blocks are wanted: nothing is collected. */
  private readonly on: boolean;
  constructor(on: boolean) {
    this.on = on;
  }
  /** `text` shown, taken from `source` at `at` (or added by the renderer when `at` is -1). */
  add(text: string, at: number) {
    if (!this.on) return;
    this.text += text;
    for (let k = 0; k < text.length; k++) this.map.push(at < 0 ? -1 : at + k);
  }
  /** `text` shown, whose UTF-16 unit k came from `from[k]` (one offset per unit). */
  addMapped(text: string, from: number[]) {
    if (!this.on) return;
    if (from.length !== text.length) throw new Error('one source offset per UTF-16 unit');
    this.text += text;
    // A loop, never a spread: a long paragraph would pass too many arguments.
    for (const offset of from) this.map.push(offset);
  }
}

/** A link-aware run of `text` (whose unit k came from `from[k]`), as Blocks' Inlines shows it. */
function shownInlines(seen: Visible, text: string, from: number[]) {
  let last = 0;
  const plain = (a: number, b: number) => {
    seen.addMapped(text.slice(a, b), from.slice(a, b));
  };
  for (const m of links(text)) {
    plain(last, m.index);
    const label = m.index + 1;
    plain(label, label + m.text.length);
    if (!isSafeHref(m.href)) {
      // Shown as "label (address)": the address is source text, the brackets around it are not.
      const address = label + m.text.length + 2;
      seen.add(' (', -1);
      plain(address, address + m.href.length);
      seen.add(')', -1);
    }
    last = m.index + m.length;
  }
  plain(last, text.length);
}

/** The cells of a table row and where each starts in `line` (as cells() trims them). */
function cellsAt(line: string): { text: string; at: number }[] {
  const lead = line.length - line.trimStart().length;
  let body = line.trim();
  let start = lead;
  if (body.startsWith('|')) {
    body = body.slice(1);
    start += 1;
  }
  if (body.endsWith('|')) body = body.slice(0, -1);
  const out: { text: string; at: number }[] = [];
  let at = start;
  for (const raw of body.split('|')) {
    const pad = raw.length - raw.trimStart().length;
    out.push({ text: raw.trim(), at: at + pad });
    at += raw.length + 1;
  }
  return out;
}

function parse(source: string, seen: Visible, meter?: { steps: number }): Block[] {
  // The same line breaks as tasks(), so the Nth checkbox shown is the Nth the server toggles.
  // Rendering drops a line's trailing "\r" (offsets in tasks() still count it), so a CRLF body
  // shows the same blocks as an LF one.
  const split = lines(source);
  const rows = split.map((l) => l.line.replace(/\r$/, ''));
  const starts: number[] = [];
  for (let k = 0, at = 0; k < split.length; k++) {
    starts.push(at);
    at += split[k]?.width ?? 0;
  }
  const start = (k: number) => starts[k] ?? source.length;
  /** Rows a..b joined by `glue`, with each unit's source offset (glue maps to the "\n"). */
  const joined = (a: number, b: number, glue: string) => {
    let text = '';
    const from: number[] = [];
    for (let k = a; k < b; k++) {
      if (k > a) {
        text += glue;
        from.push(start(k) - 1);
      }
      const row = at(rows, k);
      text += row;
      for (let c = 0; c < row.length; c++) from.push(start(k) + c);
    }
    return { text, from };
  };
  const out: Block[] = [];
  let task = 0;
  for (let i = 0; i < rows.length;) {
    const line = at(rows, i);
    if (!line.trim()) {
      i += 1;
      continue;
    }
    const opening = FENCE.exec(line);
    if (opening) {
      const opener = at(opening, 1);
      // Scan forward from here, never from the top: each line is looked at once overall.
      let stop = i + 1;
      while (stop < rows.length && !closes(at(rows, stop), opener)) stop += 1;
      if (meter) meter.steps += stop - i;
      const code = joined(i + 1, Math.min(stop, rows.length), '\n');
      seen.addMapped(code.text, code.from);
      out.push({
        kind: 'code',
        language: line.trim().slice(opener.length).trim(),
        text: code.text,
      });
      i = stop + 1;
      continue;
    }
    const heading = HEADING.exec(line);
    if (heading) {
      seen.add(at(heading, 2), start(i) + at(heading, 1).length + 1);
      out.push({ kind: 'heading', level: at(heading, 1).length, text: at(heading, 2) });
      i += 1;
      continue;
    }
    if (TASK.test(line)) {
      const items: { done: boolean; text: string; index: number }[] = [];
      for (let m = TASK.exec(at(rows, i)); m; m = TASK.exec(at(rows, i))) {
        const after = at(rows, i).slice(m[0].length);
        const rest = after.trim();
        seen.add(' ', -1);
        seen.add(rest, start(i) + m[0].length + (after.length - after.trimStart().length));
        items.push({ done: m[1] !== ' ', text: rest, index: task });
        task += 1;
        i += 1;
      }
      out.push({ kind: 'tasks', items });
      continue;
    }
    if (BULLET.test(line)) {
      const items: Inline[][] = [];
      for (
        let m = BULLET.exec(at(rows, i));
        m && !TASK.test(at(rows, i));
        m = BULLET.exec(at(rows, i))
      ) {
        const content = at(m, 1);
        const offset = start(i) + at(rows, i).length - content.length;
        // One offset per UTF-16 unit (Array.from on the string would count code points).
        shownInlines(
          seen,
          content,
          Array.from({ length: content.length }, (_, c) => offset + c),
        );
        items.push(inlines(content));
        i += 1;
      }
      out.push({ kind: 'list', items });
      continue;
    }
    if (ROW.test(line) && RULE.test(at(rows, i + 1))) {
      const header = cells(line);
      for (const c of cellsAt(line)) seen.add(c.text, start(i) + c.at);
      const body: string[][] = [];
      i += 2;
      while (ROW.test(at(rows, i))) {
        body.push(cells(at(rows, i)));
        for (const c of cellsAt(at(rows, i))) seen.add(c.text, start(i) + c.at);
        i += 1;
      }
      out.push({ kind: 'table', header, rows: body });
      continue;
    }
    const para: string[] = [];
    const first = i;
    while (
      at(rows, i).trim() &&
      !/^(#{1,6} |\|)/.test(at(rows, i)) &&
      !FENCE.test(at(rows, i)) &&
      !TASK.test(at(rows, i)) &&
      !BULLET.test(at(rows, i))
    ) {
      para.push(at(rows, i));
      i += 1;
    }
    if (!para.length) {
      // A line that starts like a block but is not one (a lone `|`): keep it as text.
      para.push(line);
      i += 1;
    }
    const shown = joined(first, i, ' ');
    shownInlines(seen, shown.text, shown.from);
    out.push({ kind: 'paragraph', inlines: inlines(para.join(' ')) });
  }
  return out;
}

/** Only web links are followed; anything else (javascript:, data:, relative) stays text. */
export function isSafeHref(href: string): boolean {
  return /^https?:\/\//i.test(href);
}
