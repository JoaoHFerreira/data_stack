import { useState } from 'react';
import { columnOf, rowsOf, run, splitRef, type Tables, toSql, visibleRows } from '../lib/engine';
import { traceTable, troubleBefore } from '../lib/lineage';
import { usePortal } from '../state';
import type { Table } from '../types';
import { ageText, count, LAYERS, show, toCsv } from '../ui/format';
import {
  Bars,
  Code,
  CopyButton,
  DataTable,
  Empty,
  HealthMark,
  LayerTag,
  SelectField,
  TextField,
} from '../ui/parts';

function AskAccess({ table }: { table: Table }) {
  const { send, requests } = usePortal();
  const [why, setWhy] = useState('');
  const [days, setDays] = useState<'30' | '90' | '365'>('90');
  const [tried, setTried] = useState(false);
  const waiting = requests.find(
    ({ kind, table: id, stage }) => kind === 'access' && id === table.id && stage !== 'Ready',
  );
  if (waiting) {
    return (
      <p className="notice">
        You asked for access. Now: {waiting.stage.toLowerCase()}. <a href="#requests">See the request</a>
      </p>
    );
  }
  const ask = () => {
    if (!why.trim()) {
      setTried(true);
      return;
    }
    const until = new Date(Date.now() + Number(days) * 86_400_000).toISOString().slice(0, 10);
    send({
      kind: 'access',
      title: `Access to ${table.title}`,
      detail: [`Why: ${why.trim()}`, `Ends by itself on ${show(until, 'date')}`, `${table.owner} decides`],
      table: table.id,
      until,
      checks: [
        { text: 'It has a reason', ok: true },
        { text: 'It ends by itself', ok: true },
      ],
    });
  };
  return (
    <details className="notice">
      <summary>Personal data is hidden. Ask for access to see it</summary>
      <TextField label="Why do you need it?" value={why} onChange={setWhy} long />
      <SelectField
        label="For how long?"
        value={days}
        onChange={setDays}
        options={[
          { value: '30', label: '30 days' },
          { value: '90', label: '90 days' },
          { value: '365', label: 'One year' },
        ]}
      />
      {tried && !why.trim() && (
        <p className="problem" role="alert">
          Write why you need it. {table.owner} reads this to decide.
        </p>
      )}
      <button type="button" className="main" onClick={ask}>
        Ask {table.owner}
      </button>
    </details>
  );
}

/** From one number back to the rows it was made of. */
function Explain({ table, index, tables }: { table: Table; index: number; tables: Tables }) {
  if (!table.recipe) return null;
  const { rows, behind } = run(table.recipe, tables);
  const base = tables.get(table.recipe.base);
  const row = rows[index];
  const members = behind[index];
  if (!base || !row || !members) return null;
  const labels = table.columns.slice(0, table.recipe.groups.length);
  const numbers = table.columns.slice(table.recipe.groups.length);
  return (
    <div className="explain" role="status">
      <h3>
        {labels.map((column) => show(row[column.name], column.type, column.name)).join(' · ') || 'The total'}
      </h3>
      <p>
        {numbers.map((column) => `${column.title}: ${show(row[column.name], column.type)}`).join('. ')}. Made
        from {count(members.length, 'row')} of <a href={`#table-${base.id}`}>{base.title}</a>
        {table.recipe.filters.map((filter) => {
          const title = columnOf(filter.column, tables)?.title.toLowerCase();
          return `, where ${title} ${filter.is} ${filter.value}`;
        })}
        .
      </p>
      <DataTable
        caption={`${base.title} behind this number`}
        columns={base.columns}
        rows={members}
        limit={6}
      />
    </div>
  );
}

function sqlFor(table: Table, tables: Tables): string {
  if (table.recipe) return toSql(table.recipe, tables);
  return `SELECT ${table.columns.map((column) => column.name).join(', ')}\nFROM ${table.layer}.${table.name}\nLIMIT 100`;
}

export function TablePage({ id }: { id: string }) {
  const { tables, apis, canRead, role } = usePortal();
  const table = tables.get(id);
  const [explained, setExplained] = useState<number | null>(null);
  const [message, setMessage] = useState('');
  if (!table) {
    return (
      <div className="page">
        <Empty>
          This table does not exist. <a href="#data">See all data</a>
        </Empty>
      </div>
    );
  }
  const allowed = canRead(table);
  const rows = visibleRows(rowsOf(table, tables), table.columns, allowed);
  const trouble = troubleBefore(id, tables).filter((other) => other.layer !== 'bronze');
  const { after } = traceTable(id, tables, apis);
  const users = [...after].flatMap(
    (other) => tables.get(other) ?? apis.find((api) => api.id === other) ?? [],
  );
  const inPlatform = table.layer !== 'source';
  const usable = inPlatform && !table.requested;
  const next = tables.get(`silver-${table.name.replaceAll('_', '-')}`);
  const firstNumber = table.recipe && table.columns[table.recipe.groups.length];
  const name = splitRef(`${table.layer}.${table.name}`).join('.');
  return (
    <div className="page">
      <header className="head">
        <p className="meta">
          <LayerTag layer={table.layer} />
          {inPlatform && <HealthMark table={table} />}
          <code>{name}</code>
        </p>
        <h1>{table.title}</h1>
        <p>{table.meaning}</p>
      </header>

      <div className="buttons">
        {table.layer === 'source' && !next && (
          <a className="button main" href={`#create-pipeline-${id}`}>
            Bring it in
          </a>
        )}
        {table.layer === 'source' && next && (
          <a className="button main" href={`#table-${next.id}`}>
            Open the clean table
          </a>
        )}
        {usable && table.layer === 'silver' && (
          <a className="button main" href={`#create-gold-${id}`}>
            Combine into a new table
          </a>
        )}
        {usable && table.layer !== 'bronze' && (
          <a className="button" href={`#create-api-${id}`}>
            Give it to an app
          </a>
        )}
        <a className="button" href={`#lineage-${id}`}>
          See where it comes from
        </a>
      </div>

      {trouble.length > 0 && (
        <p className="notice warn">
          Be careful with these numbers:{' '}
          {trouble.map((other, index) => (
            <span key={other.id}>
              {index > 0 && ', '}
              <a href={`#table-${other.id}`}>{other.title}</a>{' '}
              {other.checks.some((c) => c.failed) ? 'has bad rows' : 'is late'}
            </span>
          ))}
          .
        </p>
      )}
      {!allowed && usable && <AskAccess table={table} />}

      <dl className="facts">
        <div>
          <dt>Owner</dt>
          <dd>{table.owner}</dd>
        </div>
        {inPlatform ? (
          <>
            <div>
              <dt>Loaded</dt>
              <dd>{table.age === null ? 'Not yet' : ageText(table.age)}</dd>
            </div>
            <div>
              <dt>New data</dt>
              <dd>
                {table.refresh}
                {table.readyBy && table.refresh === 'Every day' && `, by ${table.readyBy} UTC`}
              </dd>
            </div>
          </>
        ) : (
          <div>
            <dt>Lives in</dt>
            <dd>{table.system}</dd>
          </div>
        )}
        <div>
          <dt>Used by</dt>
          <dd>{users.length ? users.map(({ title }) => title).join(', ') : 'Nobody yet'}</dd>
        </div>
      </dl>

      {usable && (
        <section>
          <h2>{table.layer === 'gold' ? 'The numbers' : 'A look inside'}</h2>
          {firstNumber && (
            <Bars
              labels={table.columns.slice(0, table.recipe?.groups.length)}
              value={firstNumber}
              rows={rows}
            />
          )}
          <DataTable
            caption={table.title}
            columns={table.columns}
            rows={rows}
            onExplain={table.recipe ? (index) => setExplained(index === explained ? null : index) : undefined}
            selected={explained}
          />
          {explained !== null && <Explain table={table} index={explained} tables={tables} />}
          <CopyButton
            text={toCsv(
              table.columns.map((column) => column.name),
              rows,
            )}
            onDone={(result) =>
              setMessage(result === 'Copied' ? 'Copied. Paste it into a spreadsheet.' : result)
            }
          >
            Copy {count(rows.length, 'row')} as CSV
          </CopyButton>{' '}
          <small role="status">{message}</small>
        </section>
      )}

      <section>
        <h2>Columns</h2>
        <table className="stack">
          <thead>
            <tr>
              <th>Column</th>
              <th>What it means</th>
              <th>Comes from</th>
            </tr>
          </thead>
          <tbody>
            {table.columns.map((column) => (
              <tr key={column.name}>
                <td data-l="Column">
                  <strong>{column.title}</strong> <code>{column.name}</code>
                  {column.personal && (
                    <span className="lock">{column.masked ? 'Personal, masked' : 'Personal'}</span>
                  )}
                </td>
                <td data-l="What it means">{column.meaning || '–'}</td>
                <td data-l="Comes from">
                  {column.from.length === 0
                    ? table.system
                    : [...new Set(column.from.map((ref) => tables.get(splitRef(ref)[0])?.title))].join(', ')}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      {table.checks.length > 0 && (
        <section>
          <h2>Checks</h2>
          <ul className="checks">
            {table.checks.map((check) => (
              <li key={check.text} className={check.failed ? 'bad' : ''}>
                {check.text}
                <small>
                  {check.failed ? `${count(check.failed, 'row')} set aside in the last run` : 'All rows pass'}
                </small>
              </li>
            ))}
          </ul>
          {usable && (
            <p className="days">
              <span>Last 14 days</span>
              {Array.from({ length: 14 }, (_, index) => 13 - index).map((day) => {
                const bad = table.badDays?.includes(day);
                const when = day === 0 ? 'Today' : `${count(day, 'day')} ago`;
                return (
                  <i
                    key={day}
                    className={bad ? 'bad' : ''}
                    title={`${when}: ${bad ? 'a check failed' : 'all passed'}`}
                  />
                );
              })}
              <small>{count(table.badDays?.length ?? 0, 'day')} with a failed check</small>
            </p>
          )}
        </section>
      )}

      {inPlatform && (
        <details open={role !== 'business'} key={role}>
          <summary>{role === 'scientist' ? 'Read it in Python or SQL' : 'Read it with SQL'}</summary>
          <Code>{sqlFor(table, tables)}</Code>
          {role === 'scientist' && (
            <Code>{`import pandas as pd\n\n# lake: your connection to the query engine\n${table.name} = pd.read_sql("SELECT * FROM ${name}", lake)`}</Code>
          )}
          <p className="quiet">
            This works once the query engine of the platform is connected ({LAYERS[table.layer].meaning}).
          </p>
        </details>
      )}
    </div>
  );
}
