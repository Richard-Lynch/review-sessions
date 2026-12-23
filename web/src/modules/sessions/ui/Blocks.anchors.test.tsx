// One definition of visible text: what Blocks renders (its element's textContent) is exactly
// visibleText(source).text, for every block kind, and a selection of a character that also occurs
// in that block's hidden syntax maps to the visible one.
import { render } from '@testing-library/react';
import { expect, test } from 'vitest';

import { selectionRange } from '../domain/anchors.ts';
import { visibleText } from '../domain/markdown.ts';
import { Blocks } from './Blocks.tsx';

/** [kind, source, the character a reader selects, the source offset of the one they see]. */
const cases: [string, string, string, number][] = [
  ['table', '| A |\n| --- |\n| - |', '-', '| A |\n| --- |\n| '.length],
  ['list', '- a - b', '-', '- a '.length],
  ['ordered list', '1. one 1', '1', '1. one '.length],
  ['tasks', '- [x] x marks', 'x', '- [x] '.length],
  ['heading', '## a # b', '#', '## a '.length],
  ['fence', '```\n``x\n```', '`', '```\n'.length],
  ['safe link', '[a](https://example.org) (a)', '(', '[a](https://example.org) '.length],
  ['unsafe link', '[a](notes.md) notes', 'n', '[a]('.length],
  ['wrapped paragraph', 'first\nsecond', 's', 'fir'.length],
  // The renderer has no quote or emphasis blocks: their marks are shown, so they map as text.
  ['quote', '> said > done', '>', 0],
  ['emphasis', 'an *em* word', '*', 'an '.length],
  ['CRLF', '- a\r\n- b', 'b', '- a\r\n- '.length],
];

test.each(cases)(
  '%s: the rendered text is visibleText, and a selection maps to what is seen',
  (_, source, char, expected) => {
    const { container } = render(<Blocks source={source} />);
    const rendered = container.textContent;
    expect(rendered).toBe(visibleText(source).text);
    const at = rendered.indexOf(char);
    expect(at).toBeGreaterThanOrEqual(0);
    expect(selectionRange(source, rendered, at, at + 1)).toEqual([expected, expected + 1]);
    expect(source.charAt(expected)).toBe(char);
  },
);

test('every block kind the parser makes is covered above', () => {
  const kinds = new Set(cases.flatMap(([, source]) => blockKinds(source)));
  expect([...kinds].sort()).toEqual(['code', 'heading', 'list', 'paragraph', 'table', 'tasks']);
});

function blockKinds(source: string): string[] {
  const { container } = render(<Blocks source={source} />);
  const tags: Record<string, string> = { TABLE: 'table', PRE: 'code', P: 'paragraph' };
  return [...container.querySelectorAll('.blocks > *')].map((el) => {
    if (el.matches('ul.tasks')) return 'tasks';
    if (el.matches('ul')) return 'list';
    if (/^H[4-6]$/.test(el.tagName)) return 'heading';
    if (el.querySelector('table')) return 'table';
    return tags[el.tagName] ?? el.tagName;
  });
}
