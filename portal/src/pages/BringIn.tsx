import { sameRule } from '../lib/pipeline';
import { type BringInChoice, bringIn, keptOf, nameProblem, plainName } from '../lib/request';
import { broughtIn, databaseTables, decided, rulesThatStartOff } from '../lib/sources';
import type { SourceTable } from '../samples/sources';
import { go, usePortal, useStored } from '../state';
import { count } from '../ui/format';
import { ColumnsPreview, RuleTicks, WhenFields } from '../ui/PipelineFields';
import { PlaceFields, usePlace } from '../ui/PlaceFields';
import { TextField } from '../ui/parts';
import { SendRequest, useSending } from '../ui/SendRequest';
import { ChooseColumns, ChooseTable } from '../ui/Sources';
import { Wizard } from '../ui/Wizard';

interface Draft extends BringInChoice {
  step: number;
  source: string;
  /** Somebody looked at every column. */
  looked: boolean;
}
const EMPTY: Draft = {
  ...{ step: 0, source: '', looked: false, answers: {}, meanings: {}, off: [] },
  ...{ refresh: 'Every day', readyBy: '06:00', owner: '', domain: '', name: '', meaning: '' },
};
const LAST_STEP = 4;

/** Bring in a table of a company system, for real: the request becomes files that a person reviews. */
export function BringIn({ start }: { start: string }) {
  const { tables } = usePortal();
  const sources = databaseTables(tables);
  const begin = (source: SourceTable): Draft => ({
    ...EMPTY,
    source: source.name,
    name: plainName(tables.get(source.name)?.name ?? ''),
    meaning: source.meaning,
    off: rulesThatStartOff(source.columns),
  });
  const wanted = sources.find(({ name }) => name === start);
  const [saved, setDraft] = useStored<Draft>('draft-bring-in', EMPTY);
  // A link to another table starts a new draft; the same link continues the old one.
  const draft = wanted && saved.source !== wanted.name ? begin(wanted) : saved;
  const change = (part: Partial<Draft>) => setDraft({ ...draft, ...part });

  const source = sources.find(({ name }) => name === draft.source);
  const existing = source && broughtIn(source.name, tables);
  const place = usePlace(draft);
  const { kept, open, suggested } = source
    ? keptOf(source, draft.answers)
    : { kept: [], open: [], suggested: [] };
  const rules = suggested.filter((rule) => !draft.off.some((off) => sameRule(off, rule)));
  const titleOf = (name: string) => source?.columns.find((column) => column.name === name)?.title ?? name;
  const request = source && !existing ? bringIn(source, { ...draft, ...place }) : undefined;
  const sending = useSending(request, draft.step === LAST_STEP, () => setDraft(EMPTY));

  return (
    <Wizard
      title="Bring data in"
      intro="A pipeline copies a table, cleans it and keeps it up to date."
      step={draft.step}
      onStep={(step) => change({ step })}
      onReset={() => {
        setDraft(EMPTY);
        go('create-pipeline');
      }}
      sendLabel="Send for review"
      sendOff={sending.off}
      onSend={sending.send}
      previewTitle="What you will get"
      steps={[
        {
          title: 'Choose data',
          problem:
            (!source && 'Choose a table.') ||
            (existing && `${source.title} is already in the platform. Choose another one.`),
          body: (
            <>
              <ChooseTable
                sources={sources}
                chosen={draft.source}
                onChoose={(item) => {
                  setDraft(begin(item));
                  // The address follows the choice, so that a link and the screen never disagree.
                  go(`create-pipeline-${item.name}`);
                }}
              />
              <p>
                Do you have a CSV file? It cannot be sent for real yet.{' '}
                <a href="#create-pipeline-file">Try it with the sample</a>
              </p>
              <p>
                Not in this list? <a href="#create-table">Ask for a new source</a>
              </p>
            </>
          ),
        },
        {
          title: 'Columns',
          problem:
            (kept.length === 0 && 'Keep at least one column.') ||
            (open.length > 0 &&
              `Decide what happens with ${open.map(({ title }) => title).join(', ')}. It may be personal data.`) ||
            (!draft.looked && 'Look at every column, and say so below the list.'),
          body: source && (
            <ChooseColumns
              source={source}
              answers={draft.answers}
              onAnswer={(name, answer) =>
                change({ answers: { ...draft.answers, [name]: answer }, looked: false })
              }
              meanings={{
                of: draft.meanings,
                onChange: (name, meaning) => change({ meanings: { ...draft.meanings, [name]: meaning } }),
              }}
              looked={draft.looked}
              onLooked={(looked) => change({ looked })}
            />
          ),
        },
        {
          title: 'Rules',
          body: (
            <>
              <p>
                Rows that break a rule are set aside for the owner to see. They are not deleted. When more
                than 1 in 100 rows break a rule, the run stops, and the table keeps the data of the last good
                run.
              </p>
              <p>
                These rules come from the names and types. The portal does not see the rows of a database, so
                it cannot say how many break one.
              </p>
              <RuleTicks
                suggested={suggested}
                off={draft.off}
                onChange={(off) => change({ off })}
                titleOf={titleOf}
                noteOf={() => 'On'}
              />
            </>
          ),
        },
        {
          title: 'Name, time and owner',
          problem:
            place.problem ||
            nameProblem({ ...draft, ...place }, ['bronze', 'silver'], tables) ||
            (!draft.meaning.trim() && 'Write what one row means. Other people will read it.'),
          body: (
            <>
              <TextField
                label="Name of the new table"
                value={draft.name}
                onChange={(name) => change({ name })}
                hint="Small letters, digits and _. It cannot change later without a new table."
              />
              <TextField
                label="What does one row mean?"
                value={draft.meaning}
                onChange={(meaning) => change({ meaning })}
                long
              />
              <WhenFields refresh={draft.refresh} readyBy={draft.readyBy} onChange={change} />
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
                  <b>{draft.name}</b> from {source?.title}, {source?.system}
                </li>
                <li>
                  {count(kept.length, 'column')}
                  {source &&
                    kept.length < source.columns.length &&
                    `, ${source.columns.length - kept.length} left out`}
                  , {count(rules.length, 'rule')}
                </li>
                <li>
                  {draft.refresh}
                  {draft.refresh === 'Every day' && `, ready at ${draft.readyBy} UTC`}
                </li>
              </ul>
              <SendRequest state={sending} />
            </>
          ),
        },
      ]}
      preview={
        source && !existing ? (
          <ColumnsPreview
            source={source}
            clean={{
              columns: kept.map((column) => ({ ...decided(column, draft.answers[column.name]), from: [] })),
            }}
            open={open.map((column) => column.name)}
          />
        ) : (
          <p>Choose a table and its columns appear here.</p>
        )
      }
    />
  );
}
