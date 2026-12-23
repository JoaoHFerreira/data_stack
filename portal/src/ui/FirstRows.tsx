import { recipeColumns, recipeInputs, type Tables } from '../lib/engine';
import { resultRows } from '../lib/recipe';
import { usePortal } from '../state';
import type { Column, Recipe } from '../types';
import { type Result, useAnswer, Waiting } from './Answer';
import { NoTool } from './NoTool';
import { Code, DataTable } from './parts';

const TITLES = new Intl.ListFormat('en');

/** The rows that a new table would have, before somebody asks for it. The query engine runs the query of the job. */
export function FirstRows({
  recipe,
  tables,
  open,
}: {
  recipe: Recipe;
  tables: Tables;
  /** Why there is no question yet, in words. */
  open: string | false | undefined;
}) {
  const { has } = usePortal();
  const closed = recipeInputs(recipe, tables).flatMap((id) => {
    const table = tables.get(id);
    return table?.columns.some(({ personal }) => personal) ? [table.title] : [];
  });
  const columns = recipeColumns(recipe, tables);
  if (!open && closed.length === 0 && has('query_engine')) return <Rows recipe={recipe} columns={columns} />;
  return (
    <>
      <ul className="summary">
        {columns.map((column) => (
          <li key={column.name}>{column.title}</li>
        ))}
      </ul>
      <p className="quiet">These are the columns. The numbers are there after the first run.</p>
      {!has('query_engine') ? (
        <NoTool kind="query_engine">the first rows, while you choose.</NoTool>
      ) : closed.length > 0 ? (
        <p className="notice">
          We cannot show rows before the table is made: this needs {TITLES.format(closed)}, with personal
          data. You can still ask for the table.
        </p>
      ) : (
        <p className="quiet">The first rows appear here when the choice is complete. {open}</p>
      )}
    </>
  );
}

function Rows({ recipe, columns }: { recipe: Recipe; columns: Column[] }) {
  const { role } = usePortal();
  const answer = useAnswer<Result>('api/query_engine/try', recipe, 400);
  if (!answer.value) return <Waiting answer={answer} text="Counting..." />;
  const { rows, more, sql } = answer.value;
  // A split is a text here, also of a number: where nothing is filled in, it says so.
  const shown = columns.map((column, index) =>
    index < recipe.groups.length && column.type !== 'date' ? { ...column, type: 'text' as const } : column,
  );
  return (
    <>
      {rows.length === 0 ? (
        <p className="notice warn">
          No row passes these filters, so the table would never be made. Is each value written exactly as it
          is stored?
        </p>
      ) : (
        <DataTable
          caption="The first rows, counted now"
          columns={shown}
          rows={resultRows(recipe, shown, rows)}
          limit={rows.length}
        />
      )}
      {more && <p className="quiet">The table will have more rows than these.</p>}
      <details open={role !== 'business'}>
        <summary>The SQL of these rows</summary>
        <Code>{sql}</Code>
      </details>
    </>
  );
}
