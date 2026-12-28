// @vitest-environment jsdom
// A table without rules says that nothing checks it, and no page calls it checked.
import { act, cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../src/App';
import { TABLES } from '../src/samples/catalog';
import { PortalProvider } from '../src/state';
import type { Catalog, Kind, Table } from '../src/types';
import { tools } from './tools';

const NOTHING = 'Nothing checks this table yet.';
const AS_IN_SYSTEM = 'It shows what the source system holds.';
/** Words that promise that somebody looked at the data. */
const PROMISE =
  /\bchecked\b|without repeats|no repeats|checks? (passed|found)|all (rows )?pass|validated|verified/i;

const table = (id: string, layer: Table['layer'], more: Partial<Table>): Table => ({
  id,
  name: 'orders',
  title: id,
  layer,
  domain: 'Shop',
  owner: 'data-team',
  meaning: 'One row per order',
  refresh: 'Every day',
  age: null,
  checks: [],
  columns: [],
  inputs: [],
  ...more,
});
const RULES = [{ text: 'order_id: never empty', action: 'If not, the row is set aside' }];
const UNCHECKED = [
  table('source-shop-orders', 'source', {
    system: 'PostgreSQL, database shop',
  }),
  table('bronze-shop-orders', 'bronze', { inputs: ['source-shop-orders'] }),
  table('silver-live-orders', 'silver', {
    inputs: ['source-shop-orders'],
    changesOnly: true,
  }),
];
const CHECKED = [
  table('silver-shop-orders', 'silver', {
    inputs: ['bronze-shop-orders'],
    checks: RULES,
  }),
  table('gold-shop-sales', 'gold', {
    inputs: ['silver-shop-orders'],
    checks: RULES,
  }),
];
const catalog = (tables: Table[], connected: Kind[] = []): Catalog => ({
  connections: tools(connected),
  owners: ['data-team'],
  domains: ['shop'],
  version: 'abc1234',
  tables,
  terms: [],
  problems: [],
});
const LIVE_RESULTS = 'Tables that follow a database live have no stored results of checks.';
/** As the server sends them with the lake: a live table says why it has no results. */
const withLake = (tables: Table[]) =>
  catalog(
    tables.map((item) =>
      item.id === 'silver-live-orders'
        ? { ...item, noResults: LIVE_RESULTS }
        : item.checks.length > 0
          ? {
              ...item,
              ranDays: [0],
              checks: item.checks.map((check) => ({ ...check, failed: 0 })),
            }
          : item,
    ),
    ['lake', 'quality'],
  );

/** What a person can read on the page: its text, its tooltips and the names for screen readers. */
async function open(route: string, known?: Catalog) {
  location.hash = route;
  await act(async () => {
    render(
      <PortalProvider catalog={known}>
        <App />
      </PortalProvider>,
    );
  });
  const hints = [...document.body.querySelectorAll('[title], [aria-label]')].map(
    (item) => `${item.getAttribute('title') ?? ''} ${item.getAttribute('aria-label') ?? ''}`,
  );
  return [document.body.textContent, ...hints].join('\n');
}

beforeEach(() => {
  vi.stubGlobal('scrollTo', () => {});
  vi.stubGlobal('fetch', async () => ({
    ok: false,
    json: async () => ({ error: 'Away.' }),
  }));
  localStorage.clear();
  sessionStorage.clear();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe.each([
  ['without the lake', (tables: Table[]) => catalog(tables)],
  ['with the lake', withLake],
])('%s', (_, known) => {
  it('says on a raw and on a live table that nothing checks it', async () => {
    for (const id of ['bronze-shop-orders', 'silver-live-orders']) {
      const text = await open(`table-${id}`, known(UNCHECKED));
      expect(text, id).toContain(`Checks${NOTHING} ${AS_IN_SYSTEM}`);
      expect(text, id).not.toMatch(/stored results|results of these checks|what the checks found/);
      cleanup();
    }
  });

  it('says of a table of a company system that nothing here checks it', async () => {
    const text = await open('table-source-shop-orders', known(UNCHECKED));
    expect(text).toContain('Nothing here checks this table.');
  });

  it('does not say it of a clean or a ready table with rules', async () => {
    for (const { id } of CHECKED) {
      const text = await open(`table-${id}`, known([...UNCHECKED, ...CHECKED]));
      expect(text, id).toContain('order_id: never empty');
      expect(text, id).not.toContain('Nothing checks');
      cleanup();
    }
  });

  it('calls no table without rules checked, on any page', async () => {
    const ids = UNCHECKED.map(({ id }) => id);
    const routes = ['home', 'data', 'help', 'lineage']
      .concat(ids.map((id) => `table-${id}`))
      .concat(ids.map((id) => `lineage-${id}`));
    for (const route of routes) {
      expect(await open(route, known(UNCHECKED)), route).not.toMatch(PROMISE);
      cleanup();
    }
  });
});

it('says that checks could not be read, and not that there are none', async () => {
  const unread = UNCHECKED.map((item) =>
    item.id === 'silver-live-orders' ? { ...item, checksUnread: true } : item,
  );
  const text = await open('table-silver-live-orders', catalog(unread, ['lake', 'quality']));
  expect(text).toContain('The checks of this table could not be read. The home page names the file.');
  expect(text).not.toContain('Nothing checks');
  expect(text).not.toMatch(PROMISE);
});

it('tells rules without results from no rules', async () => {
  const known = [...UNCHECKED, ...CHECKED];
  const away = await open('table-silver-shop-orders', catalog(known));
  expect(away).toContain('Not connected yet: the results of these checks.');
  cleanup();
  const never = known.map((item) => (item.checks.length ? { ...item, ranDays: [] } : item));
  const connected = await open('table-silver-shop-orders', catalog(never, ['lake', 'quality']));
  expect(connected).toContain('No result of a run in the last 14 days.');
  expect(connected).not.toContain('Nothing checks');
});

it('says it in the sample too, and calls no sample table without rules checked', async () => {
  const unchecked = TABLES.filter((item) => item.checks.length === 0);
  expect(unchecked.map(({ layer }) => layer)).toContain('bronze');
  for (const { id, layer } of unchecked) {
    const text = await open(`table-${id}`);
    expect(text, id).toContain(layer === 'source' ? 'Nothing here checks this table.' : NOTHING);
    expect(text, id).not.toMatch(PROMISE);
    cleanup();
  }
  for (const route of ['home', 'data', 'help', 'lineage']) {
    expect(await open(route), route).not.toMatch(PROMISE);
    cleanup();
  }
  expect(screen.queryByText(NOTHING)).toBeNull();
});
