import { splitRef, type Tables } from '../lib/engine';
import { chainBefore, columnsIn, mayUse, type Step, traceColumn, whyUnknown } from '../lib/lineage';
import type { Ref, Table } from '../types';
import { LAYERS, showTime } from './format';

const Link = ({ table }: { table: Table }) => (
  <a href={`#table-${table.id}`}>
    {LAYERS[table.layer].name}: {table.title}
  </a>
);

/** One column named by its `Ref`, with the table it is in. */
function Named({ column, tables }: { column: Ref; tables: Tables }) {
  const [id, name] = splitRef(column);
  const table = tables.get(id);
  return table ? (
    <>
      <Link table={table} /> <code>{name}</code>
    </>
  ) : (
    <code>{column}</code>
  );
}

/** One step back from a column: where it comes from, or why nobody can tell. */
export function ComesFrom({ table, column, tables }: Omit<Step, 'ref'> & { tables: Tables }) {
  const why = whyUnknown(table, column);
  if (why) return <>We cannot tell, because {why}.</>;
  // In gold the job adds only the columns that start with _; another one is in the query.
  if (column?.generated && table.layer === 'gold' && !column.name.startsWith('_')) {
    return <>A count of rows, or a fixed value: from no column</>;
  }
  if (column?.generated) return <>Added by the job, from no column</>;
  if (!column || column.from.length === 0) return <>Starts in {table.system}</>;
  return (
    <>
      {column.from.map((ref, index) => {
        const [id, name] = splitRef(ref);
        const sameTable = index > 0 && splitRef(column.from[index - 1] as Ref)[0] === id;
        return (
          <span key={ref}>
            {index > 0 && ', '}
            {sameTable ? <code>{name}</code> : <Named column={ref} tables={tables} />}
          </span>
        );
      })}
      {column.how && <small>: {column.how}</small>}
      {column.fromRun && (
        <small>
          . The pipeline does not name these columns: they are the ones of the last run, which ended on{' '}
          {showTime(column.fromRun)}
        </small>
      )}
    </>
  );
}

/** Why there may be more columns than the page lists. */
export const MoreColumns = ({ table }: { table: Table }) =>
  table.columnsUnknown ? (
    <p className="notice">Not every column is listed, because {table.columnsUnknown}.</p>
  ) : null;

/** The columns that give no value, but decide which rows are there. */
export function RowDeciders({ table, tables }: { table: Table; tables: Tables }) {
  const { rowDeciders, rowsUnknown } = table;
  if (table.layer === 'source') return null;
  if (!rowDeciders) {
    return <p className="quiet">Which rows are here: we cannot tell, because {table.lineage}.</p>;
  }
  return (
    <details>
      <summary>Which rows are here</summary>
      {rowDeciders.length === 0 && !rowsUnknown && (
        <p>
          {table.madeBy?.engine === 'cdc'
            ? 'Every row of the company system. When a row is changed or deleted there, it is changed, taken out or marked as deleted here.'
            : 'Every row that comes in stays.'}
        </p>
      )}
      <ul>
        {rowDeciders.map(({ column, why }) => (
          <li key={`${column} ${why}`}>
            <Named column={column} tables={tables} />: {why}
          </li>
        ))}
        {rowsUnknown?.map((why) => (
          <li key={why}>We cannot tell all of it, because {why}.</li>
        ))}
      </ul>
    </details>
  );
}

/** The whole way of one real column, back to the source system, and what uses it. */
export function ColumnAnswer({ column, tables }: { column: Ref; tables: Tables }) {
  const { after } = traceColumn(column, tables, []);
  const changes = [...new Set([...after].map((ref) => splitRef(ref)[0]))];
  const decides = [...tables.values()].filter((table) =>
    table.rowDeciders?.some((decider) => decider.column === column || after.has(decider.column)),
  );
  const unsure = mayUse(column, tables);
  return (
    <div className="notice" role="status">
      <ul>
        {chainBefore(column, tables).map((step) => (
          <li key={step.ref}>
            <Named column={step.ref} tables={tables} />
            {step.column?.from.length ? ' comes from ' : ': '}
            <ComesFrom {...step} tables={tables} />
          </li>
        ))}
      </ul>
      {changes.map((other) => (
        <p key={other}>
          If it changes, it also changes{' '}
          <Named column={`${other}.${columnsIn(after, other)[0]}`} tables={tables} />
          {columnsIn(after, other)
            .slice(1)
            .map((name) => `, ${name}`)}
          .
        </p>
      ))}
      {decides.map((table) => (
        <p key={table.id}>
          It also decides which rows are in <Link table={table} />.
        </p>
      ))}
      {unsure.length > 0 && (
        <p>
          We cannot tell whether {changes.length + decides.length > 0 ? 'anything else' : 'anything'} uses it,
          because not all of these can be followed:{' '}
          {unsure.map((table, index) => (
            <span key={table.id}>
              {index > 0 && ', '}
              <Link table={table} />
            </span>
          ))}
          .
        </p>
      )}
      {unsure.length + changes.length + decides.length === 0 && <p>Nothing uses it after this.</p>}
    </div>
  );
}
