import {
  columnOf,
  groupName,
  groupTitle,
  lookups,
  lowerFirst,
  measureTitle,
  recipeColumns,
  rowsOf,
  run,
  splitRef,
  toSql,
} from '../lib/engine';
import { slug, tableId } from '../lib/pipeline';
import { DOMAINS, goldTable, TEAMS } from '../samples/catalog';
import { go, usePortal, useStored } from '../state';
import {
  type Filter,
  type Group,
  type Measure,
  type Period,
  REFRESHES,
  type Recipe,
  type Refresh,
} from '../types';
import { count, show } from '../ui/format';
import { Bars, Code, DataTable, SelectField, TextField, Tick } from '../ui/parts';
import { Wizard } from '../ui/Wizard';

interface Draft {
  step: number;
  recipe: Recipe;
  title: string;
  meaning: string;
  owner: string;
  refresh: Refresh;
}
const recipeOf = (base: string): Recipe => ({
  base,
  measures: base ? [{ operation: 'count' }] : [],
  groups: [],
  filters: [],
});
const EMPTY: Draft = {
  step: 0,
  recipe: recipeOf(''),
  title: '',
  meaning: '',
  owner: '',
  refresh: 'Every day',
};

const same = (a: Measure, b: Measure) => a.operation === b.operation && a.column === b.column;
const isId = (name: string) => name === 'id' || name.endsWith('_id');

export function CreateGold({ start }: { start: string }) {
  const { tables, send, role } = usePortal();
  const [saved, setDraft] = useStored<Draft>('draft-gold', EMPTY);
  const starts = [...tables.values()].filter((table) => table.layer === 'silver' && !table.requested);
  const wanted = starts.some((table) => table.id === start) ? start : '';
  const fresh = (base: string): Draft => ({
    ...EMPTY,
    recipe: recipeOf(base),
    owner: tables.get(base)?.owner ?? '',
  });
  // The table of a draft can be gone, for example after its request was cancelled.
  const known = tables.has(saved.recipe.base) || !saved.recipe.base ? saved : EMPTY;
  const draft = wanted && known.recipe.base !== wanted ? fresh(wanted) : known;
  // The address follows the choice, so that a link and the screen never disagree.
  const restart = (id: string) => {
    setDraft(fresh(id));
    go(`create-gold-${id}`);
  };
  const { recipe } = draft;
  const change = (part: Partial<Draft>) => setDraft({ ...draft, ...part });
  const edit = (part: Partial<Recipe>) => change({ recipe: { ...recipe, ...part } });

  const base = tables.get(recipe.base);
  const numbers =
    base?.columns.filter(
      ({ name, type, key }) => (type === 'number' || type === 'money') && !key && !isId(name),
    ) ?? [];
  // Personal columns are not offered: a table for everybody must not name a person.
  const labels = base
    ? [...lookups(recipe.base, tables).keys()].flatMap((id) => {
        const table = tables.get(id);
        const usable = table?.columns.filter(
          ({ name, type, key, personal }) => type !== 'money' && !key && !isId(name) && !personal,
        );
        return (usable ?? []).map((column) => ({
          ref: `${id}.${column.name}`,
          column,
          table: table?.title ?? '',
        }));
      })
    : [];
  const taken = new Set(recipe.groups.map((group) => groupName({ column: group.column }, tables)));
  const freeLabels = labels.filter(({ ref }) => !taken.has(groupName({ column: ref }, tables)));
  const labelOption = ({ ref, column, table }: (typeof labels)[number]) => ({
    value: ref,
    label: table === base?.title ? column.title : `${column.title} (${table})`,
  });
  const valuesOf = (ref: string) => {
    const [id, name] = splitRef(ref);
    const table = tables.get(id);
    return [...new Set((table ? rowsOf(table, tables) : []).flatMap((row) => row[name] ?? []))].sort(
      (a, b) => (typeof a === 'number' && typeof b === 'number' ? a - b : String(a).localeCompare(String(b))),
    );
  };

  const columns = base ? recipeColumns(recipe, tables) : [];
  const { rows } = base ? run(recipe, tables) : { rows: [] };
  const name = slug(draft.title);
  const about = {
    name,
    title: draft.title.trim(),
    domain: DOMAINS[TEAMS.indexOf(draft.owner)] ?? '',
    owner: draft.owner,
    meaning: draft.meaning.trim(),
    refresh: draft.refresh,
    readyBy: '07:00',
  };
  const sentence = base
    ? [
        recipe.measures
          .map((measure, index) => (index ? lowerFirst : String)(measureTitle(measure, recipe, tables)))
          .join(' and '),
        recipe.groups.length
          ? `by ${recipe.groups.map((group) => lowerFirst(groupTitle(group, tables))).join(' and ')}`
          : '',
        recipe.filters.length
          ? `where ${recipe.filters.map((f) => `${lowerFirst(columnOf(f.column, tables)?.title ?? '')} ${f.is} ${show(f.value, columnOf(f.column, tables)?.type === 'date' ? 'date' : 'text')}`).join(' and ')}`
          : '',
      ]
        .filter(Boolean)
        .join(', ')
    : '';

  const setGroup = (index: number, part: Partial<Group>) =>
    edit({ groups: recipe.groups.map((group, i) => (i === index ? { ...group, ...part } : group)) });
  const setFilter = (index: number, part: Partial<Filter>) =>
    edit({ filters: recipe.filters.map((filter, i) => (i === index ? { ...filter, ...part } : filter)) });
  const newColumn = (ref: string) => ({
    column: ref,
    ...(columnOf(ref, tables)?.type === 'date' && { by: 'month' as Period }),
  });
  const newFilter = (ref: string): Filter => ({
    column: ref,
    is: columnOf(ref, tables)?.type === 'text' ? 'is' : 'at least',
    value: String(valuesOf(ref)[0] ?? ''),
  });

  const submit = () => {
    send({
      kind: 'gold',
      title: `Gold table: ${about.title}`,
      detail: [sentence, `${draft.refresh}, owner: ${draft.owner}`],
      checks: [
        { text: 'It has an owner', ok: true },
        { text: 'It says what the numbers mean', ok: true },
        { text: 'It names no person', ok: true },
        { text: 'No row is counted twice', ok: true },
      ],
      tables: [goldTable(recipe, about, tables)],
    });
    setDraft(EMPTY);
  };

  return (
    <Wizard
      title="Combine tables"
      intro="Choose what to count and how to split it. You see the result while you choose."
      step={draft.step}
      onStep={(step) => change({ step })}
      onReset={() => {
        setDraft(EMPTY);
        go('create-gold');
      }}
      sendLabel="Send for approval"
      onSend={submit}
      previewTitle={sentence || 'Your table'}
      steps={[
        {
          title: 'Numbers',
          problem:
            (!base && 'Choose what to count.') ||
            (recipe.measures.length === 0 && 'Choose at least one number.'),
          body: (
            <>
              <SelectField
                label="What is your question about?"
                value={recipe.base}
                empty="Choose a table"
                options={starts.map((table) => ({ value: table.id, label: table.title }))}
                onChange={(id) => id && restart(id)}
                hint={base?.meaning}
              />
              {base && (
                <fieldset>
                  <legend>Which numbers?</legend>
                  {[
                    { operation: 'count' } as Measure,
                    ...numbers.flatMap((column) =>
                      (['sum', 'average'] as const).map((operation) => ({
                        operation,
                        column: `${recipe.base}.${column.name}`,
                      })),
                    ),
                  ].map((measure) => (
                    <Tick
                      key={`${measure.operation} ${measure.column}`}
                      checked={recipe.measures.some((item) => same(item, measure))}
                      onChange={(on) =>
                        edit({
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
              )}
            </>
          ),
        },
        {
          title: 'Split and filter',
          body: (
            <>
              <fieldset>
                <legend>Split by</legend>
                {recipe.groups.map((group, index) => {
                  const title = columnOf(group.column, tables)?.title ?? '';
                  return (
                    <div key={group.column} className="line">
                      <span>{title}</span>
                      {group.by && (
                        <select
                          aria-label={`${title}: how long is one step`}
                          value={group.by}
                          onChange={(event) => setGroup(index, { by: event.target.value as Period })}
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
                        onClick={() => edit({ groups: recipe.groups.filter((_, i) => i !== index) })}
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
                  options={freeLabels.map(labelOption)}
                  onChange={(ref) => ref && edit({ groups: [...recipe.groups, newColumn(ref)] })}
                  hint="Names in brackets come from another table. We connect it for you, and no row is counted twice."
                />
              </fieldset>
              <fieldset>
                <legend>Only count rows where</legend>
                {recipe.filters.map((filter, index) => {
                  const column = columnOf(filter.column, tables);
                  const title = column?.title ?? '';
                  return (
                    <div key={index} className="line">
                      <span>{title}</span>
                      <select
                        aria-label={`${title}: compare`}
                        value={filter.is}
                        onChange={(event) => setFilter(index, { is: event.target.value as Filter['is'] })}
                      >
                        {(column?.type === 'text' ? ['is', 'is not'] : ['at least', 'at most', 'is']).map(
                          (option) => (
                            <option key={option}>{option}</option>
                          ),
                        )}
                      </select>
                      {column?.type === 'text' ? (
                        <select
                          aria-label={`${title}: value`}
                          value={filter.value}
                          onChange={(event) => setFilter(index, { value: event.target.value })}
                        >
                          {valuesOf(filter.column).map((value) => (
                            <option key={String(value)}>{String(value)}</option>
                          ))}
                        </select>
                      ) : (
                        <input
                          aria-label={`${title}: value`}
                          type={column?.type === 'date' ? 'date' : 'number'}
                          value={filter.value}
                          onChange={(event) => setFilter(index, { value: event.target.value })}
                        />
                      )}
                      <button
                        type="button"
                        className="link"
                        aria-label={`Remove the filter on ${title}`}
                        onClick={() => edit({ filters: recipe.filters.filter((_, i) => i !== index) })}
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
                  options={[
                    ...labels.map(labelOption),
                    ...numbers
                      .filter((column) => column.type === 'money')
                      .map((column) => ({ value: `${recipe.base}.${column.name}`, label: column.title })),
                  ]}
                  onChange={(ref) => ref && edit({ filters: [...recipe.filters, newFilter(ref)] })}
                />
              </fieldset>
            </>
          ),
          problem:
            recipe.filters.some((filter) => filter.value === '') && 'Give each filter a value, or remove it.',
        },
        {
          title: 'Name and owner',
          problem:
            (!name && 'Give the table a name.') ||
            (tables.has(tableId('gold', name)) &&
              `There is already a table called ${draft.title.trim()}. Choose another name.`) ||
            (!draft.meaning.trim() && 'Write what the numbers mean. Other people will use them.') ||
            (!draft.owner && 'Choose the team that owns it.'),
          body: (
            <>
              <TextField
                label="Name"
                value={draft.title}
                onChange={(title) => change({ title })}
                placeholder="For example: Monthly sales per country"
              />
              <TextField
                label="What do the numbers mean?"
                value={draft.meaning}
                onChange={(meaning) => change({ meaning })}
                hint="Say what is counted and what is not."
                long
              />
              <SelectField
                label="Who owns it?"
                value={draft.owner}
                options={TEAMS}
                empty="Choose a team"
                onChange={(owner) => change({ owner })}
                hint="They approve it, and hear when it breaks."
              />
              <SelectField
                label="How often do you need new numbers?"
                value={draft.refresh}
                options={REFRESHES}
                onChange={(refresh) => change({ refresh })}
              />
            </>
          ),
        },
        {
          title: 'Send',
          body: (
            <>
              <p>
                {draft.owner} gets this request and decides. When it is ready, everybody finds it under Data.
              </p>
              <ul className="summary">
                <li>
                  <b>{draft.title}</b>
                </li>
                <li>{draft.meaning}</li>
                <li>{sentence}</li>
                <li>{draft.refresh}</li>
              </ul>
            </>
          ),
        },
      ]}
      preview={
        base && recipe.measures.length > 0 ? (
          <>
            {rows.length === 0 ? (
              <p>No row passes these filters.</p>
            ) : (
              <>
                {recipe.groups.length > 0 && (
                  <Bars
                    labels={columns.slice(0, recipe.groups.length)}
                    value={columns[recipe.groups.length] as (typeof columns)[number]}
                    rows={rows}
                  />
                )}
                <DataTable caption={draft.title || 'Result'} columns={columns} rows={rows} limit={6} />
                {rows.length > 1000 && <p>{count(rows.length, 'row')} is a lot. Split by less.</p>}
              </>
            )}
            <details open={role !== 'business'}>
              <summary>The same in SQL</summary>
              <Code>{toSql(recipe, tables)}</Code>
            </details>
          </>
        ) : (
          <p>Choose a table and a number, and the result appears here.</p>
        )
      }
    />
  );
}
