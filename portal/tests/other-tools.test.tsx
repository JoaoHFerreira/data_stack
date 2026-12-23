// @vitest-environment jsdom
import { act, cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it } from 'vitest';
import { App } from '../src/App';
import { PortalProvider } from '../src/state';
import type { Catalog, Connection, Table } from '../src/types';

/** The same pages with tools that this platform does not have: each name comes from the catalog. */
const connected = (kind: Connection['kind'], title: string): Connection => ({
  kind,
  title,
  state: 'connected',
});
const SALES: Table = {
  id: 'gold-shop-sales',
  name: 'sales',
  title: 'Sales',
  layer: 'gold',
  domain: 'Shop',
  owner: 'data-team',
  meaning: 'Sales per day',
  refresh: 'Every day',
  age: null,
  checks: [],
  columns: [],
  inputs: [],
  described: true,
  madeBy: {
    kind: 'orchestrator',
    pipeline: 'shop__daily',
    engine: 'duckdb',
    file: 'daily.yaml',
    task: 'sales',
  },
  dashboards: [
    { name: 'Sales', link: 'http://bi/7' },
    { name: 'Stock', link: null },
  ],
  watch: { unknown: [] },
};
const CATALOG: Catalog = {
  connections: [
    connected('files', 'Files'),
    connected('orchestrator', 'Dagster'),
    connected('dataviz', 'Superset'),
    connected('monitoring', 'CloudWatch'),
  ],
  owners: ['data-team'],
  domains: ['shop'],
  version: null,
  terms: [],
  problems: [],
  tables: [SALES],
  pipelines: [],
  monitoring: { alerts: [], unknown: ['No rule.'], dashboards: { title: 'Kibana', link: 'http://more' } },
};

beforeEach(() => {
  globalThis.scrollTo = () => {};
  localStorage.clear();
});
afterEach(cleanup);

async function open(route: string) {
  location.hash = route;
  await act(async () => {
    render(
      <PortalProvider catalog={CATALOG}>
        <App />
      </PortalProvider>,
    );
  });
  return screen.getByRole('main').textContent ?? '';
}

it('names the tools that are connected, and no other', async () => {
  const table = await open('table-gold-shop-sales');
  expect(table).toContain('We cannot tell: Dagster said nothing about the pipeline shop__daily.');
  expect(table).toContain('Open in Superset');
  expect(table).toContain('Not in Superset yet');
  cleanup();
  const home = await open('home');
  expect(home).toContain('Dagster has no pipelines.');
  expect(home).toContain('Unknown: CloudWatch cannot tell');
  expect(home).toContain('Open the dashboards in Kibana');
  expect(table + home).not.toMatch(/Airflow|Metabase|Prometheus|Grafana|Trino/);
});
