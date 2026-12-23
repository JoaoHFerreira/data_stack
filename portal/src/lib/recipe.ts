import type { Column, Recipe } from '../types';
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
      ({ name, type, key, personal }) => type !== 'money' && !key && !isId(name) && !personal,
    );
    return (usable ?? []).map((column) => ({
      ref: `${id}.${column.name}`,
      column,
      label: id === base ? column.title : `${column.title} (${table?.title})`,
    }));
  });
  return { numbers, labels };
}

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
