// A relationship graph and the same relationships as a list. The drawing is for pointers and
// sight; the list is the accessible way in: every node is a button, every edge a sentence.
import type { Edge, Node } from '../domain/review.ts';
import { layers } from '../domain/review.ts';

const W = 168;
const H = 44;
const GAP_X = 48;
const GAP_Y = 20;

export interface GraphProps {
  label: string;
  nodes: Node[];
  edges: Edge[];
  /** How an edge reads: "Q2 depends on Q1". */
  verb: string;
  selected: string | undefined;
  onSelect: (id: string | undefined) => void;
}

export function Graph({ label, nodes, edges, verb, selected, onSelect }: GraphProps) {
  if (!nodes.length) return null;
  const depth = layers(nodes, edges);
  const columns = new Map<number, string[]>();
  for (const n of nodes) {
    const d = depth.get(n.id) ?? 0;
    columns.set(d, [...(columns.get(d) ?? []), n.id]);
  }
  const place = new Map<string, { x: number; y: number }>();
  for (const [d, ids] of columns) {
    ids.forEach((id, row) => place.set(id, { x: d * (W + GAP_X), y: row * (H + GAP_Y) }));
  }
  const width = Math.max(...[...columns.keys()].map((d) => (d + 1) * (W + GAP_X)));
  const height = Math.max(...[...columns.values()].map((ids) => ids.length * (H + GAP_Y)));
  const name = (id: string) => nodes.find((n) => n.id === id)?.label ?? id;

  return (
    <figure className="graph">
      <figcaption>{label}</figcaption>
      <div className="scroll">
        <svg
          width={width}
          height={height}
          viewBox={`0 0 ${String(width)} ${String(height)}`}
          aria-hidden="true"
        >
          {edges.map((e) => {
            const a = place.get(e.from);
            const b = place.get(e.to);
            if (!a || !b) return null;
            return (
              <line
                key={`${e.from}-${e.to}`}
                x1={a.x + W}
                y1={a.y + H / 2}
                x2={b.x}
                y2={b.y + H / 2}
                className={
                  selected && (e.from === selected || e.to === selected) ? 'edge on' : 'edge'
                }
              />
            );
          })}
          {nodes.map((n) => {
            const p = place.get(n.id);
            if (!p) return null;
            return (
              <g
                key={n.id}
                transform={`translate(${String(p.x)} ${String(p.y)})`}
                className={n.id === selected ? 'node on' : 'node'}
                onClick={() => {
                  onSelect(n.id === selected ? undefined : n.id);
                }}
              >
                <rect width={W} height={H} rx={8} />
                <text x={10} y={H / 2 + 5}>
                  {n.label.length > 22 ? `${n.label.slice(0, 21)}…` : n.label}
                </text>
              </g>
            );
          })}
        </svg>
      </div>
      <ul className="relations" aria-label={`${label}: nodes`}>
        {nodes.map((n) => (
          <li key={n.id}>
            <button
              type="button"
              aria-pressed={n.id === selected}
              onClick={() => {
                onSelect(n.id === selected ? undefined : n.id);
              }}
            >
              {n.label}
            </button>
          </li>
        ))}
      </ul>
      {edges.length > 0 ? (
        <ul aria-label={`${label}: relationships`}>
          {edges.map((e) => (
            <li key={`${e.from}-${e.to}`}>
              {name(e.from)} {verb} {name(e.to)}
            </li>
          ))}
        </ul>
      ) : (
        <p className="muted">No relationships.</p>
      )}
    </figure>
  );
}
