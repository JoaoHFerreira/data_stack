import type { Tables } from '../lib/engine';
import { choicesFor } from '../lib/recipe';
import type { Recipe, Ref, Table, Value } from '../types';
import { SelectField } from './parts';
import { OnlyWhere, SplitBy, WhichNumbers } from './QuestionFields';

interface Props {
  recipe: Recipe;
  tables: Tables;
  onChange: (part: Partial<Recipe>) => void;
}

export function AskWhat({
  recipe,
  tables,
  onChange,
  starts,
  onStart,
}: Props & { starts: Table[]; onStart: (id: string) => void }) {
  const base = tables.get(recipe.base);
  const { numbers } = choicesFor(recipe.base, tables);
  return (
    <>
      <SelectField
        label="What is your question about?"
        value={recipe.base}
        empty="Choose a table"
        options={starts.map((table) => ({ value: table.id, label: table.title }))}
        onChange={(id) => id && onStart(id)}
        hint={base?.meaning}
      />
      {base && (
        <WhichNumbers
          recipe={recipe}
          tables={tables}
          onChange={onChange}
          choices={[
            { operation: 'count' },
            ...numbers.flatMap((column) =>
              (['sum', 'average'] as const).map((operation) => ({
                operation,
                column: `${recipe.base}.${column.name}`,
              })),
            ),
          ]}
        />
      )}
    </>
  );
}

export function SplitAndFilter({
  recipe,
  tables,
  onChange,
  valuesOf,
}: Props & { valuesOf: (ref: Ref) => Value[] | undefined }) {
  const { numbers, labels } = choicesFor(recipe.base, tables);
  return (
    <>
      <SplitBy
        recipe={recipe}
        tables={tables}
        onChange={onChange}
        choices={labels}
        hint="Names in brackets come from another table. We connect it for you, and no row is counted twice."
      />
      <OnlyWhere
        recipe={recipe}
        tables={tables}
        onChange={onChange}
        valuesOf={valuesOf}
        choices={[
          ...labels,
          ...numbers
            .map((column) => ({ ref: `${recipe.base}.${column.name}`, label: column.title, column }))
            .filter(({ ref }) => !labels.some((label) => label.ref === ref)),
        ]}
      />
    </>
  );
}
