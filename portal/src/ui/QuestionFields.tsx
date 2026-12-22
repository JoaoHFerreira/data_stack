import { columnOf, groupName, measureTitle, type Tables } from '../lib/engine';
import type { Column, Filter, Group, Measure, Period, Recipe, Ref, Value } from '../types';
import { SelectField, Tick } from './parts';

/** A column that a person may split or filter by. */
export interface Choice {
  ref: Ref;
  label: string;
  column: Column;
}
interface Props {
  recipe: Recipe;
  tables: Tables;
  onChange: (part: Partial<Recipe>) => void;
}

const same = (a: Measure, b: Measure) => a.operation === b.operation && a.column === b.column;

export const WhichNumbers = ({ recipe, tables, onChange, choices }: Props & { choices: Measure[] }) => (
  <fieldset>
    <legend>Which numbers?</legend>
    {choices.map((measure) => (
      <Tick
        key={`${measure.operation} ${measure.column}`}
        checked={recipe.measures.some((item) => same(item, measure))}
        onChange={(on) =>
          onChange({
            measures: on
              ? [...recipe.measures, measure]
              : recipe.measures.filter((item) => !same(item, measure)),
          })
        }
      >
        {measureTitle(measure, recipe, tables)}
      </Tick>
    ))}
  </fieldset>
);

/** A date is split per month first. A column that is a month already has no smaller or larger step. */
export const newGroup = (ref: Ref, tables: Tables): Group => {
  const column = columnOf(ref, tables);
  return { column: ref, ...(column?.type === 'date' && column.name !== 'month' && { by: 'month' }) };
};

export function SplitBy({
  recipe,
  tables,
  onChange,
  choices,
  hint,
}: Props & { choices: Choice[]; hint?: string }) {
  const { groups } = recipe;
  const taken = new Set(groups.map((group) => groupName({ column: group.column }, tables)));
  const free = choices.filter(({ ref }) => !taken.has(groupName({ column: ref }, tables)));
  const set = (index: number, by: Period) =>
    onChange({ groups: groups.map((group, i) => (i === index ? { ...group, by } : group)) });
  return (
    <fieldset>
      <legend>Split by</legend>
      {groups.map((group, index) => {
        const title = columnOf(group.column, tables)?.title ?? '';
        return (
          <div key={group.column} className="line">
            <span>{title}</span>
            {group.by && (
              <select
                aria-label={`${title}: how long is one step`}
                value={group.by}
                onChange={(event) => set(index, event.target.value as Period)}
              >
                <option value="day">per day</option>
                <option value="week">per week</option>
                <option value="month">per month</option>
              </select>
            )}
            <button
              type="button"
              className="link"
              aria-label={`Remove ${title}`}
              onClick={() => onChange({ groups: groups.filter((_, i) => i !== index) })}
            >
              Remove
            </button>
          </div>
        );
      })}
      <SelectField
        label="Add a split"
        value=""
        empty="Choose, for example a date or a country"
        options={free.map(({ ref, label }) => ({ value: ref, label }))}
        onChange={(ref) => ref && onChange({ groups: [...groups, newGroup(ref, tables)] })}
        hint={hint}
      />
    </fieldset>
  );
}

export function OnlyWhere({
  recipe,
  tables,
  onChange,
  choices,
  valuesOf,
}: Props & {
  choices: Choice[];
  /** What a name can be. Undefined: not known yet, or too many to list. */
  valuesOf: (ref: Ref) => Value[] | undefined;
}) {
  const { filters } = recipe;
  const set = (index: number, part: Partial<Filter>) =>
    onChange({ filters: filters.map((filter, i) => (i === index ? { ...filter, ...part } : filter)) });
  const newFilter = (ref: Ref): Filter => ({
    column: ref,
    is: columnOf(ref, tables)?.type === 'text' ? 'is' : 'at least',
    value: String(valuesOf(ref)?.[0] ?? ''),
  });
  return (
    <fieldset>
      <legend>Only count rows where</legend>
      {filters.map((filter, index) => {
        const column = columnOf(filter.column, tables);
        const title = column?.title ?? '';
        const values = column?.type === 'text' ? valuesOf(filter.column) : undefined;
        return (
          <div key={index} className="line">
            <span>{title}</span>
            <select
              aria-label={`${title}: compare`}
              value={filter.is}
              onChange={(event) => set(index, { is: event.target.value as Filter['is'] })}
            >
              {(column?.type === 'text' ? ['is', 'is not'] : ['at least', 'at most', 'is']).map((option) => (
                <option key={option}>{option}</option>
              ))}
            </select>
            {values ? (
              <select
                aria-label={`${title}: value`}
                value={filter.value}
                onChange={(event) => set(index, { value: event.target.value })}
              >
                {!filter.value && <option value="">Choose</option>}
                {values.map((value) => (
                  <option key={String(value)}>{String(value)}</option>
                ))}
              </select>
            ) : (
              <input
                aria-label={`${title}: value`}
                type={column?.type === 'text' ? 'text' : column?.type === 'date' ? 'date' : 'number'}
                value={filter.value}
                onChange={(event) => set(index, { value: event.target.value })}
              />
            )}
            <button
              type="button"
              className="link"
              aria-label={`Remove the filter on ${title}`}
              onClick={() => onChange({ filters: filters.filter((_, i) => i !== index) })}
            >
              Remove
            </button>
          </div>
        );
      })}
      <SelectField
        label="Add a filter"
        value=""
        empty="Choose a column"
        options={choices.map(({ ref, label }) => ({ value: ref, label }))}
        onChange={(ref) => ref && onChange({ filters: [...filters, newFilter(ref)] })}
      />
    </fieldset>
  );
}
