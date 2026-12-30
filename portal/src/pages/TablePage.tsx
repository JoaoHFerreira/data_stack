import { useState } from 'react';
import { canGive } from '../lib/apis';
import { columnOf, rowsOf, run, splitRef, type Tables, toSql, visibleRows } from '../lib/engine';
import { type Health, health, traceTable, troubleBefore } from '../lib/lineage';
import { canCombine } from '../lib/request';
import { usePortal } from '../state';
import type { Table } from '../types';
import { ApiList } from '../ui/Apis';
import { AskTable } from '../ui/AskTable';
import { DashboardLinks } from '../ui/Dashboards';
import { count, LAYERS, show, toCsv } from '../ui/format';
import { LakeFacts, LakeRows, loadedText } from '../ui/Lake';
import { NoTool } from '../ui/NoTool';
import { SharedNumbers } from '../ui/Numbers';
import { ComesFrom, Hidden, MoreColumns, RowDeciders } from '../ui/Origin';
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
import { CheckDays, checkState, checkText } from '../ui/Quality';
import { AwayDatabases, SourceColumnsNote } from '../ui/Sources';
import { TableAlerts } from './Monitoring';
import { LastRun } from './Runs';

/** What the warning about a table before this one says after its name. */
const TROUBLE: Partial<Record<Health, string>> = {
  broken: 'has bad rows',
  stopped: 'had its last run stopped',
  late: 'is late',
};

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
  if (table.sql) return table.sql;
  if (table.recipe) return toSql(table.recipe, tables);
  // A list that only lineage knows may be short: better all columns than some.
  const partial = table.columns.some((column) => column.seenByLineage);
  const names = (!partial && table.columns.map((column) => column.name).join(', ')) || '*';
  return `SELECT ${names}\nFROM ${sqlName(table)}\nLIMIT 100`;
}

/** `silver/sales/orders` in the lake is `silver_sales.orders` in SQL: analytics/README.md. */
function sqlName(table: Table): string {
  const [layer, domain] = table.path?.split('/') ?? [];
  return domain ? `${layer}_${domain}.${table.name}` : `${table.layer}.${table.name}`;
}

export function TablePage({ id }: { id: string }) {
  const { tables, apis, canRead, role, catalog, has, away } = usePortal();
  const table = tables.get(id);
  const [explained, setExplained] = useState<number | null>(null);
  const [message, setMessage] = useState('');
  if (!table) {
    return (
      <div className="page">
        <Empty>
          This table does not exist. <a href="#data">See all data</a>
        </Empty>
        {id.startsWith('source-') && <AwayDatabases />}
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
  const next = catalog
    ? users.find((user) => 'layer' in user && user.layer === 'silver')
    : tables.get(`silver-${table.name.replaceAll('_', '-')}`);
  const traced = !catalog || has('lineage');
  // A column with a type of its own was read from the tool that has the table.
  const onlySeen =
    table.columns.length > 0 && table.columns.every((column) => column.seenByLineage && !column.stored);
  const firstNumber = table.recipe && table.columns[table.recipe.groups.length];
  const name = sqlName(table);
  // No rule, so nothing to show as checked. Rules without results are another matter: they are listed.
  const unchecked = table.checks.length === 0;
  const asInSystem =
    !table.requested &&
    table.inputs.length > 0 &&
    table.inputs.every((input) => tables.get(input)?.layer === 'source');
  return (
    <div className="page">
      <header className="head">
        <p className="meta">
          <LayerTag layer={table.layer} />
          {inPlatform && has('lake') && <HealthMark table={table} />}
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
        {(catalog ? has('code_host') && canCombine(table) : usable && table.layer === 'silver') && (
          <a className="button main" href={`#create-gold-${id}`}>
            Combine into a new table
          </a>
        )}
        {(catalog ? has('code_host') && canGive(table) : usable && table.layer !== 'bronze') && (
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
              <a href={`#table-${other.id}`}>{other.title}</a> {TROUBLE[health(other)]}
            </span>
          ))}
          .
        </p>
      )}
      <Hidden table={table} />
      <TableAlerts table={table} />
      {!allowed && usable && <AskAccess table={table} />}
      {catalog && table.columns.some((column) => column.personal) && (
        <p className="notice">
          This table holds personal data. The portal never shows what is in the columns marked Personal.
        </p>
      )}

      <dl className="facts">
        <div>
          <dt>Owner</dt>
          <dd>{table.owner || 'Not written down yet'}</dd>
        </div>
        {inPlatform ? (
          <>
            <div>
              <dt>Loaded</dt>
              <dd>
                {has('lake') ? loadedText(table) : away('lake') ? 'Cannot be read now' : 'Not connected yet'}
              </dd>
            </div>
            <div>
              <dt>New data</dt>
              <dd>
                {table.schedule ?? table.refresh}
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
        <LakeFacts table={table} />
        <div>
          <dt>Used by</dt>
          <dd>
            {users.length
              ? users
                  .map((user) => ('layer' in user || !catalog ? user.title : `${user.title} (API)`))
                  .join(', ')
              : catalog
                ? table.alsoUsedBy
                  ? 'Nothing that you may see'
                  : 'Nothing else'
                : 'Nobody yet'}
          </dd>
        </div>
      </dl>

      {inPlatform && !has('lake') && (
        <NoTool kind="lake">
          {unchecked
            ? 'the rows, and how fresh they are.'
            : 'the rows, how fresh they are, and what the checks found.'}{' '}
          Everything else on this page is real.
        </NoTool>
      )}
      <LastRun table={table} />
      {table.described === false && table.layer !== 'bronze' && (
        <p className="notice">Nobody has written down yet what this table and its columns mean.</p>
      )}

      {usable && catalog && has('lake') && <LakeRows key={table.id} table={table} />}
      {usable && !catalog && (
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

      <SharedNumbers table={table} />

      {catalog && table.layer === 'gold' && <AskTable key={id} table={table} />}

      <DashboardLinks table={table} />
      <ApiList title="APIs that use it" apis={(catalog?.apis ?? []).filter((api) => api.table === id)} />

      <section>
        <h2>Columns</h2>
        {table.layer === 'source' && <SourceColumnsNote table={table} />}
        <MoreColumns table={table} />
        {table.layer !== 'source' && table.columns.length === 0 && !table.columnsUnknown && (
          <p>The list of columns is not connected yet.</p>
        )}
        {onlySeen && !table.columnsUnknown && (table.layer === 'source' || !has('lake')) && (
          <p className="notice">Only the columns that other tables use are listed. There may be more.</p>
        )}
        <table className="stack" hidden={table.columns.length === 0}>
          <thead>
            <tr>
              <th>Column</th>
              <th>What it means</th>
              {traced && <th>Comes from</th>}
            </tr>
          </thead>
          <tbody>
            {table.columns.map((column) => (
              <tr key={column.name}>
                <td data-l="Column">
                  <strong>{column.title}</strong> <code>{column.name}</code>
                  {column.stored && role !== 'business' && <small> {column.stored}</small>}
                  {column.personal && (
                    <span className="lock">{column.masked ? 'Personal, masked' : 'Personal'}</span>
                  )}
                  {column.soundsPersonal && !column.personal && <span className="lock">Sounds personal</span>}
                </td>
                <td data-l="What it means">
                  {column.meaning || '–'}
                  {column.missing && <small> Not in the files of the lake.</small>}
                </td>
                {traced && (
                  <td data-l="Comes from">
                    {catalog ? (
                      <ComesFrom table={table} column={column} tables={tables} />
                    ) : column.from.length === 0 ? (
                      table.system
                    ) : (
                      [...new Set(column.from.map((ref) => tables.get(splitRef(ref)[0])?.title))].join(', ')
                    )}
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
        {catalog && has('lineage') && <RowDeciders table={table} tables={tables} />}
      </section>

      <section>
        <h2>Checks</h2>
        {unchecked ? (
          <p className="notice">
            {table.checksUnread
              ? 'The checks of this table could not be read. The home page names the file.'
              : inPlatform
                ? `Nothing checks this table yet.${asInSystem ? ' It shows what the source system holds.' : ''}`
                : 'Nothing here checks this table. It is the table in the company system itself.'}
          </p>
        ) : (
          <>
            <ul className="checks">
              {table.checks.map((check) => (
                <li key={check.text} className={checkState(check, table.lastRun)}>
                  {check.text}
                  <small>{checkText(check, table.lastRun)}</small>
                  {check.reason && <small>{check.reason}</small>}
                </li>
              ))}
            </ul>
            {usable && has('quality') && <CheckDays table={table} />}
            {usable && catalog && !has('quality') && (
              <NoTool kind="quality">the results of these checks.</NoTool>
            )}
          </>
        )}
      </section>

      {inPlatform && (
        <details open={role !== 'business'} key={role}>
          <summary>
            {table.sql && 'The SQL that makes it'}
            {!table.sql && catalog && 'How it is made'}
            {!table.sql &&
              !catalog &&
              (role === 'scientist' ? 'Read it in Python or SQL' : 'Read it with SQL')}
          </summary>
          {(table.sql || !catalog) && <Code>{sqlFor(table, tables)}</Code>}
          {role === 'scientist' && !table.sql && !catalog && (
            <Code>{`import pandas as pd\n\n# lake: your connection to the query engine\n${table.name} = pd.read_sql("SELECT * FROM ${name}", lake)`}</Code>
          )}
          {!table.sql && !catalog && (
            <p className="quiet">
              This works once the query engine of the platform is connected ({LAYERS[table.layer].meaning}).
            </p>
          )}
          {table.madeBy && (
            <p className="quiet">
              Made by {table.madeBy.pipeline} with {table.madeBy.engine}, in <code>{table.madeBy.file}</code>.
              In the lake: <code>{table.path}</code>.
            </p>
          )}
        </details>
      )}
    </div>
  );
}
