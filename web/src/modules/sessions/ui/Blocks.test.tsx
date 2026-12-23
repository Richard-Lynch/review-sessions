import { render, screen } from '@testing-library/react';
import { userEvent } from '@testing-library/user-event';
import { expect, test, vi } from 'vitest';

import { Blocks } from './Blocks.tsx';
import { Graph } from './Graph.tsx';

test('supplied text renders as text: no script, image or unsafe link runs', () => {
  const alert = vi.fn();
  vi.stubGlobal('alert', alert);
  const { container } = render(
    <Blocks
      source={[
        '<script>alert(1)</script>',
        '<img src="x" onerror="alert(1)">',
        '[safe](https://example.org) and [unsafe](javascript:alert(1))',
        '## Level two',
        '- plain item',
        '| A | B |',
        '| --- | --- |',
        '| 1 | 2 |',
        '```',
        'code()',
        '```',
      ].join('\n')}
    />,
  );
  expect(container.querySelector('script, img')).toBeNull();
  expect(screen.getByRole('link', { name: 'safe' })).toHaveAttribute(
    'rel',
    'noopener noreferrer nofollow',
  );
  expect(screen.queryByRole('link', { name: 'unsafe' })).toBeNull();
  expect(screen.getByText(/unsafe \(javascript:alert\(1\)/)).toBeInTheDocument();
  expect(screen.getByRole('heading', { level: 5, name: 'Level two' })).toBeInTheDocument();
  expect(screen.getByRole('columnheader', { name: 'A' })).toBeInTheDocument();
  expect(screen.getByLabelText('Code')).toHaveTextContent('code()');
  expect(alert).not.toHaveBeenCalled();
});

test('tasks toggle only when allowed, and empty text says so', async () => {
  const toggled: number[] = [];
  const { rerender } = render(
    <Blocks source={'- [ ] a\n- [x] b'} onToggle={(i) => toggled.push(i)} />,
  );
  await userEvent.click(screen.getByRole('checkbox', { name: 'b' }));
  expect(toggled).toEqual([1]);
  rerender(<Blocks source={'```js\nx\n```'} />);
  expect(screen.getByLabelText('js code')).toBeInTheDocument();
  rerender(<Blocks source="" />);
  expect(screen.getByText('Nothing to preview.')).toBeInTheDocument();
});

test('the graph is selectable by pointer and by its keyboard list', async () => {
  const picked: (string | undefined)[] = [];
  const nodes = [
    { id: 'a', label: 'A very long node label that is cut short' },
    { id: 'b', label: 'B' },
  ];
  const { container, rerender } = render(
    <Graph
      label="G"
      verb="needs"
      nodes={nodes}
      edges={[
        { from: 'a', to: 'b' },
        { from: 'a', to: 'zz' },
      ]}
      selected={undefined}
      onSelect={(id) => picked.push(id)}
    />,
  );
  expect(container.querySelector('text')?.textContent).toBe('A very long node labe…');
  await userEvent.click(screen.getByRole('button', { name: 'B' }));
  const svgNode = container.querySelector('g.node');
  if (!svgNode) throw new Error('no node');
  await userEvent.click(svgNode);
  rerender(
    <Graph
      label="G"
      verb="needs"
      nodes={nodes}
      edges={[{ from: 'a', to: 'b' }]}
      selected="b"
      onSelect={(id) => picked.push(id)}
    />,
  );
  expect(container.querySelector('line.on')).not.toBeNull();
  await userEvent.click(screen.getByRole('button', { name: 'B' }));
  const selected = container.querySelector('g.node.on');
  if (!selected) throw new Error('no selected node');
  await userEvent.click(selected);
  expect(picked).toEqual(['b', 'a', undefined, undefined]);
  rerender(
    <Graph
      label="G"
      verb="needs"
      nodes={[]}
      edges={[]}
      selected={undefined}
      onSelect={() => undefined}
    />,
  );
  expect(container.querySelector('figure')).toBeNull();
  rerender(
    <Graph
      label="G"
      verb="needs"
      nodes={nodes}
      edges={[]}
      selected={undefined}
      onSelect={() => undefined}
    />,
  );
  expect(screen.getByText('No relationships.')).toBeInTheDocument();
});
