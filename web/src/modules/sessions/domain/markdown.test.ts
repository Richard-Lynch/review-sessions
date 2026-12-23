import { expect, test } from 'vitest';

import {
  at,
  blocks,
  inlines,
  isSafeHref,
  links,
  parseBlocks,
  taskLine,
  tasks,
} from './markdown.ts';

const SOURCE = [
  '# Museum epic',
  '',
  'Guide copy for the [floor plan](https://example.org/plan) and [local](javascript:alert(1)).',
  'Second line of the paragraph.',
  '',
  '- one',
  '- two',
  '- [ ] Draft the route',
  '- [x] Check the hours',
  '',
  '| Room | Level |',
  '| --- | --- |',
  '| Gallery | 2 |',
  '',
  '```html',
  '<script>alert(1)</script>',
  '```',
  '| not a table',
].join('\n');

test('Markdown becomes typed blocks, with task indexes in source order', () => {
  expect(blocks(SOURCE)).toEqual([
    { kind: 'heading', level: 1, text: 'Museum epic' },
    {
      kind: 'paragraph',
      inlines: [
        { kind: 'text', text: 'Guide copy for the ' },
        { kind: 'link', text: 'floor plan', href: 'https://example.org/plan' },
        { kind: 'text', text: ' and ' },
        { kind: 'link', text: 'local', href: 'javascript:alert(1' },
        // The paragraph's two lines are joined before inline parsing.
        { kind: 'text', text: '). Second line of the paragraph.' },
      ],
    },
    { kind: 'list', items: [[{ kind: 'text', text: 'one' }], [{ kind: 'text', text: 'two' }]] },
    {
      kind: 'tasks',
      items: [
        { done: false, text: 'Draft the route', index: 0 },
        { done: true, text: 'Check the hours', index: 1 },
      ],
    },
    { kind: 'table', header: ['Room', 'Level'], rows: [['Gallery', '2']] },
    { kind: 'code', language: 'html', text: '<script>alert(1)</script>' },
    { kind: 'paragraph', inlines: [{ kind: 'text', text: '| not a table' }] },
  ]);
});

test('an unclosed fence runs to the end, and empty text has no blocks', () => {
  expect(blocks('```\ncode')).toEqual([{ kind: 'code', language: '', text: 'code' }]);
  expect(blocks('\n\n')).toEqual([]);
  expect(inlines('')).toEqual([{ kind: 'text', text: '' }]);
});

test('tasks lists every checkbox in order', () => {
  expect(tasks('- [ ] a\ntext\n* [X] b')).toEqual([3, 16]);
  // The server's rules: `+` and numbered tasks count, empty task text counts, fenced lines don't.
  const mixed = [
    '+ [ ] plus',
    '1. [x] one',
    '2) [ ]',
    '```',
    '- [ ] in code',
    '```',
    '  ~~~~',
    '- [ ] in tildes',
    '  ~~~',
    '- [ ] still tildes',
    '~~~~',
    '\t* [X] tab',
  ].join('\n');
  const marks = tasks(mixed).map((o) => mixed.charAt(o));
  expect(marks).toEqual([' ', 'x', ' ', 'X']);
  expect(tasks('- [ ] a\r\n- [ ] b')).toEqual([3, 12]);
});

test('only web links are followed', () => {
  expect(isSafeHref('https://example.org')).toBe(true);
  expect(isSafeHref('javascript:alert(1)')).toBe(false);
  expect(isSafeHref('data:text/html,x')).toBe(false);
});

test('blocks end cleanly at the end of the text, and a heading ends a paragraph', () => {
  expect(blocks('Intro line\n## Next\n* star item')).toEqual([
    { kind: 'paragraph', inlines: [{ kind: 'text', text: 'Intro line' }] },
    { kind: 'heading', level: 2, text: 'Next' },
    { kind: 'list', items: [[{ kind: 'text', text: 'star item' }]] },
  ]);
  expect(blocks('| a |\n|---|\n| 1 |')).toEqual([{ kind: 'table', header: ['a'], rows: [['1']] }]);
  expect(blocks('#nospace')).toEqual([
    { kind: 'paragraph', inlines: [{ kind: 'text', text: '#nospace' }] },
  ]);
});

test('at is empty past the end', () => {
  expect(at(['a'], 0)).toBe('a');
  expect(at(['a'], 3)).toBe('');
});

test('blocks numbers checkboxes on the same lines as tasks, for every separator', () => {
  for (const br of ['\n', '\r\n', '\r', '\v', '\f', '\u2028', '\x85']) {
    const source = ['- [ ] one', 'two - [ ] not a task', '- [x] three'].join(br);
    const shown = blocks(source).flatMap((b) => (b.kind === 'tasks' ? b.items : []));
    expect(shown.map((t) => t.index)).toEqual(tasks(source).map((_, i) => i));
  }
});

// The vectors shared with the server's test_backlog.py: one rule on both sides.
test('V1: only ASCII digits number a task, so a toggle hits the same task as the server', () => {
  const source = '- [ ] a\n\u0663. [ ] b\n- [ ] c';
  expect(tasks(source)).toEqual([3, 20]);
  const shown = blocks(source).flatMap((b) => (b.kind === 'tasks' ? b.items : []));
  expect(shown.map((t) => t.text)).toEqual(['a', 'c']);
});

test('V2: a fence closes only on a bare fence line, never one with trailing text', () => {
  const source = '```\n- [ ] hidden\n``` x\n- [ ] still hidden\n```  \n- [ ] shown';
  expect(tasks(source)).toEqual([source.indexOf('- [ ] shown') + 3]);
});

test('V3: lines split on "\\n" only; other separators stay inside a line', () => {
  const source = '- [ ] a\u2028- [ ] b\n- [ ] c';
  expect(tasks(source)).toEqual([3, source.indexOf('- [ ] c') + 3]);
  expect(tasks('- [ ] a\r\n- [ ] b')).toEqual([3, 12]);
  expect(tasks('- [ ] a\v- [ ] b\f- [ ] c')).toEqual([3]);
});

test('blocks and tasks agree on CRLF bodies and on separators inside a line', () => {
  for (const source of [
    'Intro line\r\n- [ ] one\r\n- [x] two',
    'Intro line\n- [ ] one \u2028 more\n- [ ] two',
    'Intro\n1. [ ] first\n\u2029tail',
  ]) {
    const shown = blocks(source).flatMap((b) => (b.kind === 'tasks' ? b.items : []));
    expect(shown.map((t) => t.index)).toEqual(tasks(source).map((_, i) => i));
  }
});

test('V4: a CRLF fence closes, and offsets count every "\\r" and "\\n"', () => {
  const source = '```\r\n- [ ] hidden\r\n```\r\n- [ ] a\r\n- [x] b\r\n';
  expect(tasks(source)).toEqual([source.indexOf('- [ ] a') + 3, source.indexOf('- [x] b') + 3]);
  const shown = blocks(source).flatMap((b) => (b.kind === 'tasks' ? b.items : []));
  expect(shown.map((t) => [t.text, t.done])).toEqual([
    ['a', false],
    ['b', true],
  ]);
});

test('taskLine gives the whole line a toggle names, keeping a trailing "\\r"', () => {
  const source = '```\r\n- [ ] hidden\r\n```\r\n- [ ] a\r\n- [x] b\r\n';
  expect(taskLine(source, 1)).toBe('- [x] b\r');
  expect(taskLine('- [ ] only', 0)).toBe('- [ ] only');
  expect(taskLine(source, 2)).toBeUndefined();
});

test('finding links is linear: adversarial 200,000-character fields scan each character at most twice', () => {
  const n = 200_000;
  const inputs = [
    '['.repeat(n),
    '[a'.repeat(n / 2),
    '[a]('.repeat(n / 4),
    '[a](x'.repeat(n / 5),
    `[${'a'.repeat(n - 1)}`,
    `[a](${'x'.repeat(n - 4)}`,
    ']('.repeat(n / 2),
  ];
  for (const text of inputs) {
    const meter = { steps: 0 };
    expect(links(text, meter)).toEqual([]);
    expect(meter.steps).toBeLessThanOrEqual(2 * text.length);
  }
});

test('links are found as before; an address or text with "[" or a space is no link', () => {
  expect(links('See [the map](https://example.org/map) and [x](y z).')).toEqual([
    { index: 4, length: 34, text: 'the map', href: 'https://example.org/map' },
  ]);
  expect(links('[a [b](https://example.org)')).toEqual([
    { index: 3, length: 24, text: 'b', href: 'https://example.org' },
  ]);
  expect(links('[](https://example.org) [a]()')).toEqual([]);
});

test('blocks are parsed once per source string', () => {
  const source = '# Title\n\nA [link](https://example.org).\n';
  expect(blocks(source)).toBe(blocks(source));
  expect(blocks(`${source} `)).not.toBe(blocks(source));
});

test('many short fenced blocks are parsed in one pass over the lines', () => {
  // 20,000 two-line fences in a 200,000-character body: a scan from the top for each fence's
  // close would look at hundreds of millions of lines.
  const body = '```\nx\n```\n'.repeat(20_000).slice(0, 200_000);
  const meter = { steps: 0 };
  const found = parseBlocks(body, meter);
  expect(found.filter((b) => b.kind === 'code').length).toBeGreaterThan(10_000);
  const lineCount = body.split('\n').length;
  expect(meter.steps).toBeLessThanOrEqual(lineCount);
});
