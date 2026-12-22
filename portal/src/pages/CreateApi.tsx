import { useState } from 'react';
import { rowsOf } from '../lib/engine';
import { slug } from '../lib/pipeline';
import { go, usePortal, useStored } from '../state';
import type { DataApi } from '../types';
import { count, LAYERS } from '../ui/format';
import { Code, SelectField, TextField, Tick } from '../ui/parts';
import { Wizard } from '../ui/Wizard';

interface Draft {
  step: number;
  table: string;
  fields: string[];
  filters: string[];
  title: string;
  audience: string;
  perMinute: '60' | '600';
}
const EMPTY: Draft = {
  step: 0,
  table: '',
  fields: [],
  filters: [],
  title: '',
  audience: '',
  perMinute: '60',
};
const toggle = (list: string[], item: string, on: boolean) =>
  on ? [...list, item] : list.filter((other) => other !== item);

export function CreateApi({ start }: { start: string }) {
  const { tables, apis, send } = usePortal();
  const [saved, setDraft] = useStored<Draft>('draft-api', EMPTY);
  const choices = [...tables.values()]
    .filter((table) => (table.layer === 'gold' || table.layer === 'silver') && !table.requested)
    .sort((a, b) => a.layer.localeCompare(b.layer) || a.title.localeCompare(b.title));
  // An API never gives personal data: the reader is a program, and nobody sees where it goes next.
  const open = (id: string) => tables.get(id)?.columns.filter((column) => !column.personal) ?? [];
  const fresh = (id: string): Draft => ({
    ...EMPTY,
    table: id,
    fields: open(id).map((column) => column.name),
  });
  const known = tables.has(saved.table) || !saved.table ? saved : EMPTY;
  const wanted = choices.some((table) => table.id === start) ? start : '';
  const draft = wanted && known.table !== wanted ? fresh(wanted) : known;
  // The address follows the choice, so that a link and the screen never disagree.
  const restart = (id: string) => {
    setDraft(fresh(id));
    go(`create-api-${id}`);
  };
  const change = (part: Partial<Draft>) => setDraft({ ...draft, ...part });
  const [tryWith, setTryWith] = useState<Record<string, string>>({});
  const [language, setLanguage] = useState<'Address' | 'Python' | 'JavaScript'>('Address');

  const table = tables.get(draft.table);
  const columns = open(draft.table);
  const hidden = (table?.columns.length ?? 0) - columns.length;
  const fields = columns.map((column) => column.name).filter((name) => draft.fields.includes(name));
  const filters = columns.filter((column) => draft.filters.includes(column.name));
  const name = slug(draft.title).replaceAll('_', '-');
  const rows = table ? rowsOf(table, tables) : [];
  const values = (column: string) =>
    [...new Set(rows.flatMap((row) => row[column] ?? []))].sort().slice(0, 50);
  const active = filters.filter((column) => tryWith[column.name]);
  const answer = rows
    .filter((row) => active.every((column) => String(row[column.name]) === tryWith[column.name]))
    .slice(0, 3)
    .map((row) => Object.fromEntries(fields.map((field) => [field, row[field] ?? null])));
  const query = new URLSearchParams([
    ...active.map((column): [string, string] => [column.name, tryWith[column.name] ?? '']),
    ['limit', '3'],
  ]);
  const address = `https://data.example.com/v1/${name || 'my-data'}?${query}`;
  const calls = {
    Address: `GET ${address}\nAuthorization: Bearer <your key>`,
    Python: `import os\nimport requests\n\nanswer = requests.get(\n    "${address}",\n    headers={"Authorization": f"Bearer {os.environ['DATA_API_KEY']}"},\n    timeout=10,\n)\nanswer.raise_for_status()\nrows = answer.json()["rows"]`,
    JavaScript: `const answer = await fetch('${address}', {\n  headers: { Authorization: \`Bearer \${process.env.DATA_API_KEY}\` },\n});\nif (!answer.ok) throw new Error(\`Data API: \${answer.status}\`);\nconst { rows } = await answer.json();`,
  };

  const submit = () => {
    if (!table) return;
    const api: DataApi = {
      id: `api-${name}`,
      name,
      title: draft.title.trim(),
      table: table.id,
      fields,
      filters: draft.filters,
      audience: draft.audience.trim(),
      perMinute: Number(draft.perMinute),
    };
    send({
      kind: 'api',
      title: `Data API: ${api.title}`,
      detail: [
        `${count(fields.length, 'field')} of ${table.title}, for ${api.audience}`,
        `Up to ${draft.perMinute} calls per minute`,
        `${table.owner} decides`,
      ],
      checks: [
        { text: 'It says which app uses it', ok: true },
        { text: 'It gives no personal data', ok: true },
        { text: 'It has a limit', ok: true },
        { text: 'It reads a ready-to-use table', ok: table.layer === 'gold' },
      ],
      api,
    });
    setDraft(EMPTY);
  };

  return (
    <Wizard
      title="Give data to an app"
      intro="A data API is an address that a program calls to get rows. You choose exactly what it gives."
      step={draft.step}
      onStep={(step) => change({ step })}
      onReset={() => {
        setDraft(EMPTY);
        go('create-api');
      }}
      sendLabel="Send for approval"
      onSend={submit}
      previewTitle="What the app gets"
      steps={[
        {
          title: 'Data',
          problem: (!table && 'Choose a table.') || (fields.length === 0 && 'Choose at least one field.'),
          body: (
            <>
              <SelectField
                label="Which table?"
                value={draft.table}
                empty="Choose a table"
                options={choices.map(({ id, title, layer }) => ({
                  value: id,
                  label: `${title} (${LAYERS[layer].short.toLowerCase()})`,
                }))}
                onChange={(id) => id && restart(id)}
                hint={table?.meaning ?? 'Ready-to-use tables change less, so the app breaks less.'}
              />
              {table && (
                <fieldset>
                  <legend>Which fields?</legend>
                  {columns.map((column) => (
                    <Tick
                      key={column.name}
                      checked={draft.fields.includes(column.name)}
                      onChange={(on) => change({ fields: toggle(draft.fields, column.name, on) })}
                      note={<code>{column.name}</code>}
                    >
                      {column.title}
                    </Tick>
                  ))}
                  {hidden > 0 && (
                    <p className="quiet">{count(hidden, 'personal column')} cannot be given to an app.</p>
                  )}
                </fieldset>
              )}
            </>
          ),
        },
        {
          title: 'Questions',
          body: (
            <fieldset>
              <legend>What may the app filter on?</legend>
              <p>
                For example: only one country, or one day. Choose nothing and it always gets all rows, page by
                page.
              </p>
              {columns
                .filter((column) => column.type === 'text' || column.type === 'date' || column.key)
                .map((column) => (
                  <Tick
                    key={column.name}
                    checked={draft.filters.includes(column.name)}
                    onChange={(on) => change({ filters: toggle(draft.filters, column.name, on) })}
                  >
                    {column.title}
                  </Tick>
                ))}
            </fieldset>
          ),
        },
        {
          title: 'Name and users',
          problem:
            (!name && 'Give the API a name.') ||
            (apis.some((api) => api.name === name) &&
              'There is already an API with this name. Choose another one.') ||
            (!draft.audience.trim() && 'Say which app will use it.'),
          body: (
            <>
              <TextField
                label="Name"
                value={draft.title}
                onChange={(title) => change({ title })}
                placeholder="For example: Sales per country"
                hint={name && `The address ends with /${name}`}
              />
              <TextField
                label="Which app uses it?"
                value={draft.audience}
                onChange={(audience) => change({ audience })}
              />
              <SelectField
                label="How many calls per minute?"
                value={draft.perMinute}
                options={[
                  { value: '60', label: 'Up to 60: reports and internal tools' },
                  { value: '600', label: 'Up to 600: an app with many users' },
                ]}
                onChange={(perMinute) => change({ perMinute })}
              />
            </>
          ),
        },
        {
          title: 'Send',
          body: (
            <>
              <p>
                {table?.owner} gets this request and decides. The app gets its own key, which can be stopped
                at any time.
              </p>
              <ul className="summary">
                <li>
                  <b>{draft.title}</b> for {draft.audience}
                </li>
                <li>
                  {count(fields.length, 'field')} of {table?.title}
                </li>
                <li>
                  {filters.length ? `Filters: ${filters.map(({ title }) => title).join(', ')}` : 'No filters'}
                </li>
                <li>Up to {draft.perMinute} calls per minute</li>
              </ul>
            </>
          ),
        },
      ]}
      preview={
        table ? (
          <>
            {filters.length > 0 && (
              <div className="try">
                {filters.map((column) => (
                  <SelectField
                    key={column.name}
                    label={`Try ${column.title.toLowerCase()}`}
                    value={tryWith[column.name] ?? ''}
                    empty="All"
                    options={values(column.name).map(String)}
                    onChange={(value) => setTryWith({ ...tryWith, [column.name]: value })}
                  />
                ))}
              </div>
            )}
            <fieldset className="tabs">
              <legend className="sr">Language of the example</legend>
              {(['Address', 'Python', 'JavaScript'] as const).map((item) => (
                <button
                  key={item}
                  type="button"
                  aria-pressed={language === item}
                  onClick={() => setLanguage(item)}
                >
                  {item}
                </button>
              ))}
            </fieldset>
            <Code>{calls[language]}</Code>
            <h3>Answer</h3>
            <Code>{JSON.stringify({ rows: answer }, null, 2)}</Code>
          </>
        ) : (
          <p>Choose a table and the answer appears here.</p>
        )
      }
    />
  );
}
