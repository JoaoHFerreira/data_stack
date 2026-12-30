import { canGive, needsCurrency, splitsFor } from '../lib/apis';
import { plainName } from '../lib/request';
import { go, usePortal, useStored } from '../state';
import type { GiveData, Table } from '../types';
import { SelectField, TextField, Tick } from '../ui/parts';
import { SendRequest, useSending } from '../ui/SendRequest';
import { Wizard } from '../ui/Wizard';

interface Draft {
  step: number;
  table: string;
  numbers: string[];
  splitBy: string[];
  title: string;
  meaning: string;
  owner: string;
  purpose: string;
}
const EMPTY: Draft = {
  ...{ step: 0, table: '', numbers: [], splitBy: [] },
  ...{ title: '', meaning: '', owner: '', purpose: '' },
};
const LAST_STEP = 3;
const AFTER =
  'That person reviews the file and merges it. Then the API has a page under Data. It answers only on the computer where somebody starts it: no other application can use it, because there are no keys yet.';
const toggle = (list: string[], item: string, on: boolean) =>
  on ? [...list, item] : list.filter((other) => other !== item);
const domainOf = (table: Table | undefined) => table?.path?.split('/')[1] ?? '';

/** A new API, for real: the request becomes one file that a person reviews. */
export function RequestApi({ start }: { start: string }) {
  const { tables, catalog } = usePortal();
  const choices = [...tables.values()].filter(canGive);
  const [saved, setDraft] = useStored<Draft>('draft-give-data', EMPTY);
  const fresh = (id: string): Draft => ({ ...EMPTY, table: id, owner: tables.get(id)?.owner ?? '' });
  const isChoice = (id: string) => choices.some((table) => table.id === id);
  const known = isChoice(saved.table) || !saved.table ? saved : EMPTY;
  const draft = isChoice(start) && known.table !== start ? fresh(start) : known;
  const change = (part: Partial<Draft>) => setDraft({ ...draft, ...part });

  const table = tables.get(draft.table);
  // A number can be gone since the choice was kept, and with it a way to split.
  const numbers = (table?.numbers ?? []).filter(({ name }) => draft.numbers.includes(name));
  const splits = table ? splitsFor(table, draft.numbers) : [];
  const chosen = splits.filter(({ name }) => draft.splitBy.includes(name));
  const names = { numbers: numbers.map(({ name }) => name), splitBy: chosen.map(({ name }) => name) };
  const domain = domainOf(table);
  const name = plainName(draft.title.replaceAll('.', ' '));
  const taken = (catalog?.apis ?? []).some((api) => api.name === `${domain}/${name}`);
  const request: GiveData | undefined = table && {
    ...{ version: 1, kind: 'give-data', table: table.id, domain, name },
    ...{ title: draft.title.trim(), meaning: draft.meaning.trim(), owner: draft.owner },
    ...{ ...names, purpose: draft.purpose.trim() },
  };
  const sending = useSending(request, draft.step === LAST_STEP, () => setDraft(EMPTY));

  return (
    <Wizard
      title="Give data to an app"
      intro="An API lets a program ask for numbers that already have one meaning. A person reviews it before it exists."
      step={draft.step}
      onStep={(step) => change({ step })}
      onReset={() => {
        setDraft(EMPTY);
        go('create-api');
      }}
      sendLabel="Send for review"
      sendOff={sending.off}
      onSend={sending.send}
      previewTitle="What a program can ask"
      steps={[
        {
          title: 'Numbers',
          problem: (!table && 'Choose a table.') || (!numbers.length && 'Choose at least one number.'),
          body: (
            <>
              <SelectField
                label="Which table?"
                value={draft.table}
                empty="Choose a table"
                options={choices.map(({ id, title }) => ({ value: id, label: title }))}
                onChange={(id) => {
                  setDraft(fresh(id));
                  go(`create-api-${id}`);
                }}
                hint={table?.meaning ?? 'Here are the ready-to-use tables that have shared numbers.'}
              />
              {table && (
                <fieldset>
                  <legend>Which numbers?</legend>
                  {(table.numbers ?? []).map((number) => (
                    <Tick
                      key={number.name}
                      checked={draft.numbers.includes(number.name)}
                      onChange={(on) => change({ numbers: toggle(draft.numbers, number.name, on) })}
                      note={number.meaning}
                    >
                      {number.title}
                    </Tick>
                  ))}
                </fieldset>
              )}
            </>
          ),
        },
        {
          title: 'Split',
          problem:
            (!chosen.length && 'Choose at least one.') ||
            (table &&
              needsCurrency(table, names.numbers, names.splitBy) &&
              'Choose the currency too: amounts in two currencies are never added up.') ||
            (chosen.filter(({ stored }) => stored === 'date').length > 1 && 'Choose only one date.'),
          body: (
            <fieldset>
              <legend>By what may a program split them?</legend>
              <p>It can also limit the answer to one value of these. Choose only what is needed.</p>
              {splits.map((column) => (
                <Tick
                  key={column.name}
                  checked={draft.splitBy.includes(column.name)}
                  onChange={(on) => change({ splitBy: toggle(draft.splitBy, column.name, on) })}
                  note={column.meaning}
                >
                  {column.title}
                </Tick>
              ))}
            </fieldset>
          ),
        },
        {
          title: 'Name and owner',
          problem:
            (!draft.title.trim() && 'Give the API a name.') ||
            (!/^[a-z]/.test(name) && 'Start the name with a letter.') ||
            (taken && 'There is already an API with this name. Choose another one.') ||
            (!draft.meaning.trim() && 'Write what it gives. Other people will use it.') ||
            (!(catalog?.owners ?? []).includes(draft.owner) && 'Choose the team that owns it.') ||
            (!draft.purpose.trim() && 'Say what it is for. The person who reviews it needs that.'),
          body: (
            <>
              <p className="quiet">
                All that you write here becomes public with the files of the platform. Never write the name of
                a person or a customer.
              </p>
              <TextField
                label="Name"
                value={draft.title}
                onChange={(title) => change({ title })}
                placeholder="For example: Sales per country"
                hint={name && `Its address is /data/${domain}/${name}/v1`}
              />
              <TextField
                label="What does it give?"
                value={draft.meaning}
                onChange={(meaning) => change({ meaning })}
              />
              <SelectField
                label="Who owns it?"
                value={draft.owner}
                options={catalog?.owners ?? []}
                empty={draft.owner ? undefined : 'Choose a team'}
                onChange={(owner) => change({ owner })}
                hint="They answer questions about it, and say when it ends."
              />
              <TextField
                label="What is it for?"
                value={draft.purpose}
                onChange={(purpose) => change({ purpose })}
                hint="Which kind of application, and why. It helps the person who reviews it. It is public too, but not in the file."
                long
              />
            </>
          ),
        },
        {
          title: 'Send',
          body: (
            <>
              <ul className="summary">
                <li>
                  <b>{draft.title}</b>: {draft.meaning}
                </li>
                <li>{numbers.map(({ title }) => title).join(', ')}</li>
                <li>Split by: {chosen.map(({ title }) => title).join(', ')}</li>
              </ul>
              <SendRequest state={sending} after={AFTER} />
            </>
          ),
        },
      ]}
      preview={
        numbers.length > 0 ? (
          <>
            <ul className="summary">
              {numbers.map(({ name: key, title, meaning }) => (
                <li key={key}>
                  <b>{title}</b>: {meaning}
                </li>
              ))}
            </ul>
            {chosen.length > 0 && <p>For each: {chosen.map(({ title }) => title).join(', ')}</p>}
          </>
        ) : (
          <p>Choose a table and a number, and they appear here.</p>
        )
      }
    />
  );
}
