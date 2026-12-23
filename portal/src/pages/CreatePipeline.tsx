import { type ChangeEvent, useState } from 'react';
import { readFile } from '../lib/csv';
import { rowsOf } from '../lib/engine';
import {
  applyRules,
  type Privacy,
  pipelineTables,
  ruleText,
  sameRule,
  sourceTable,
  suggestRules,
  tableId,
} from '../lib/pipeline';
import {
  type Answer,
  broughtIn,
  databaseTables,
  decided,
  rulesFor,
  rulesThatStartOff,
  toPrivacy,
} from '../lib/sources';
import { DOMAINS, TEAMS } from '../samples/catalog';
import { SAMPLE_ROWS } from '../samples/rows';
import { SOURCES, type SourceTable } from '../samples/sources';
import { go, usePortal, useStored } from '../state';
import { REFRESHES, type Refresh, type Row, type Rule, type Table } from '../types';
import { count } from '../ui/format';
import { NoTool } from '../ui/NoTool';
import { DataTable, SelectField, TextField, Tick } from '../ui/parts';
import { ChooseColumns, ChooseTable } from '../ui/Sources';
import { Wizard } from '../ui/Wizard';

const MAX_FILE = 1_000_000;

interface Draft {
  step: number;
  source: string;
  file: { source: SourceTable; rows: Row[] } | null;
  /** Only personal columns need an answer; other columns are kept unless somebody leaves them out. */
  privacy: Record<string, Answer>;
  /** For a table of a database: somebody looked at every column. */
  looked?: boolean;
  off: Rule[];
  refresh: Refresh;
  readyBy: string;
  owner: string;
  meaning: string;
}
const EMPTY: Draft = {
  step: 0,
  source: '',
  file: null,
  privacy: {},
  off: [],
  refresh: 'Every day',
  readyBy: '06:00',
  owner: '',
  meaning: '',
};
const fromSource = (source: SourceTable, off: Rule[] = []): Draft => ({
  ...EMPTY,
  off,
  source: source.name,
  owner: source.owner,
  meaning: source.meaning,
});

/** What we know without a look at the rows: which columns arrive, and as what. */
const ColumnsPreview = ({ source, clean, open }: { source: SourceTable; clean: Table; open: string[] }) => (
  <>
    <ol className="mini">
      <li className="source">{source.system}</li>
      <li className="bronze">Raw copy</li>
      <li className="silver">Clean</li>
    </ol>
    <ul className="summary">
      {clean.columns.map((column) => (
        <li key={column.name}>
          <code>{column.name}</code> <small>{column.stored}</small>{' '}
          {open.includes(column.name) && <span className="lock">Sounds personal: you decide</span>}
          {column.personal && (
            <span className="lock">{column.masked ? 'Personal, masked' : 'Personal, readable'}</span>
          )}
        </li>
      ))}
    </ul>
    <p className="quiet">The portal reads only the names of a database, so there are no rows to show.</p>
  </>
);

export function CreatePipeline({ start }: { start: string }) {
  const { tables, send, catalog } = usePortal();
  // With the real catalog the tables are those of the source databases, and nothing is known about their rows.
  const real = catalog !== null;
  const sources = real ? databaseTables(tables) : SOURCES;
  const begin = (source: SourceTable) => fromSource(source, real ? rulesThatStartOff(source.columns) : []);
  const wanted = sources.find(({ name }) => name === (real ? start : tables.get(start)?.name));
  const [saved, setDraft] = useStored<Draft>(real ? 'draft-database' : 'draft-pipeline', EMPTY);
  // A link to another table starts a new draft; the same link continues the old one.
  const draft = wanted && saved.source !== wanted.name ? begin(wanted) : saved;
  const [fileProblem, setFileProblem] = useState('');
  const change = (part: Partial<Draft>) => setDraft({ ...draft, ...part });

  const fromDatabase = real && !draft.file;
  const chosen = draft.file?.source ?? sources.find((item) => item.name === draft.source);
  const source =
    chosen && fromDatabase
      ? {
          ...chosen,
          columns: chosen.columns.map((column) => decided(column, draft.privacy[column.name])),
        }
      : chosen;
  const privacy = toPrivacy(draft.privacy);
  const stored = draft.file?.rows ?? (real ? [] : SAMPLE_ROWS[draft.source]) ?? [];
  const existing =
    source && (fromDatabase ? broughtIn(source.name, tables) : tables.get(tableId('silver', source.name)));
  const kept = source?.columns.filter((column) => draft.privacy[column.name] !== 'leave out') ?? [];
  const undecided = kept.filter(
    (column) => (column.personal || column.soundsPersonal) && !draft.privacy[column.name],
  );
  const suggested = fromDatabase ? rulesFor(kept) : suggestRules(kept);
  const rules = suggested.filter((rule) => !draft.off.some((off) => sameRule(off, rule)));
  const { kept: good, aside } = applyRules(stored, rules);
  const titleOf = (name: string) => source?.columns.find((column) => column.name === name)?.title ?? name;
  const domain = DOMAINS[TEAMS.indexOf(draft.owner)] ?? '';
  const built = source
    ? pipelineTables(
        { ...source, domain: source.domain || domain },
        {
          ...draft,
          rules,
          privacy: { ...Object.fromEntries(undecided.map((c) => [c.name, 'mask'])), ...privacy },
        },
        draft.file?.rows,
      )
    : [];
  const clean = built[1];

  const upload = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file) return;
    try {
      if (file.size > MAX_FILE)
        throw new Error('This file is larger than 1 MB. Ask for a pipeline from its system.');
      const read = readFile(file.name, await file.text());
      setFileProblem('');
      setDraft({ ...EMPTY, file: read, refresh: 'Once' });
      go('create-pipeline');
    } catch (error) {
      setFileProblem(error instanceof Error ? error.message : 'This file cannot be read.');
    }
  };
  const submit = () => {
    if (!source) return;
    const personal = kept.filter((column) => column.personal);
    const readable = personal.filter((column) => privacy[column.name] === 'keep');
    const made = draft.file
      ? [sourceTable({ ...source, owner: draft.owner, domain }, draft.file.rows), ...built]
      : built;
    send({
      kind: 'pipeline',
      title: `Pipeline for ${source.title}`,
      detail: [
        draft.refresh === 'Once'
          ? `From ${source.system}, loaded once`
          : `From ${source.system}, ${draft.refresh.toLowerCase()}${draft.refresh === 'Every day' ? ` by ${draft.readyBy} UTC` : ''}`,
        `${count(kept.length, 'column')}, ${count(rules.length, 'rule')}`,
        `Owner: ${draft.owner}`,
      ],
      checks: [
        { text: 'It has an owner', ok: true },
        { text: 'It says what the data means', ok: true },
        { text: 'Personal data is masked or left out', ok: readable.length === 0 },
      ],
      // The request goes to the sample, and a real table has no place there.
      ...(!fromDatabase && { tables: made }),
    });
    setDraft(EMPTY);
  };

  const missing = (real ? [] : SOURCES).filter((item) => !tables.has(tableId('silver', item.name)));
  const here = [...tables.values()].filter((table) => table.layer === 'silver');
  const systems = [...new Set(missing.map((item) => item.system))];
  const wizard = (
    <Wizard
      title="Bring data in"
      intro="A pipeline copies a table, cleans it and keeps it up to date."
      step={draft.step}
      onStep={(step) => change({ step })}
      onReset={() => {
        setDraft(EMPTY);
        go('create-pipeline');
      }}
      sendLabel={real ? 'Add to the sample requests' : 'Send for approval'}
      onSend={submit}
      previewTitle="What you will get"
      steps={[
        {
          title: 'Choose data',
          problem:
            (!source && 'Choose a table or a file.') ||
            (existing &&
              `${source.title} is already ${existing.requested ? 'requested' : 'in the platform'}. Choose another one.`),
          body: (
            <>
              {real && (
                <ChooseTable
                  sources={sources}
                  chosen={draft.file ? '' : draft.source}
                  onChoose={(item) => {
                    setDraft(begin(item));
                    go(`create-pipeline-${item.name}`);
                  }}
                />
              )}
              {systems.map((system) => (
                <fieldset key={system} className="options">
                  <legend>{system}</legend>
                  {missing
                    .filter((item) => item.system === system)
                    .map((item) => (
                      <label key={item.name}>
                        <input
                          type="radio"
                          name="source"
                          checked={!draft.file && draft.source === item.name}
                          onChange={() => {
                            setDraft(begin(item));
                            // The address follows the choice, so that a link and the screen never disagree.
                            go(`create-pipeline-${tableId('source', item.name)}`);
                          }}
                        />
                        <span>{item.title}</span>
                        <small>{item.meaning}</small>
                      </label>
                    ))}
                </fieldset>
              ))}
              {!real && missing.length === 0 && <p>Every table of our systems is here already.</p>}
              {!real && (
                <div className="options">
                  <details>
                    <summary>Already in the platform ({here.length})</summary>
                    {here.map((table) => (
                      <p key={table.id}>
                        <a href={`#table-${table.id}`}>{table.title}</a>
                        <small>{table.requested ? 'Requested' : table.owner}</small>
                      </p>
                    ))}
                  </details>
                </div>
              )}
              <div className="upload">
                <label htmlFor="pipeline-file">Or choose a CSV file from your computer</label>
                <input id="pipeline-file" type="file" accept=".csv,text/csv" onChange={upload} />
                <small>
                  {draft.file
                    ? `${draft.file.source.title}: ${count(draft.file.rows.length, 'row')}`
                    : 'Up to 1 MB, names in the first line. In this preview it stays in your browser.'}
                </small>
                {fileProblem && (
                  <p className="problem" role="alert">
                    {fileProblem}
                  </p>
                )}
              </div>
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
            (undecided.length > 0 &&
              `Decide what happens with ${undecided.map((c) => c.title).join(', ')}. It ${fromDatabase ? 'may be' : 'is'} personal data.`) ||
            (fromDatabase && !draft.looked && 'Look at every column, and say so below the list.'),
          body:
            fromDatabase && source ? (
              <ChooseColumns
                source={source}
                answers={draft.privacy}
                onAnswer={(name, answer) =>
                  change({ privacy: { ...draft.privacy, [name]: answer }, looked: false })
                }
                looked={draft.looked ?? false}
                onLooked={(looked) => change({ looked })}
              />
            ) : (
              <>
                <p>Keep what you need. Mask personal data if you only need to count or group.</p>
                {source?.columns.map((column) => {
                  const choice = privacy[column.name] ?? (column.personal ? '' : 'keep');
                  return (
                    <div key={column.name} className="column">
                      <SelectField<Privacy>
                        label={column.title}
                        value={choice}
                        empty={column.personal ? 'Choose…' : undefined}
                        hint={column.personal ? 'Personal data' : column.meaning}
                        options={[
                          ...(column.personal ? [{ value: 'mask', label: 'Mask it (a•••)' } as const] : []),
                          {
                            value: 'keep',
                            label: column.personal ? 'Keep it readable, with access control' : 'Keep',
                          },
                          { value: 'leave out', label: 'Leave out' },
                        ]}
                        onChange={(value) => change({ privacy: { ...draft.privacy, [column.name]: value } })}
                      />
                    </div>
                  );
                })}
              </>
            ),
        },
        {
          title: 'Rules',
          body: (
            <>
              <p>Rows that break a rule are set aside for the owner to see. They are not deleted.</p>
              {fromDatabase && (
                <p>
                  These rules come from the names and types. The portal does not see the rows of a database,
                  so it cannot say how many break one.
                </p>
              )}
              {suggested.map((rule) => {
                const index = rules.findIndex((item) => sameRule(item, rule));
                const bad = aside[index] ?? 0;
                return (
                  <Tick
                    key={`${rule.kind} ${rule.column}`}
                    checked={index >= 0}
                    onChange={(on) =>
                      change({
                        off: on ? draft.off.filter((item) => !sameRule(item, rule)) : [...draft.off, rule],
                      })
                    }
                    note={
                      index < 0
                        ? 'Off'
                        : fromDatabase
                          ? 'On'
                          : bad
                            ? `${count(bad, 'row')} set aside now`
                            : 'All rows pass now'
                    }
                  >
                    {ruleText(rule, titleOf)}
                  </Tick>
                );
              })}
            </>
          ),
        },
        {
          title: 'Time and owner',
          problem:
            (!draft.owner && 'Choose the team that owns this data.') ||
            (!draft.meaning.trim() && 'Write what one row means. Other people will read it.'),
          body: (
            <>
              {draft.refresh === 'Once' ? (
                <p>A file is loaded once. Bring it in again when it changes.</p>
              ) : (
                <SelectField
                  label="How often do you need new data?"
                  value={draft.refresh}
                  options={REFRESHES}
                  onChange={(refresh) => change({ refresh })}
                  hint="Most reports need it once a day. More often costs more."
                />
              )}
              {draft.refresh === 'Every day' && (
                <SelectField
                  label="Ready at (UTC)"
                  value={draft.readyBy}
                  options={['05:00', '06:00', '07:00', '08:00', '12:00']}
                  onChange={(readyBy) => change({ readyBy })}
                />
              )}
              <SelectField
                label="Who owns it?"
                value={draft.owner}
                options={TEAMS}
                empty="Choose a team"
                onChange={(owner) => change({ owner })}
                hint="They approve it, and hear when it breaks."
              />
              <TextField
                label="What does one row mean?"
                value={draft.meaning}
                onChange={(meaning) => change({ meaning })}
                long
              />
            </>
          ),
        },
        {
          title: 'Send',
          body: (
            <>
              {real && (
                <NoTool kind="code_host">
                  sending. Nobody receives this request. It goes to the sample requests in this browser, so
                  that you can see what happens later.
                </NoTool>
              )}
              {!real && (
                <p>
                  {draft.owner} gets this request and decides. You can follow it under Requests. When it is
                  ready, the table appears under Data.
                </p>
              )}
              <ul className="summary">
                <li>
                  <b>{source?.title}</b> from {source?.system}
                </li>
                <li>
                  {count(kept.length, 'column')}
                  {source &&
                    kept.length < source.columns.length &&
                    `, ${source.columns.length - kept.length} left out`}
                </li>
                <li>
                  {count(rules.length, 'rule')}
                  {!fromDatabase && `, ${count(stored.length - good.length, 'row')} set aside today`}
                </li>
                <li>
                  {draft.refresh}
                  {draft.refresh === 'Every day' && `, ready at ${draft.readyBy} UTC`}
                </li>
                {clean?.restricted && <li>Readable personal data: people must ask for access</li>}
              </ul>
            </>
          ),
        },
      ]}
      preview={
        source && clean && !existing && fromDatabase ? (
          <ColumnsPreview source={source} clean={clean} open={undecided.map((column) => column.name)} />
        ) : source && clean && !existing ? (
          <>
            <ol className="mini">
              <li className="source">
                {source.system}
                <small>{count(stored.length, 'row')}</small>
              </li>
              <li className="bronze">
                Raw copy<small>{count(stored.length, 'row')}</small>
              </li>
              <li className="silver">
                Clean<small>{count(good.length, 'row')}</small>
              </li>
            </ol>
            <DataTable
              caption={`${source.title}, clean`}
              columns={clean.columns}
              rows={rowsOf(clean)}
              limit={5}
            />
          </>
        ) : (
          <p>Choose a table and its {real ? 'columns' : 'rows'} appear here.</p>
        )
      }
    />
  );
  if (!real) return wizard;
  return (
    <>
      <p className="sample" role="note">
        <strong>Partly real.</strong> The tables and columns of the company systems are real, and so is a file
        that you choose. The teams are invented, and nobody receives what you send.
      </p>
      {wizard}
    </>
  );
}
