import { useState } from 'react';
import { type Answer, broughtIn, findSources } from '../lib/sources';
import type { SourceTable } from '../samples/sources';
import { usePortal } from '../state';
import type { Table } from '../types';
import { count } from './format';
import { NoTool } from './NoTool';
import { SelectField, Tick } from './parts';

/** The databases that cannot be read now, or all of them. Nothing when each one answers. */
export function AwayDatabases() {
  const { catalog, away } = usePortal();
  if (away('sources')) return <NoTool part="sources">the tables of the company systems.</NoTool>;
  return catalog?.databases?.map(
    ({ system, away: reason }) =>
      reason && (
        <p key={system} className="notice warn">
          {system}: cannot be read now. {reason} Its tables can be missing here.
        </p>
      ),
  );
}

/** Above the columns of a source table: what the names say, and what they do not. */
export function SourceColumnsNote({ table }: { table: Table }) {
  const { has, catalog } = usePortal();
  if (!catalog) return null;
  if (!has('sources')) return <NoTool part="sources">the full list of columns of this table.</NoTool>;
  // Without a type, only a pipeline mentions the column.
  if (table.columns.some((column) => column.stored)) {
    const guessed = table.columns.some((column) => column.soundsPersonal && !column.personal);
    return (
      <p className="quiet">
        The portal reads the names and types from the database, and no rows.
        {guessed && ' “Sounds personal” is a guess from the name of a column. A person decides.'}
      </p>
    );
  }
  const away = catalog.databases?.find(({ system }) => system === table.system)?.away;
  return away ? (
    <p className="notice warn">Cannot be read now. {away} Missing here: the full list of columns.</p>
  ) : (
    <p className="notice warn">The database does not show this table. It may have a new name, or be gone.</p>
  );
}

interface ChooseProps {
  sources: SourceTable[];
  chosen: string;
  onChoose: (source: SourceTable) => void;
}
/** The tables of the source databases: first the ones that nobody brought in. */
export function ChooseTable({ sources, chosen, onChoose }: ChooseProps) {
  const { tables, has, catalog } = usePortal();
  const complete = has('sources') && !catalog?.databases?.some((database) => database.away);
  const [text, setText] = useState('');
  const found = findSources(sources, text);
  const here = found.flatMap((source) => {
    const table = broughtIn(source.name, tables);
    return table ? [{ source, table }] : [];
  });
  const missing = found.filter((source) => tables.get(source.name)?.notBroughtIn);
  const systems = [...new Set(missing.map((source) => source.system))];
  return (
    <>
      <AwayDatabases />
      {sources.length > 0 && (
        <input
          type="search"
          aria-label="Search the tables of the company systems"
          placeholder="Find a table or a column"
          value={text}
          onChange={(event) => setText(event.target.value)}
        />
      )}
      {systems.map((system) => (
        <fieldset key={system} className="options">
          <legend>{system}</legend>
          {missing
            .filter((source) => source.system === system)
            .map((source) => {
              const guessed = source.columns.filter((column) => column.soundsPersonal).length;
              return (
                <label key={source.name}>
                  <input
                    type="radio"
                    name="source"
                    checked={chosen === source.name}
                    onChange={() => onChoose(source)}
                  />
                  <span>
                    {source.title} <code>{tables.get(source.name)?.name}</code>
                  </span>
                  <small>
                    {source.meaning && `${source.meaning} `}
                    {count(source.columns.length, 'column')}
                    {guessed > 0 && `, ${guessed} may be personal`}
                  </small>
                </label>
              );
            })}
        </fieldset>
      ))}
      {text && missing.length === 0 && <p>No other table found for “{text}”.</p>}
      {!text && complete && missing.length === 0 && <p>Every table that we can see is here already.</p>}
      {here.length > 0 && (
        <div className="options">
          <details open={text !== ''}>
            <summary>Already in the platform ({here.length})</summary>
            {here.map(({ source, table }) => (
              <p key={source.name}>
                <a href={`#table-${table.id}`}>{table.title}</a>
                <small>
                  From <code>{tables.get(source.name)?.name}</code>, {source.system}
                </small>
              </p>
            ))}
          </details>
        </div>
      )}
    </>
  );
}

const ANSWERS = [
  { value: 'not personal', label: 'Keep it: not about a person' },
  { value: 'mask', label: 'Personal: mask it (a•••)' },
  { value: 'keep', label: 'Personal: readable, with access control' },
  { value: 'leave out', label: 'Leave out' },
] as const;

interface ColumnsProps {
  source: SourceTable;
  answers: Record<string, Answer>;
  onAnswer: (column: string, answer: Answer) => void;
  looked: boolean;
  onLooked: (looked: boolean) => void;
}
/** The portal only proposes what may be personal. Somebody looks at each column and says so. */
export const ChooseColumns = ({ source, answers, onAnswer, looked, onLooked }: ColumnsProps) => (
  <>
    <p>
      Keep what you need. “Sounds personal” is a guess from the name of a column: it can be wrong, and it can
      miss one. You decide.
    </p>
    {source.columns.map((column) => (
      <div key={column.name} className="column">
        <SelectField<Answer>
          label={column.title}
          value={answers[column.name] ?? (column.soundsPersonal ? '' : 'not personal')}
          empty={column.soundsPersonal ? 'Choose…' : undefined}
          hint={[column.soundsPersonal && 'Sounds personal', column.meaning, column.stored]
            .filter(Boolean)
            .join(' · ')}
          options={ANSWERS}
          onChange={(answer) => onAnswer(column.name, answer)}
        />
      </div>
    ))}
    <Tick checked={looked} onChange={onLooked}>
      I looked at every column. Those that I did not mark as personal say nothing about a person.
    </Tick>
  </>
);
