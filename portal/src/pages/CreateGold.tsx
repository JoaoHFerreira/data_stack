import { recipeColumns, rowsOf, run, splitRef, toSql } from '../lib/engine';
import { slug, tableId } from '../lib/pipeline';
import { recipeOf, recipeText } from '../lib/recipe';
import { DOMAINS, goldTable, TEAMS } from '../samples/catalog';
import { go, usePortal, useStored } from '../state';
import { REFRESHES, type Recipe, type Refresh } from '../types';
import { count } from '../ui/format';
import { AskWhat, SplitAndFilter } from '../ui/GoldFields';
import { Bars, Code, DataTable, SelectField, TextField } from '../ui/parts';
import { Wizard } from '../ui/Wizard';

interface Draft {
  step: number;
  recipe: Recipe;
  title: string;
  meaning: string;
  owner: string;
  refresh: Refresh;
}
const EMPTY: Draft = {
  step: 0,
  recipe: recipeOf(''),
  title: '',
  meaning: '',
  owner: '',
  refresh: 'Every day',
};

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
  const sentence = base ? recipeText(recipe, tables) : '';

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
          body: <AskWhat starts={starts} recipe={recipe} tables={tables} onStart={restart} onChange={edit} />,
        },
        {
          title: 'Split and filter',
          body: <SplitAndFilter recipe={recipe} tables={tables} onChange={edit} valuesOf={valuesOf} />,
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
