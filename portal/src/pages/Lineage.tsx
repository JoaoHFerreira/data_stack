import { useState } from 'react';
import { splitRef } from '../lib/engine';
import { chainBefore, columnsIn, mayUse, traceColumn, traceTable, whyUnknown } from '../lib/lineage';
import { go, usePortal } from '../state';
import { LAYER_ORDER, LAYERS } from '../ui/format';
import { Graph } from '../ui/Graph';
import { NoTool } from '../ui/NoTool';
import { ColumnAnswer, Hidden, MoreColumns, RowDeciders } from '../ui/Origin';
import { Tick } from '../ui/parts';

export function Lineage({ id }: { id: string }) {
  const { tables: known, apis, has, catalog } = usePortal();
  // A table that nobody brought in has no line to any other: only shown when somebody asks for it.
  const tables = new Map([...known].filter(([key, item]) => !item.notBroughtIn || key === id));
  const [onlyRelated, setOnlyRelated] = useState(false);
  const [choice, setChoice] = useState({ id: '', column: '' });
  const table = tables.get(id);
  const api = apis.find((item) => item.id === id);
  const selected = table || api ? id : null;
  const real = catalog !== null;
  // A column belongs to one table: choosing another table forgets it.
  const column = choice.id === id && choice.column ? choice.column : null;
  const columns =
    table?.columns.map(({ name, title }) => ({ name, title })) ??
    (real ? undefined : api?.fields.map((name) => ({ name, title: name })));
  const trace = selected && column ? traceColumn(`${selected}.${column}`, tables, apis) : null;
  const origins = trace
    ? [...trace.before].map(splitRef).filter(([from]) => tables.get(from)?.layer === 'source')
    : [];
  const ref = selected && column ? `${selected}.${column}` : null;
  // Tables that may be part of the way, without us knowing: the picture does not dim them.
  const maybe = new Set(
    real && ref
      ? [
          ...chainBefore(ref, tables)
            .filter((step) => whyUnknown(step.table, step.column))
            .flatMap((step) => [step.table.id, ...traceTable(step.table.id, tables, apis).before]),
          ...mayUse(ref, tables).map((other) => other.id),
        ]
      : [],
  );
  return (
    <div className="page">
      <header className="head">
        <h1>Where data comes from</h1>
        <p>
          Choose a table to see what feeds it and who uses it.{' '}
          {has('lineage')
            ? 'Then choose a column to follow only that one.'
            : 'Following one column is not connected yet.'}
        </p>
      </header>
      <div className="filters">
        <select
          id="lineage-table"
          aria-label="Table"
          value={selected ?? ''}
          onChange={(e) => go(e.target.value ? `lineage-${e.target.value}` : 'lineage')}
        >
          <option value="">All tables</option>
          {[...LAYER_ORDER].reverse().map((layer) => (
            <optgroup key={layer} label={LAYERS[layer].name}>
              {[...tables.values()]
                .filter((item) => item.layer === layer)
                .map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.title}
                  </option>
                ))}
            </optgroup>
          ))}
          <optgroup label="Used by apps">
            {apis.map((item) => (
              <option key={item.id} value={item.id}>
                {item.title}
              </option>
            ))}
          </optgroup>
        </select>
        {columns && has('lineage') && (
          <select
            id="lineage-column"
            aria-label="Column"
            value={column ?? ''}
            onChange={(e) => setChoice({ id, column: e.target.value })}
          >
            <option value="">All columns</option>
            {columns.map((item) => (
              <option key={item.name} value={item.name}>
                {item.title}
              </option>
            ))}
          </select>
        )}
        {selected && (
          <Tick checked={onlyRelated} onChange={setOnlyRelated}>
            Hide the rest
          </Tick>
        )}
        {table && <a href={`#table-${id}`}>Open {table.title}</a>}
        {real && api && <a href={`#${id}`}>Open {api.title}</a>}
      </div>
      {!has('lineage') && <NoTool kind="lineage">following one column.</NoTool>}
      {trace && ref && real && <ColumnAnswer column={ref} tables={tables} apis={catalog.apis ?? []} />}
      {trace && !real && (
        <p className="notice" role="status">
          {origins.length > 0
            ? `Starts in ${origins.map(([from, name]) => `${tables.get(from)?.title} (${name}), ${tables.get(from)?.system}`).join(' and ')}. `
            : 'Starts here. '}
          {trace.after.size > 0
            ? `If it changes, it also changes ${[...new Set([...trace.after].map((ref) => splitRef(ref)[0]))]
                .map((to) => {
                  const title = tables.get(to)?.title ?? apis.find((item) => item.id === to)?.title;
                  return `${title} (${columnsIn(trace.after, to).join(', ')})`;
                })
                .join(', ')}.`
            : 'Nothing uses it after this.'}
        </p>
      )}
      {table && <Hidden table={table} />}
      {table && real && has('lineage') && <MoreColumns table={table} />}
      {table && real && has('lineage') && <RowDeciders table={table} tables={tables} />}
      <Graph
        tables={tables}
        apis={apis}
        selected={selected}
        column={column}
        onlyRelated={onlyRelated}
        maybe={maybe}
      />
    </div>
  );
}
