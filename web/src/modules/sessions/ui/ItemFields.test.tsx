import { render, screen } from '@testing-library/react';
import { expect, test } from 'vitest';

import { item, museum } from '../test/museum.ts';
import { BacklogReport, OtherFields } from './ItemFields.tsx';

test('every other field is listed by its kind of value, and evidence names its reference', () => {
  const session = museum();
  session.content.references = [
    {
      id: 'E9',
      title: 'Floor plan',
      locator: 'plan.pdf',
      excerpt: 'Room 3 is east.',
      version: 'v2',
    },
    { id: 'E8', title: 'Rota', locator: '', excerpt: '', version: '' },
  ];
  const odd = {
    ...item('i1', 'Signs'),
    evidence: ['E9', 'E8', 'gone'],
    points: 8,
    urgent: false,
    external: ['https://example.org/7'],
    custom: { sponsor: 'Friends' },
    projects: [],
    form: null,
  };
  render(
    <dl>
      <OtherFields item={odd} session={session} />
    </dl>,
  );
  const text = document.body.textContent;
  expect(text).toContain('E9 · Floor plan v2 · plan.pdf');
  expect(screen.getByText('Room 3 is east.').tagName).toBe('BLOCKQUOTE');
  expect(text).toContain('E8 · Rota');
  expect(text).toContain('gone');
  expect(text).toContain('Points8');
  expect(text).toContain('Urgentfalse');
  expect(screen.getByText('https://example.org/7').tagName).toBe('LI');
  expect(screen.getByText(/"sponsor": "Friends"/).tagName).toBe('CODE');
  expect(text).toContain('Projects—');
  expect(text).toContain('Form—');
  expect(text).toContain('IDi1');
  // The fields the details show in their own rows are not listed again.
  expect(text).not.toContain('Title');
});

test('the backlog report shows totals, each milestone and the diagnostics', () => {
  const session = museum();
  session.report = {
    ...session.report,
    totals: { items: 3, minutes: 30, tokens: 900 },
    milestones: { Spring: { items: 2, minutes: 20, tokens: 600 } },
    diagnostics: ['task-x is blocked by an unknown item.'],
  };
  render(<BacklogReport session={session} />);
  const report = screen.getByRole('region', { name: 'Backlog report' });
  expect(report).toHaveTextContent('Total3 items · 30 minutes · 900 tokens');
  expect(report).toHaveTextContent('Milestone Spring2 items · 20 minutes · 600 tokens');
  expect(screen.getByRole('heading', { name: 'Diagnostics' })).toBeInTheDocument();
  expect(report).toHaveTextContent('task-x is blocked by an unknown item.');
});
