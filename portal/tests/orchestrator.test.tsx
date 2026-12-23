// @vitest-environment jsdom
import { act, cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { App } from '../src/App';
import { PortalProvider } from '../src/state';
import type { Catalog, Pipeline, Step, Table } from '../src/types';
import { tools } from './tools';

const table = (id: string, title: string, more: Partial<Table> = {}): Table => ({
  id,
  name: id,
  title,
  layer: 'gold',
  domain: 'Shop',
  owner: 'data-team',
  meaning: 'One row per order',
  refresh: 'Every day',
  age: null,
  checks: [],
  columns: [],
  inputs: [],
  madeBy: { kind: 'orchestrator', pipeline: 'shop__daily', engine: 'duckdb', file: 'daily.yaml', task: id },
  ...more,
});
const RUN = { started: '2026-05-01T02:17:00+00:00', ended: '2026-05-01T02:31:00+00:00' };
const step = (state: Step['state'], more: Partial<Step> = {}): Step => ({
  name: 'gold_sales',
  state,
  ...RUN,
  tries: 1,
  allowed: 3,
  ...more,
});
const daily = (more: Partial<Pipeline>): Pipeline => ({
  id: 'shop__daily',
  paused: false,
  run: { state: 'done', ...RUN },
  ...more,
});
const catalog = (pipelines: Pipeline[] | undefined, sales?: Step, more: Partial<Catalog> = {}): Catalog => ({
  connections: tools(pipelines ? ['orchestrator'] : []),
  owners: ['data-team'],
  domains: ['shop'],
  version: null,
  tables: [
    table('sales', 'Real sales', { step: sales }),
    table('live', 'Orders (live)', {
      layer: 'silver',
      madeBy: { kind: 'change_stream', pipeline: 'cdc-applier shop', engine: 'cdc', file: 'values.yaml' },
    }),
  ],
  terms: [],
  problems: [],
  pipelines,
  ...more,
});

async function open(route: string, content: Catalog) {
  location.hash = route;
  await act(async () => {
    render(
      <PortalProvider catalog={content}>
        <App />
      </PortalProvider>,
    );
  });
  const heading = screen.getByRole('heading', {
    name: route === 'home' ? 'Runs of the pipelines' : 'Last run',
  });
  return (heading.parentElement as HTMLElement).textContent ?? '';
}

beforeEach(() => {
  vi.stubGlobal('scrollTo', () => {});
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it('says when a table was made, in UTC, and how long the run took', async () => {
  const text = await open('table-sales', catalog([daily({})], step('done')));
  expect(text).toContain('Succeeded This table was made.');
  expect(text).toContain('Started on 1 May 2026, 02:17 UTC, took 14 minutes.');
  expect(screen.getByText('Loaded').nextSibling?.textContent, 'the age belongs to the lake').toBe(
    'Not connected yet',
  );
});

it.each<[Step['state'], Partial<Pipeline>, string]>([
  ['failed', { failed: ['gold_sales'] }, 'FailedThe step that makes this table failed.'],
  ['blocked', { failed: ['silver_orders'] }, 'because a step before it failed: silver_orders.'],
  [
    'done',
    { failed: ['gold_stock'] },
    'This table was made. Another step of the pipeline failed: gold_stock.',
  ],
])('tells a table that is %s from the rest of a failed run', async (state, more, expected) => {
  const content = catalog([daily({ run: { state: 'failed', ...RUN }, ...more })], step(state));
  const text = await open('table-sales', content);
  expect(text.replace('Failed ', 'Failed')).toContain(expected);
  expect(text).toContain('The pipeline: failed.');
});

it('says that a step tries again by itself, and how the run before ended', async () => {
  const run = { state: 'running', started: RUN.started, ended: null } as const;
  const pipeline = daily({ run, before: 'failed', retrying: ['gold_sales'] });
  const text = await open('table-sales', catalog([pipeline], step('retry')));
  expect(text).toContain('Waits to try again');
  expect(text).toContain('(try 1 of 3)');
  expect(text).toContain('Started on 1 May 2026, 02:17 UTC, not finished yet. The run before it failed.');
  expect(text).not.toContain('Succeeded');
});

it('has no tick without a result', async () => {
  const cases: [Pipeline[], string][] = [
    [[daily({})], 'does not say how the step that makes this table ended'],
    [[daily({ run: null, paused: true })], 'has never run. The pipeline is switched off (paused)'],
    [
      [daily({ run: null, unknown: 'Airflow does not know this pipeline.' })],
      'We cannot tell: Airflow does not',
    ],
    [[], 'We cannot tell'],
  ];
  for (const [pipelines, expected] of cases) {
    const text = await open('table-sales', catalog(pipelines));
    expect(text).toContain(expected);
    expect(text).not.toContain('✓');
    cleanup();
  }
});

it('says that no pipeline makes a live table, also without Airflow', async () => {
  for (const pipelines of [undefined, [daily({})]]) {
    expect(await open('table-live', catalog(pipelines))).toContain('no pipeline makes this table');
    cleanup();
  }
});

it('lists at home what failed or runs, with the tables that were not made', async () => {
  const pipelines = [
    daily({ run: { state: 'failed', ...RUN }, failed: ['silver_orders'] }),
    daily({ id: 'shop__hourly', run: { state: 'running', started: RUN.started, ended: null } }),
    daily({
      id: 'shop__early',
      run: { state: 'running', started: RUN.started, ended: null },
      failed: ['a'],
      retrying: ['b'],
    }),
    daily({ id: 'shop__weekly', late: RUN.started }),
    daily({ id: 'shop__good' }),
    daily({ id: 'shop__off', run: null, paused: true }),
  ];
  const text = await open('home', catalog(pipelines, step('blocked')));
  expect(text).toContain('shop__daily×Failed');
  expect(text).toContain('Failed: silver_orders. Not made in this run: Real sales.');
  expect(text).toContain('shop__hourly…Running now');
  expect(text).toContain('shop__early×Failed');
  expect(text).toContain('A run should have started on 1 May 2026, 02:17 UTC, and did not.');
  expect(text).toContain('The last run succeeded: shop__good.');
  expect(text).toContain('Never ran: shop__off.');
  expect(text).toContain('no run starts by itself: shop__off.');
});

it('says that Airflow is away or not connected, and shows the rest', async () => {
  const away = { connections: tools([], { orchestrator: 'Airflow does not answer.' }) };
  for (const route of ['home', 'table-sales']) {
    expect(await open(route, catalog(undefined, undefined, away))).toContain(
      'Cannot be read now. Airflow does not answer. Missing here:',
    );
    expect(screen.getByRole('main').textContent).toContain('Real sales');
    cleanup();
    expect(await open(route, catalog(undefined))).toContain('Not connected yet:');
    cleanup();
  }
});
