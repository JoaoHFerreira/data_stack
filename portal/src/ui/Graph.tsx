import { splitRef, type Tables } from '../lib/engine';
import { columnsIn, traceColumn, traceTable } from '../lib/lineage';
import { go } from '../state';
import type { DataApi } from '../types';
import { LAYER_ORDER, LAYERS } from './format';

const WIDTH = 188;
const HEIGHT = 48;
const GAP_X = 50;
const GAP_Y = 10;
const TOP = 44;

interface Node {
  id: string;
  title: string;
  kind: string;
  stage: number;
  inputs: string[];
  y: number;
}

const STAGES = [...LAYER_ORDER.map((layer) => LAYERS[layer].name), 'Used by apps'];

function place(tables: Tables, apis: DataApi[], keep: (id: string) => boolean): Node[] {
  const all: Node[] = [
    ...[...tables.values()].map(({ id, title, layer, inputs }) => ({
      id,
      title,
      kind: layer as string,
      stage: LAYER_ORDER.indexOf(layer),
      inputs,
      y: 0,
    })),
    ...apis.map(({ id, title, table }) => ({ id, title, kind: 'api', stage: 4, inputs: [table], y: 0 })),
  ].filter(({ id }) => keep(id));
  const placed = new Map<string, Node>();
  STAGES.forEach((_, stage) => {
    // Each box goes near the boxes it comes from, which keeps lines short and mostly uncrossed.
    const middle = (node: Node) => {
      const inputs = node.inputs.flatMap((id) => placed.get(id)?.y ?? []);
      return inputs.length ? inputs.reduce((a, b) => a + b, 0) / inputs.length : 0;
    };
    all
      .filter((node) => node.stage === stage)
      .sort((a, b) => middle(a) - middle(b))
      .forEach((node, index) => {
        node.y = TOP + index * (HEIGHT + GAP_Y);
        placed.set(node.id, node);
      });
  });
  return [...placed.values()];
}

interface Props {
  tables: Tables;
  apis: DataApi[];
  selected: string | null;
  /** Name of a column of the selected table. */
  column: string | null;
  onlyRelated: boolean;
  /** Tables that may be part of the way of the column: nobody can tell. */
  maybe?: Set<string>;
}

export function Graph({ tables, apis, selected, column, onlyRelated, maybe = new Set() }: Props) {
  const trace = selected ? traceTable(selected, tables, apis) : null;
  const inColumn = selected && column ? traceColumn(`${selected}.${column}`, tables, apis) : null;
  const refs = inColumn ? new Set([...inColumn.before, ...inColumn.after, `${selected}.${column}`]) : null;
  const related = refs
    ? new Set([...[...refs].map((ref) => splitRef(ref)[0]), ...maybe])
    : trace && selected
      ? new Set([selected, ...trace.before, ...trace.after])
      : null;
  const nodes = place(tables, apis, (id) => !onlyRelated || !related || related.has(id));
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const left = (stage: number) => stage * (WIDTH + GAP_X);
  const height = Math.max(...nodes.map((node) => node.y), TOP) + HEIGHT + 4;
  const width = left(4) + WIDTH;
  const lines = nodes.flatMap((node) =>
    node.inputs.flatMap((input) => {
      const from = byId.get(input);
      return from ? [{ from, to: node, on: !related || (related.has(from.id) && related.has(node.id)) }] : [];
    }),
  );
  return (
    <>
      <div className="scroll graph">
        <div style={{ width, height, position: 'relative' }}>
          {STAGES.map((name, stage) => (
            <strong key={name} style={{ left: left(stage), width: WIDTH }}>
              {name}
            </strong>
          ))}
          <svg width={width} height={height} aria-hidden="true">
            {[...lines]
              .sort((a, b) => Number(a.on) - Number(b.on))
              .map(({ from, to, on }) => {
                const [x1, x2] = [left(from.stage) + WIDTH, left(to.stage)];
                const [y1, y2] = [from.y + HEIGHT / 2, to.y + HEIGHT / 2];
                const bend = GAP_X / 2;
                return (
                  <path
                    key={`${from.id}>${to.id}`}
                    className={on ? (related ? 'on' : undefined) : 'off'}
                    d={`M${x1} ${y1}C${x1 + bend} ${y1} ${x2 - bend} ${y2} ${x2} ${y2}`}
                  />
                );
              })}
          </svg>
          {nodes.map((node) => {
            const names = refs ? columnsIn(refs, node.id) : [];
            return (
              <button
                key={node.id}
                type="button"
                className={`node ${node.kind} ${related && !related.has(node.id) ? 'off' : ''}`}
                aria-pressed={node.id === selected}
                style={{ left: left(node.stage), top: node.y, width: WIDTH, height: HEIGHT }}
                onClick={() => go(node.id === selected ? 'lineage' : `lineage-${node.id}`)}
              >
                <span className={names.length > 0 ? 'one' : undefined}>{node.title}</span>
                {names.length > 0 && <small>{names.join(', ')}</small>}
              </button>
            );
          })}
        </div>
      </div>
      {/* On a phone the same steps are a list. */}
      <ol className="graph-list">
        {STAGES.map((name, stage) => (
          <li key={name}>
            <h3>{name}</h3>
            {nodes
              .filter((node) => node.stage === stage && (!related || related.has(node.id)))
              .map((node) => (
                <button
                  key={node.id}
                  type="button"
                  className={`node ${node.kind}`}
                  aria-pressed={node.id === selected}
                  onClick={() => go(node.id === selected ? 'lineage' : `lineage-${node.id}`)}
                >
                  <span>{node.title}</span>
                  {refs && <small>{columnsIn(refs, node.id).join(', ')}</small>}
                </button>
              ))}
          </li>
        ))}
      </ol>
    </>
  );
}
