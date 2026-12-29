import { type ReactNode, useEffect, useRef, useState } from 'react';
import { askServer } from '../connection';
import { columnOf, lowerFirst, recipeColumns, sharedOf, splitRef, type Tables } from '../lib/engine';
import { resultRows, zip } from '../lib/recipe';
import { usePortal } from '../state';
import type { Ask, Column, Filter, Recipe, Ref, Table, Value } from '../types';
import { type Result, useAnswer, Waiting } from './Answer';
import { count, show } from './format';
import { NoTool } from './NoTool';
import { Bars, Code, DataTable } from './parts';
import { type Choice, newGroup, OnlyWhere, SplitBy, WhichNumbers } from './QuestionFields';

interface Origin {
  count: number;
  numbers: {
    column: string;
    value: number | null;
    /** What it is made of. Empty: the table does not say, or the numbers do not fit. */
    parts: { sign: 1 | -1; column: string; value: number | null }[];
    /** Only of a shared number: whether its parts give the number that is shown. */
    agrees?: boolean;
  }[];
  columns: string[];
  rows: Value[][];
}
const named = (column: Column | undefined, value: Value) => show(value, column?.type ?? 'text', column?.name);

/** From one number back to the rows of this table, and from there to what a person cannot see yet. */
function Explain({
  table,
  recipe,
  labels,
  title,
  tables,
}: {
  table: Table;
  recipe: Recipe;
  labels: Value[];
  title: string;
  tables: Tables;
}) {
  const answer = useAnswer<Origin>('api/query_engine/explain', { recipe, labels });
  const origin = answer.value;
  const column = (name: string) => table.columns.find((item) => item.name === name);
  const columns = origin?.columns.flatMap((name) => column(name) ?? []) ?? [];
  return (
    <div className="explain">
      <h3>{title}</h3>
      {!origin && <Waiting answer={answer} />}
      {origin?.numbers.map(({ column: name, value, parts, agrees }) => {
        const shared = recipeColumns(recipe, tables).find((item) => item.name === name);
        return agrees === undefined ? (
          <p key={name}>
            <strong>
              {column(name)?.title}: {named(column(name), value)}
            </strong>
            {parts.length > 0 && ' = '}
            {parts.map((part, index) => (
              <span key={index}>
                {index > 0 ? (part.sign > 0 ? ' + ' : ' − ') : part.sign < 0 && '− '}
                {column(part.column)?.title} {named(column(part.column), part.value)}
              </span>
            ))}
          </p>
        ) : (
          <p key={name}>
            <strong>
              {shared?.title}: {named(shared, value)}
            </strong>
            . Made of{' '}
            {parts
              .map(
                (part) =>
                  `${lowerFirst(column(part.column)?.title ?? '')} ${named(column(part.column), part.value)}`,
              )
              .join(' and ')}
            .
            {!agrees && (
              <span className="late"> These parts do not give this number, so do not rely on it.</span>
            )}
          </p>
        );
      })}
      {origin && (
        <>
          <p>
            Added up from {count(origin.count, 'row')} of this table
            {origin.count > origin.rows.length && `. These are the first ${origin.rows.length}`}:
          </p>
          <DataTable
            caption="The rows behind this number"
            columns={columns}
            rows={origin.rows.map((row) => zip(origin.columns, row))}
            limit={origin.rows.length}
          />
          <p className="notice">
            Each of these rows was counted from{' '}
            {table.inputs.map((id, index) => (
              <span key={id}>
                {index > 0 && (index === table.inputs.length - 1 ? ' and ' : ', ')}
                <a href={`#table-${id}`}>{tables.get(id)?.title ?? id}</a>
              </span>
            ))}
            . We cannot show those rows here: clean tables with personal data, such as the orders, cannot be
            asked, and the others are not connected here yet. How they are counted is in the SQL at the end of
            this page.
          </p>
        </>
      )}
    </div>
  );
}

function firstQuestion(table: Table, ask: Ask, tables: Tables): Recipe {
  const ref = (name: string): Ref => `${table.id}.${name}`;
  const date = ask.splits.find((name) => columnOf(ref(name), tables)?.type === 'date');
  const groups = [date, ask.splits.find((name) => name === 'currency')];
  return {
    base: table.id,
    measures: ask.numbers.slice(0, 1).map((name) => ({ operation: 'sum', column: ref(name) })),
    groups: groups.flatMap((name) => (name ? [newGroup(ref(name), tables)] : [])),
    filters: [],
  };
}

/** What the name columns in the filters can be, asked once for each. */
function useNames(filters: Filter[], columns: Column[]) {
  const [names, setNames] = useState<Record<Ref, Value[]>>({});
  const asked = useRef(new Set<Ref>());
  useEffect(() => {
    for (const { column: ref } of filters) {
      const [table, name] = splitRef(ref);
      if (asked.current.has(ref) || columns.find((item) => item.name === name)?.type !== 'text') continue;
      asked.current.add(ref);
      askServer<{ values: Value[]; more: boolean }>(`api/query_engine/values/${table}/${name}`).then(
        // Without the list, or with one that is too long, the field stays a plain text.
        ({ values, more }) => !more && setNames((all) => ({ ...all, [ref]: values })),
        () => undefined,
      );
    }
  }, [filters, columns]);
  return (ref: Ref) => names[ref];
}

function Question({ table, ask, tables }: { table: Table; ask: Ask; tables: Tables }) {
  const { role } = usePortal();
  const [recipe, setRecipe] = useState(() => firstQuestion(table, ask, tables));
  const [explained, setExplained] = useState<number | null>(null);
  const change = (part: Partial<Recipe>) => {
    setRecipe({ ...recipe, ...part });
    setExplained(null);
  };
  const choice = (name: string): Choice[] => {
    const column = table.columns.find((item) => item.name === name);
    return column ? [{ ref: `${table.id}.${name}`, label: column.title, column }] : [];
  };
  // A shared number can be split only by the columns that its file names.
  const shared = recipe.measures.flatMap((measure) => {
    const number = sharedOf(measure, tables);
    return ask.shared?.filter(({ name }) => name === number?.name) ?? [];
  });
  const allowed = ask.splits.filter((name) => shared.every(({ splits }) => splits.includes(name)));
  const choices = allowed.flatMap(choice);
  const outside = [...recipe.groups, ...recipe.filters].find(
    ({ column }) => !allowed.includes(splitRef(column)[1]),
  );
  const problem =
    (outside &&
      `${shared.map(({ title }) => title).join(' and ')} cannot be split or filtered by ${lowerFirst(
        columnOf(outside.column, tables)?.title ?? '',
      )}. Remove it.`) ||
    (recipe.measures.length === 0 && 'Choose at least one number.') ||
    (recipe.filters.some((filter) => !filter.value) && 'Give each filter a value, or remove it.');
  // An average that cannot be added up may still be asked as a shared number.
  const byName = new Set(ask.shared?.map(({ title }) => title));
  const others = table.columns.filter(
    ({ name, title, type, key }) =>
      type === 'number' &&
      !key &&
      !/(^|_)id$/.test(name) &&
      !ask.numbers.includes(name) &&
      !byName.has(title),
  );
  return (
    <div className="split">
      <section aria-label="Your question">
        <WhichNumbers
          recipe={recipe}
          tables={tables}
          onChange={change}
          choices={[
            ...(ask.shared ?? []).map(({ name }) => ({
              operation: 'shared' as const,
              column: `${table.id}.${name}`,
            })),
            ...ask.numbers.map((name) => ({ operation: 'sum' as const, column: `${table.id}.${name}` })),
          ]}
        />
        {ask.refused?.map(({ title, why }) => (
          <p key={title} className="quiet">
            {title} cannot be asked: {why}.
          </p>
        ))}
        {others.length > 0 && (
          <p className="quiet">
            Not offered, because adding them up would be wrong:{' '}
            {others.map(({ title }) => title.toLowerCase()).join(', ')}.
          </p>
        )}
        <SplitBy recipe={recipe} tables={tables} onChange={change} choices={choices} />
        <OnlyWhere
          recipe={recipe}
          tables={tables}
          onChange={change}
          choices={choices}
          valuesOf={useNames(recipe.filters, table.columns)}
        />
      </section>
      <aside aria-label="Result">
        {problem ? (
          <p>{problem}</p>
        ) : (
          <Numbers
            {...{ table, ask, tables, recipe, explained }}
            onExplain={(index) => setExplained(index === explained ? null : index)}
            sqlOpen={role !== 'business'}
          />
        )}
      </aside>
    </div>
  );
}

interface NumbersProps {
  table: Table;
  ask: Ask;
  tables: Tables;
  recipe: Recipe;
  explained: number | null;
  onExplain: (index: number) => void;
  sqlOpen: boolean;
}
function Numbers({ table, ask, tables, recipe, explained, onExplain, sqlOpen }: NumbersProps) {
  const answer = useAnswer<Result>('api/query_engine/ask', recipe, 400);
  if (!answer.value) return <Waiting answer={answer} />;
  const { rows: found, more, sql } = answer.value;
  if (found.length === 0) return <p>No row passes these filters.</p>;
  const columns = recipeColumns(recipe, tables);
  const splits = recipe.groups.length;
  const rows = resultRows(recipe, columns, found);
  const row = explained === null ? undefined : rows[explained];
  const title = columns
    .slice(0, splits)
    .map((column) => named(column, row?.[column.name] ?? null))
    .join(' · ');
  // The length of a bar compares two amounts, and that says nothing about two currencies.
  const moneys = [...ask.money, ...(ask.shared ?? []).flatMap(({ name, money }) => (money ? [name] : []))];
  const money = moneys.some((name) => recipe.measures[0]?.column === `${table.id}.${name}`);
  const currency = recipe.groups.findIndex(({ column }) => column === `${table.id}.currency`);
  const comparable = !money || currency < 0 || new Set(found.map((item) => item[currency])).size === 1;
  const first = columns[splits];
  return (
    <>
      {splits > 0 && first && comparable && (
        <Bars labels={columns.slice(0, splits)} value={first} rows={rows} />
      )}
      <DataTable
        caption="Result"
        columns={columns}
        rows={rows}
        limit={12}
        onExplain={onExplain}
        selected={explained}
      />
      {more && <p>There are more rows than fit here. Split by less, or add a filter.</p>}
      {explained !== null && row && (
        <Explain
          key={explained}
          table={table}
          recipe={recipe}
          labels={found[explained]?.slice(0, splits) ?? []}
          title={title || 'The total'}
          tables={tables}
        />
      )}
      <details open={sqlOpen}>
        <summary>The SQL of this question</summary>
        <Code>{sql}</Code>
      </details>
    </>
  );
}

/** One gold table, asked by a person through the query engine. */
export function AskTable({ table }: { table: Table }) {
  const { has, tables } = usePortal();
  let body: ReactNode;
  if (!has('query_engine')) {
    body = <NoTool kind="query_engine">the numbers of this table, split and filtered as you choose.</NoTool>;
  } else if (!table.ask) {
    body = <p className="notice">This table cannot be asked now. {table.noAsk}</p>;
  } else {
    body = <Question table={table} ask={table.ask} tables={tables} />;
  }
  return (
    <section>
      <h2>Ask this table</h2>
      {body}
    </section>
  );
}
