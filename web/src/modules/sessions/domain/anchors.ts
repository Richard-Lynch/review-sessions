// Anchors count Unicode scalar values (code points), end-exclusive, as the server and Python do.
// The browser counts UTF-16 code units, so every offset taken from the DOM is converted here.
import { visibleText } from './markdown.ts';
import type { Anchor } from './schemas.ts';

/** The code point offset of UTF-16 index `index` in `text` (a split surrogate pair counts once). */
export function toCodePoints(text: string, index: number): number {
  return Array.from(text.slice(0, index)).length;
}

/** The UTF-16 index of code point offset `offset` in `text`. */
export function toUtf16(text: string, offset: number): number {
  return Array.from(text).slice(0, offset).join('').length;
}

/** An anchor over `text`'s UTF-16 range [start, end), or undefined for an empty range. */
export function anchorFor(
  field: string,
  text: string,
  start: number,
  end: number,
): Anchor | undefined {
  const [from, to] = start <= end ? [start, end] : [end, start];
  const quote = text.slice(from, to);
  if (!quote.trim()) return undefined;
  return { field, start: toCodePoints(text, from), end: toCodePoints(text, to), quote };
}

/** The text an anchor covers in `text`. */
export function quoteAt(text: string, anchor: Anchor): string {
  return Array.from(text).slice(anchor.start, anchor.end).join('');
}

/** Whether `anchor` still covers its own quote in `text` (the server's `anchor_status: exact`). */
export function isExact(text: string, anchor: Anchor): boolean {
  return quoteAt(text, anchor) === anchor.quote;
}

/**
 * The source range [start, end) (UTF-16) a reader selected as the rendered range [start, end) of
 * `rendered` (the element's text, as the preview of `source` shows it). Each rendered unit knows
 * the source unit it came from (visibleText, built with the blocks), so a selection across a
 * wrapped line or two blocks maps too. Undefined if nothing selected came from the source, or if
 * `rendered` is not the preview of `source`.
 */
export function selectionRange(
  source: string,
  rendered: string,
  start: number,
  end: number,
): [number, number] | undefined {
  const shown = visibleText(source);
  if (shown.text !== rendered || shown.map.length !== shown.text.length) return undefined;
  return mapped(shown.map, start, end);
}

/** The source range of the first place a typed `quote` shows in the preview of `source`. */
export function typedRange(source: string, quote: string): [number, number] | undefined {
  if (!quote) return undefined;
  const shown = visibleText(source);
  const at = shown.text.indexOf(quote);
  return at === -1 ? undefined : mapped(shown.map, at, at + quote.length);
}

function mapped(map: number[], start: number, end: number): [number, number] | undefined {
  let a = start;
  let b = end - 1;
  while (a <= b && (map[a] ?? -1) < 0) a += 1;
  while (b >= a && (map[b] ?? -1) < 0) b -= 1;
  const from = map[a];
  const to = map[b];
  return from === undefined || to === undefined || a > b ? undefined : [from, to + 1];
}
