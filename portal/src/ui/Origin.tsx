import { answers } from '../lib/apis';
import { splitRef, type Tables } from '../lib/engine';
import { cardsOf, chainBefore, columnsIn, mayUse, type Step, traceColumn, whyUnknown } from '../lib/lineage';
import type { CardUse, PublishedApi, Ref, Table } from '../types';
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

/** What this person may not see is said, and not what it is. */
export const Hidden = ({ table }: { table: Table }) =>
  table.alsoFrom || table.alsoUsedBy ? (
    <p className="notice">
      {table.alsoFrom &&
        'It is also made from something that you may not see. So its SQL is not here, and nothing warns you when that part is late. '}
      {table.alsoUsedBy && 'It is also used by something that you may not see.'}
    </p>
  ) : null;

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
          {table.madeBy?.kind === 'change_stream'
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

/** One line about the dashboards: what the column does there, and the cards by dashboard. */
function Cards({ children, cards }: { children: string; cards: CardUse[] }) {
  const titles = [...new Set(cards.map((card) => card.dashboard))];
  return cards.length === 0 ? null : (
    <p>
      {children}{' '}
      {titles
        .map((title) => {
          const names = cards.filter((card) => card.dashboard === title).map((card) => card.name);
          return title ? `${title} (${names.join('; ')})` : names.join(', ');
        })
        .join(', ')}
      .
    </p>
  );
}

const Programs = ({ before, apis }: { before: string; apis: PublishedApi[] }) =>
  apis.length === 0 ? null : (
    <>
      {before}
      {apis.map((api, index) => (
        <span key={api.id}>
          {index > 0 && ', '}
          <a href={`#${api.id}`}>{api.title}</a>
        </span>
      ))}
    </>
  );

/** The whole way of one real column, back to the source system, and what uses it. */
export function ColumnAnswer({
  column,
  tables,
  apis,
}: {
  column: Ref;
  tables: Tables;
  apis: PublishedApi[];
}) {
  const { after } = traceColumn(column, tables, []);
  const changes = [...new Set([...after].map((ref) => splitRef(ref)[0]))];
  const decides = [...tables.values()].filter((table) =>
    table.rowDeciders?.some((decider) => decider.column === column || after.has(decider.column)),
  );
  const unsure = mayUse(column, tables);
  const cards = cardsOf(column, tables);
  const hidden = [splitRef(column)[0], ...changes].some((id) => tables.get(id)?.alsoUsedBy);
  const programs = apis.filter(answers).map((api) => {
    const refs = [column, ...after].filter((ref) => splitRef(ref)[0] === api.table);
    return {
      api,
      sure: refs.some((ref) => api.columns.includes(splitRef(ref)[1])),
      touched: refs.length > 0,
    };
  });
  const asked = programs.filter(({ sure }) => sure);
  const perhaps = programs.filter(({ api, sure, touched }) => !sure && touched && api.columnsUnknown);
  const uses = asked.length + changes.length + decides.length + cards.shows.length + cards.decides.length;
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
          It also decides which rows are in <Link table={table} />
          {table.dashboards?.length
            ? `, and so in the dashboards ${table.dashboards.map((dashboard) => dashboard.name).join(', ')}`
            : ''}
          <Programs
            before={table.dashboards?.length ? ', and in the APIs ' : ', and so in the APIs '}
            apis={apis.filter((api) => answers(api) && api.table === table.id)}
          />
          .
        </p>
      ))}
      <Cards cards={cards.shows}>Dashboards show it, or a value that changes with it:</Cards>
      <Cards cards={cards.decides}>In these dashboards it only decides which rows or values count:</Cards>
      <Cards cards={cards.unknown}>We cannot tell whether these use it:</Cards>
      {asked.length > 0 && (
        <p>
          <Programs
            before="Programs get it, or a number that changes with it, from the APIs "
            apis={asked.map(({ api }) => api)}
          />
          .
        </p>
      )}
      {perhaps.length > 0 && (
        <p>
          <Programs
            before="We cannot tell whether these APIs use it: "
            apis={perhaps.map(({ api }) => api)}
          />
          .
        </p>
      )}
      {unsure.length > 0 && (
        <p>
          We cannot tell whether {uses > 0 ? 'anything else' : 'anything'} uses it, because not all of these
          can be followed:{' '}
          {unsure.map((table, index) => (
            <span key={table.id}>
              {index > 0 && ', '}
              <Link table={table} />
            </span>
          ))}
          .
        </p>
      )}
      {hidden && <p>Something that you may not see may use it too.</p>}
      {!hidden && unsure.length + uses + perhaps.length + cards.unknown.length === 0 && (
        <p>Nothing uses it after this.</p>
      )}
    </div>
  );
}
