// Seeded by template-core: this file is yours.
import { render, screen } from '@testing-library/react';
import { expect, test } from 'vitest';

import { App } from './App.tsx';
import { sortModules } from './common/module.ts';

test('the app names itself', () => {
  render(<App />);
  expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Review sessions');
});

test('each module gets a section under its title', () => {
  render(<App modules={[{ title: 'Notes', Component: () => <p>no notes yet</p> }]} />);
  expect(screen.getByRole('region', { name: 'Notes' })).toHaveTextContent('no notes yet');
});

test('modules are ordered by title', () => {
  const module = (title: string) => ({ default: { title, Component: () => null } });
  const titles = sortModules({ b: module('Beta'), a: module('Alpha') }).map(({ title }) => title);
  expect(titles).toEqual(['Alpha', 'Beta']);
});
