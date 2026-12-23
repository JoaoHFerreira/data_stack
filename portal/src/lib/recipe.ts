import type { Column, Recipe, Row, Value } from '../types';
import { show } from '../ui/format';
import type { Choice } from '../ui/QuestionFields';
import { columnOf, groupTitle, lookups, lowerFirst, measureTitle, type Tables } from './engine';

export const recipeOf = (base: string): Recipe => ({
  base,
  measures: base ? [{ operation: 'count' }] : [],
  groups: [],
  filters: [],
});

const isId = (name: string) => name === 'id' || name.endsWith('_id');

/** An amount or a weight, not a count: nearly every row has another one, so it makes no groups. */
const isAmount = ({ type, stored }: Column) => type === 'money' || /^(decimal|double)/.test(stored ?? '');

/** The columns of a clean table to add up, and those of it and its neighbours to split by. */
export function choicesFor(base: string, tables: Tables): { numbers: Column[]; labels: Choice[] } {
  const start = tables.get(base);
  if (!start) return { numbers: [], labels: [] };
  const numbers = start.columns.filter(
    ({ name, type, key }) => (type === 'number' || type === 'money') && !key && !isId(name),
  );
  // Personal columns are not offered: a table for everybody must not name a person.
  const labels = [...lookups(base, tables).keys()].flatMap((id) => {
    const table = tables.get(id);
    const usable = table?.columns.filter(
      (column) => !isAmount(column) && !column.key && !isId(column.name) && !column.personal,
    );
    return (usable ?? []).map((column) => ({
      ref: `${id}.${column.name}`,
      column,
      label: id === base ? column.title : `${column.title} (${table?.title})`,
    }));
  });
  return { numbers, labels };
}

// The same as `OTHER_UNITS` in server/src/portal_server/clean_tables.py: a decimal that is no money.
const OTHER_UNITS = /_(kg|g|lb|km|m|cm|mm|l|ml|hours|minutes|seconds|days|percent|pct|rate|ratio|share)$/;

/** Why a real gold table cannot be split like this, or undefined. The server refuses the same (`gold_query.py`). */
export function splitProblem(recipe: Recipe, tables: Tables): string | undefined {
  if (recipe.groups.length === 0)
    return 'Choose at least one split, such as a day. Without one the table would have a single row.';
  const money = recipe.measures
    .map(({ column }) => column && columnOf(column, tables))
    .find((column) => column && isAmount(column) && !OTHER_UNITS.test(column.name));
  const holder = [...lookups(recipe.base, tables).keys()].find((id) =>
    tables.get(id)?.columns.some(({ name }) => name === 'currency'),
  );
  if (!money || !holder) return undefined;
  const currency = `${holder}.currency`;
  const known =
    recipe.groups.some(({ column }) => column === currency) ||
    recipe.filters.some(({ column, is }) => column === currency && is === 'is');
  return known
    ? undefined
    : `${money.title} is an amount: split by currency, or choose one with a filter. Money in two currencies cannot be added up.`;
}

export const zip = (names: string[], values: Value[]): Row =>
  Object.fromEntries(names.map((name, index) => [name, values[index] ?? null]));

/** The answer to a recipe: its splits first, then its numbers. A month comes as its first day. */
export const resultRows = (recipe: Recipe, columns: Column[], rows: Value[][]): Row[] =>
  rows.map((row) =>
    zip(
      columns.map(({ name }) => name),
      row.map((value, index) => (recipe.groups[index]?.by === 'month' ? String(value).slice(0, 7) : value)),
    ),
  );

/** The choice of a person as one sentence. */
export function recipeText(recipe: Recipe, tables: Tables): string {
  const measures = recipe.measures
    .map((measure, index) => (index ? lowerFirst : String)(measureTitle(measure, recipe, tables)))
    .join(' and ');
  const groups = recipe.groups.map((group) => lowerFirst(groupTitle(group, tables))).join(' and ');
  const filters = recipe.filters
    .map(({ column, is, value }) => {
      const found = columnOf(column, tables);
      const shown = value && show(value, found?.type === 'date' ? 'date' : 'text');
      return `${lowerFirst(found?.title ?? '')} ${is} ${shown}`;
    })
    .join(' and ');
  return [measures, groups && `by ${groups}`, filters && `where ${filters}`].filter(Boolean).join(', ');
}
