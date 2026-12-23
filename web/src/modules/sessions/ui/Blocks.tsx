// The renderer contract for supplied text: each typed block becomes plain React text elements.
// Nothing is set as HTML, no image is loaded, and only http(s) links become links.
import type { Block, Inline } from '../domain/markdown.ts';
import { blocks, isSafeHref } from '../domain/markdown.ts';

function Inlines({ parts }: { parts: Inline[] }) {
  return (
    <>
      {parts.map((p, i) =>
        p.kind === 'link' && isSafeHref(p.href) ? (
          <a key={i} href={p.href} rel="noopener noreferrer nofollow" target="_blank">
            {p.text}
          </a>
        ) : (
          <span key={i}>{p.kind === 'link' ? `${p.text} (${p.href})` : p.text}</span>
        ),
      )}
    </>
  );
}

function Heading({ level, text }: { level: number; text: string }) {
  const nested = Math.min(level + 3, 6);
  if (nested === 4) return <h4>{text}</h4>;
  if (nested === 5) return <h5>{text}</h5>;
  return <h6>{text}</h6>;
}

function One({
  block,
  onToggle,
}: {
  block: Block;
  onToggle: ((index: number) => void) | undefined;
}) {
  switch (block.kind) {
    case 'heading':
      // A real heading, nested under the card's own (h3): Markdown # becomes h4, capped at h6.
      return <Heading level={block.level} text={block.text} />;
    case 'paragraph':
      return (
        <p>
          <Inlines parts={block.inlines} />
        </p>
      );
    case 'list':
      return (
        <ul>
          {block.items.map((parts, i) => (
            <li key={i}>
              <Inlines parts={parts} />
            </li>
          ))}
        </ul>
      );
    case 'tasks':
      return (
        <ul className="tasks">
          {block.items.map((t) => (
            <li key={t.index}>
              <label>
                <input
                  type="checkbox"
                  checked={t.done}
                  disabled={!onToggle}
                  onChange={() => onToggle?.(t.index)}
                />{' '}
                {t.text}
              </label>
            </li>
          ))}
        </ul>
      );
    case 'table':
      return (
        <div className="scroll" tabIndex={0} role="group" aria-label="Table">
          <table>
            <thead>
              <tr>
                {block.header.map((h, i) => (
                  <th key={i} scope="col">
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {block.rows.map((row, i) => (
                <tr key={i}>
                  {row.map((c, j) => (
                    <td key={j}>{c}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
    case 'code':
      return (
        <pre aria-label={block.language ? `${block.language} code` : 'Code'}>
          <code>{block.text}</code>
        </pre>
      );
  }
}

/** Markdown `source` as safe blocks; `onToggle` makes its task list checkable. */
export function Blocks({
  source,
  onToggle,
}: {
  source: string;
  onToggle?: (index: number) => void;
}) {
  const parsed = blocks(source);
  if (!parsed.length) return <p className="muted">Nothing to preview.</p>;
  return (
    <div className="blocks">
      {parsed.map((b, i) => (
        <One key={i} block={b} onToggle={onToggle} />
      ))}
    </div>
  );
}
