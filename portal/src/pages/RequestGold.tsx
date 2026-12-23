import { recipeColumns } from '../lib/engine';
import { recipeOf, recipeText, splitProblem } from '../lib/recipe';
import { buildGold, cleanTables, nameProblem, plainName } from '../lib/request';
import { go, usePortal, useStored } from '../state';
import type { Column, Recipe } from '../types';
import { AskWhat, SplitAndFilter } from '../ui/GoldFields';
import { PlaceFields, usePlace } from '../ui/PlaceFields';
import { TextField } from '../ui/parts';
import { SendRequest, useSending } from '../ui/SendRequest';
import { Wizard } from '../ui/Wizard';

interface Draft {
  step: number;
  recipe: Recipe;
  title: string;
  meaning: string;
  owner: string;
  domain: string;
}
const EMPTY: Draft = { step: 0, recipe: recipeOf(''), title: '', meaning: '', owner: '', domain: '' };
const LAST_STEP = 3;

const Result = ({ columns }: { columns: Column[] }) => (
  <>
    <ul className="summary">
      {columns.map((column) => (
        <li key={column.name}>{column.title}</li>
      ))}
    </ul>
    <p className="quiet">These are the columns. The numbers are there after the first run.</p>
  </>
);

/** Combine clean tables of the platform, for real: the request becomes files that a person reviews. */
export function RequestGold({ start }: { start: string }) {
  const portal = usePortal();
  const tables = cleanTables(portal.tables);
  const [saved, setDraft] = useStored<Draft>('draft-build-gold', EMPTY);
  const fresh = (base: string): Draft => {
    const table = tables.get(base);
    return {
      ...EMPTY,
      recipe: recipeOf(base),
      owner: table?.owner ?? '',
      domain: table?.path?.split('/')[1] ?? '',
    };
  };
  const wanted = tables.has(start) ? start : '';
  const known = tables.has(saved.recipe.base) || !saved.recipe.base ? saved : EMPTY;
  const draft = wanted && known.recipe.base !== wanted ? fresh(wanted) : known;
  const { recipe } = draft;
  const change = (part: Partial<Draft>) => setDraft({ ...draft, ...part });
  const edit = (part: Partial<Recipe>) => change({ recipe: { ...recipe, ...part } });

  const place = { ...usePlace(draft), name: plainName(draft.title.replaceAll('.', ' ')) };
  const base = tables.get(recipe.base);
  const sentence = base ? recipeText(recipe, tables) : '';
  const request = base ? buildGold(place, draft.meaning, recipe) : undefined;
  const sending = useSending(request, draft.step === LAST_STEP, () => setDraft(EMPTY));

  return (
    <Wizard
      title="Combine tables"
      intro="Choose what to count and how to split it. A person reviews it before it is made."
      step={draft.step}
      onStep={(step) => change({ step })}
      onReset={() => {
        setDraft(EMPTY);
        go('create-gold');
      }}
      sendLabel="Send for review"
      sendOff={sending.off}
      onSend={sending.send}
      previewTitle={sentence || 'Your table'}
      steps={[
        {
          title: 'Numbers',
          problem:
            (!base && 'Choose what to count.') ||
            (recipe.measures.length === 0 && 'Choose at least one number.'),
          body: (
            <>
              <AskWhat
                starts={[...tables.values()]}
                recipe={recipe}
                tables={tables}
                onChange={edit}
                onStart={(id) => {
                  setDraft(fresh(id));
                  go(`create-gold-${id}`);
                }}
              />
              <p className="quiet">
                Here are the clean tables that a pipeline writes and that somebody described. Live tables are
                not here.
              </p>
            </>
          ),
        },
        {
          title: 'Split and filter',
          problem:
            splitProblem(recipe, tables) ||
            (recipe.filters.some((filter) => !filter.value.trim()) &&
              'Give each filter a value, or remove it.'),
          body: (
            <>
              <SplitAndFilter recipe={recipe} tables={tables} onChange={edit} valuesOf={() => undefined} />
              {recipe.filters.length > 0 && (
                <p className="quiet">
                  Write a value exactly as it is stored: the portal does not see the rows, so it cannot check
                  it.
                </p>
              )}
            </>
          ),
        },
        {
          title: 'Name and owner',
          problem:
            place.problem ||
            nameProblem(place, ['gold'], portal.tables) ||
            (!draft.meaning.trim() && 'Write what the numbers mean. Other people will use them.'),
          body: (
            <>
              <TextField
                label="Name"
                value={draft.title}
                onChange={(title) => change({ title })}
                placeholder="For example: Monthly sales per country"
                hint={place.name && `The table is called ${place.name}.`}
              />
              <TextField
                label="What do the numbers mean?"
                value={draft.meaning}
                onChange={(meaning) => change({ meaning })}
                hint="Say what is counted and what is not."
                long
              />
              <PlaceFields {...place} onChange={change} />
            </>
          ),
        },
        {
          title: 'Send',
          body: (
            <>
              <ul className="summary">
                <li>
                  <b>{place.name}</b>: {draft.meaning}
                </li>
                <li>{sentence}</li>
                <li>It is made again each time that the tables it reads are new</li>
              </ul>
              <SendRequest state={sending} />
            </>
          ),
        },
      ]}
      preview={
        base && recipe.measures.length > 0 ? (
          <Result columns={recipeColumns(recipe, tables)} />
        ) : (
          <p>Choose a table and a number, and the columns appear here.</p>
        )
      }
    />
  );
}
