import { expect, test } from 'vitest';

import {
  anchorFor,
  isExact,
  quoteAt,
  selectionRange,
  toCodePoints,
  toUtf16,
  typedRange,
} from './anchors.ts';
import { visibleText } from './markdown.ts';

/** The source range a reader gets by selecting the Nth `quote` in the preview of `source`. */
function select(source: string, quote: string, nth = 0): [number, number] | undefined {
  const rendered = visibleText(source).text;
  let at = -1;
  for (let k = 0; k <= nth; k++) at = rendered.indexOf(quote, at + 1);
  return selectionRange(source, rendered, at, at + quote.length);
}

// "Café 🎨 map": the emoji is one code point but two UTF-16 units.
const TEXT = 'Café 🎨 map';

test('code point offsets count an astral character once', () => {
  const map = TEXT.indexOf('map'); // UTF-16 index 8
  expect(map).toBe(8);
  expect(toCodePoints(TEXT, map)).toBe(7);
  expect(toUtf16(TEXT, 7)).toBe(8);
});

test('an anchor is end-exclusive in code points and keeps its quote', () => {
  const start = TEXT.indexOf('🎨');
  const anchor = anchorFor('body', TEXT, start, TEXT.length);
  expect(anchor).toEqual({ field: 'body', start: 5, end: 10, quote: '🎨 map' });
  if (!anchor) throw new Error('no anchor');
  expect(quoteAt(TEXT, anchor)).toBe('🎨 map');
  expect(isExact(TEXT, anchor)).toBe(true);
  expect(isExact('Café map', anchor)).toBe(false);
});

test('a backwards range is normalised and a blank one is no anchor', () => {
  expect(anchorFor('body', TEXT, 4, 0)?.quote).toBe('Café');
  expect(anchorFor('body', TEXT, 4, 5)).toBeUndefined();
});

test('a selection maps to the source characters it shows, not to a nearby repeat', () => {
  // Rendered: "See guide, then the guide again." — source holds "guide" in the address too.
  const source = 'See [guide](https://example.org/guide-to-the-museum), then the guide again.';
  expect(visibleText(source).text).toBe('See guide, then the guide again.');
  const last = source.lastIndexOf('guide');
  expect(select(source, 'guide', 1)).toEqual([last, last + 5]);
  expect(select(source, 'guide')).toEqual([5, 10]);
  const listed = '## Hours\n\n- [ ] Hours on the door\n- [ ] Hours online';
  const end = listed.lastIndexOf('Hours');
  expect(select(listed, 'Hours', 2)).toEqual([end, end + 5]);
  // Not the preview of this source: nothing is guessed.
  expect(selectionRange('abc', 'xyz', 0, 1)).toBeUndefined();
});

test('checkbox, list and heading syntax is never quoted: the visible label is', () => {
  // The preview shows "x" as a checkbox's label; the "x" in "[x]" is the mark.
  expect(select('- [x] x', 'x')).toEqual([6, 7]);
  expect(typedRange('- [x] x', 'x')).toEqual([6, 7]);
  expect(typedRange('1. one\n- two', '1')).toBeUndefined();
  expect(typedRange('## Hours #2', '#')).toEqual([9, 10]);
  // Only the space the renderer adds before a task label is selected: nothing to quote.
  const rendered = visibleText('- [x] x').text;
  expect(selectionRange('- [x] x', rendered, 0, 1)).toBeUndefined();
});

test('a typed quote skips a link address and takes the first visible occurrence', () => {
  const source = '[guide](https://example.org/stairs) take the stairs';
  const stairs = source.lastIndexOf('stairs');
  expect(typedRange(source, 'stairs')).toEqual([stairs, stairs + 6]);
  expect(typedRange(source, 'guide')).toEqual([1, 6]);
  expect(typedRange(source, 'example.org')).toBeUndefined();
});

test('fence lines are hidden; the code inside them is visible', () => {
  const source = '```js\nlet a = 1;\n```\n';
  expect(typedRange(source, 'js')).toBeUndefined();
  expect(typedRange(source, 'let a')).toEqual([6, 11]);
});

test('a selection across a wrapped line or two blocks maps to the whole source range', () => {
  // The renderer joins a paragraph's lines with a space; the source has a line break there.
  const wrapped = 'Take the lift\nto level two.';
  expect(visibleText(wrapped).text).toBe('Take the lift to level two.');
  expect(select(wrapped, 'lift to')).toEqual([9, 16]);
  expect(typedRange(wrapped, 'lift to level')).toEqual([9, 22]);
  // Across two blocks: from the first block's text to the second's, syntax between included.
  const two = '# Hours\n\n- Open daily';
  const rendered = visibleText(two).text;
  expect(rendered).toBe('HoursOpen daily');
  expect(selectionRange(two, rendered, 3, 9)).toEqual([5, 15]);
  // A CRLF line break maps the same way.
  expect(typedRange('one\r\ntwo', 'one two')).toEqual([0, 8]);
});

test('an astral character in a list item keeps every later offset right', () => {
  const source = '- 🎨 art\n\nthen the desk';
  const shown = visibleText(source);
  expect(shown.map).toHaveLength(shown.text.length);
  const desk = source.indexOf('desk');
  expect(select(source, 'desk')).toEqual([desk, desk + 4]);
  const art = source.indexOf('art');
  expect(select(source, 'art')).toEqual([art, art + 3]);
});

test('a very long paragraph, list item or fence maps without overflowing the stack', () => {
  const long = 'a'.repeat(200_000);
  for (const source of [`${long} end`, `- ${long} end`, `\`\`\`\n${long} end\n\`\`\``]) {
    const end = source.indexOf(' end') + 1;
    expect(typedRange(source, 'end')).toEqual([end, end + 3]);
  }
});
