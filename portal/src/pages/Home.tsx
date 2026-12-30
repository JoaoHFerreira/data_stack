import { type FormEvent, useState } from 'react';
import { health, inTrouble, troubleBefore } from '../lib/lineage';
import { go, usePortal } from '../state';
import type { Role, Table } from '../types';
import { ageText, count, LAYER_ORDER, LAYERS } from '../ui/format';
import { NoTool } from '../ui/NoTool';
import { HealthMark } from '../ui/parts';
import { PlatformAlerts } from './Monitoring';
import { PipelinesNow } from './Runs';

const TASKS = {
  data: ['Find data', 'Look for a number or a table, and see what it means'],
  'create-gold': ['Combine tables', 'Build a table that answers your question'],
  'create-pipeline': ['Bring data in', 'From a company system or a file, with a pipeline'],
  'create-api': ['Give data to an app', 'Choose the fields, get an address to call'],
  lineage: ['See where data comes from', 'Follow a table or one column, step by step'],
  'create-table': ['Ask for missing data', 'Tell us what you need, we find out where it is'],
} as const;
type Task = keyof typeof TASKS;
const ORDER: Record<Role, Task[]> = {
  business: ['data', 'create-gold', 'create-table', 'lineage', 'create-pipeline', 'create-api'],
  analyst: ['create-gold', 'data', 'create-pipeline', 'lineage', 'create-api', 'create-table'],
  scientist: ['data', 'create-pipeline', 'create-gold', 'lineage', 'create-api', 'create-table'],
};

export function Home() {
  const { tables, apis, role, requests, has, catalog } = usePortal();
  const [text, setText] = useState('');
  const all = [...tables.values()].filter((table) => !table.notBroughtIn);
  const trouble = all.filter((table) => inTrouble(table) && table.layer !== 'bronze');
  // Only a catalog has them: a table that the lake says nothing about is not a table that is fine.
  const unchecked = all.filter(
    (table) => ['silver', 'gold'].includes(table.layer) && health(table) === 'unknown',
  ).length;
  const open = requests.filter((request) => request.stage !== 'Ready');
  const search = (event: FormEvent) => {
    event.preventDefault();
    try {
      sessionStorage.setItem('data-portal-search', text);
    } catch {
      // The list opens without the words.
    }
    go('data');
  };
  const effect = (table: Table) =>
    all.filter(
      (other) => other.layer === 'gold' && troubleBefore(other.id, tables).some(({ id }) => id === table.id),
    );
  return (
    <div className="page">
      <form className="ask" onSubmit={search}>
        <h1>What do you want to know?</h1>
        <div>
          <input
            id="home-search"
            aria-label="Search the data"
            placeholder="sales, late deliveries, customers…"
            value={text}
            onChange={(event) => setText(event.target.value)}
          />
          <button type="submit" className="main">
            Search
          </button>
        </div>
      </form>

      {catalog && catalog.problems.length > 0 && (
        <details className="notice warn">
          <summary>Not every file of the platform can be read, so something can be missing</summary>
          <ul>
            {catalog.problems.map((problem) => (
              <li key={problem}>{problem}</li>
            ))}
          </ul>
        </details>
      )}

      <nav className="tasks" aria-label="What you can do">
        {ORDER[role].map((task) => (
          <a key={task} href={`#${task}`}>
            <strong>{TASKS[task][0]}</strong>
            <span>
              {catalog && task === 'create-api'
                ? has('code_host')
                  ? 'Choose the numbers, and a person reviews it'
                  : 'A sample: nobody can ask for one yet'
                : TASKS[task][1]}
            </span>
          </a>
        ))}
      </nav>

      <section>
        <h2>From our systems to an answer</h2>
        <div className="flow">
          {LAYER_ORDER.map((layer) => {
            const items = all.filter((table) => table.layer === layer);
            return (
              <div key={layer} className={layer}>
                <h3>{LAYERS[layer].name}</h3>
                <p>{LAYERS[layer].meaning}</p>
                <ul>
                  {items.map((table) => (
                    <li key={table.id}>
                      <a href={`#table-${table.id}`}>{table.title}</a>
                      {table.requested && ' (being built)'}
                    </li>
                  ))}
                </ul>
              </div>
            );
          })}
          <div className="api">
            <h3>Used by apps</h3>
            <p>API: other programs read it</p>
            {catalog && apis.length === 0 && <p>No API yet</p>}
            <ul>
              {apis.map((api) => (
                <li key={api.id}>
                  <a href={catalog ? `#${api.id}` : `#lineage-${api.id}`}>{api.audience}</a>
                  {api.requested && ' (being built)'}
                </li>
              ))}
            </ul>
          </div>
        </div>
      </section>

      <PlatformAlerts />
      <PipelinesNow />

      <div className="pair">
        <section>
          <h2>Late or broken now</h2>
          {!has('lake') && (
            <NoTool kind="lake">
              this page cannot see if a table is late or has bad rows. Ask the owner of the table before you
              use a number.
            </NoTool>
          )}
          {has('lake') && trouble.length === 0 && unchecked === 0 && <p>Everything is up to date.</p>}
          {has('lake') && unchecked > 0 && (
            <p>
              {trouble.length === 0 && 'Nothing is known to be late or broken. '}
              The portal cannot tell for {count(unchecked, 'table')}: ask the owner before you use a number.
            </p>
          )}
          <ul className="rows">
            {trouble.map((table) => (
              <li key={table.id}>
                <a href={`#table-${table.id}`}>{table.title}</a>
                <HealthMark table={table} />
                <small>
                  {table.age !== null && `Loaded ${ageText(table.age)}. `}
                  {effect(table).length > 0
                    ? `Can change ${effect(table)
                        .map(({ title }) => title)
                        .join(', ')}.`
                    : 'No ready-to-use table depends on it.'}{' '}
                  {table.owner && `${table.owner} takes care of it.`}
                </small>
              </li>
            ))}
          </ul>
        </section>
        <section>
          <h2>Your requests</h2>
          {!has('code_host') && <p>Not connected yet: nobody receives a request from this page.</p>}
          {has('code_host') && open.length === 0 && <p>You are not waiting for anything.</p>}
          <ul className="rows">
            {open.slice(0, 4).map((request) => (
              <li key={request.id}>
                <a href="#requests">{request.title}</a>
                <span>{request.stage}</span>
              </li>
            ))}
          </ul>
          {open.length > 4 && <a href="#requests">See all {count(open.length, 'request')}</a>}
        </section>
      </div>
    </div>
  );
}
