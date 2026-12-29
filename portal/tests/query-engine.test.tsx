// @vitest-environment jsdom
import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { App } from '../src/App';
import { PortalProvider } from '../src/state';
import type { Catalog, Column, Table } from '../src/types';
import { tools } from './tools';

const user = userEvent.setup();
const SALES = 'gold-shop-sales';
const column = (name: string, title: string, type: Column['type'], more = {}): Column => ({
  name,
  title,
  type,
  meaning: '',
  from: [],
  ...more,
});
const table = (id: string, layer: Table['layer'], title: string, more: Partial<Table>): Table => ({
  id,
  name: 'sales',
  title,
  layer,
  domain: 'Shop',
  owner: 'data-team',
  meaning: 'Sales of each day',
  refresh: 'Every day',
  age: null,
  checks: [],
  columns: [],
  inputs: [],
  path: `${layer}/shop/sales`,
  ...more,
});
const CATALOG: Catalog = {
  connections: tools(['query_engine']),
  owners: ['data-team'],
  domains: ['shop'],
  version: null,
  terms: [],
  problems: [],
  tables: [
    table('silver-shop-orders', 'silver', 'Orders', {}),
    table('silver-shop-refunds', 'silver', 'Refunds', {}),
    table(SALES, 'gold', 'Real sales', {
      sql: 'SELECT 1',
      inputs: ['silver-shop-orders', 'silver-shop-refunds'],
      ask: { numbers: ['net', 'orders'], splits: ['day', 'currency', 'country'], money: ['net'] },
      columns: [
        column('day', 'Day', 'date', { key: true }),
        column('currency', 'Currency', 'text', { key: true }),
        column('country', 'Country', 'text', { key: true }),
        column('net', 'Net amount', 'number'),
        column('gross', 'Gross amount', 'number'),
        column('refund', 'Refund amount', 'number'),
        column('orders', 'Orders', 'number'),
        column('average', 'Average order', 'number'),
      ],
    }),
  ],
};
const ROWS = [
  ['2026-06-01', 'BRL', 75],
  ['2026-05-01', 'BRL', 1234.5],
];
const ORIGIN = {
  count: 2,
  numbers: [
    {
      column: 'net',
      value: 75,
      parts: [
        { sign: 1, column: 'gross', value: 100 },
        { sign: -1, column: 'refund', value: 25 },
      ],
    },
  ],
  columns: ['day', 'net'],
  rows: [
    ['2026-06-02', 50],
    ['2026-06-01', 25],
  ],
};

type Reply = { status?: number; body: unknown } | 'never';
let asked: { path: string; body: unknown; signal?: AbortSignal }[];
let replies: Record<string, Reply>;

beforeEach(() => {
  vi.stubGlobal('scrollTo', () => {});
  localStorage.clear();
  asked = [];
  replies = {
    'api/query_engine/ask': { body: { rows: ROWS, more: false, sql: 'SELECT sum(net)' } },
    'api/query_engine/explain': { body: ORIGIN },
    [`api/query_engine/values/${SALES}/country`]: { body: { values: ['BR', 'US'], more: false } },
  };
  vi.stubGlobal('fetch', (path: string, init: RequestInit = {}) => {
    asked.push({
      path,
      body: init.body && JSON.parse(String(init.body)),
      signal: init.signal ?? undefined,
    });
    const reply = replies[path];
    if (!reply || reply === 'never') return new Promise(() => {});
    const { status = 200, body } = reply;
    return Promise.resolve({ ok: status < 300, status, json: async () => body });
  });
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

async function open(route: string, catalog = CATALOG) {
  location.hash = route;
  await act(async () => {
    render(
      <PortalProvider catalog={catalog}>
        <App />
      </PortalProvider>,
    );
  });
}
const text = () => screen.getByRole('main').textContent ?? '';
const lastAsked = () => asked.filter(({ path }) => path === 'api/query_engine/ask').at(-1);
const withSales = (more: Partial<Table>): Catalog => ({
  ...CATALOG,
  tables: CATALOG.tables.map((item) => (item.id === SALES ? { ...item, ...more } : item)),
});

it('asks a first question by itself, and sends a choice and no SQL', async () => {
  await open(`table-${SALES}`);
  await waitFor(() => expect(text()).toContain('1,234.5'));
  expect(lastAsked()?.body).toEqual({
    base: SALES,
    measures: [{ operation: 'sum', column: `${SALES}.net` }],
    groups: [{ column: `${SALES}.day`, by: 'month' }, { column: `${SALES}.currency` }],
    filters: [],
  });
  expect(text()).toContain('2026-05');
  expect(text()).toContain('adding them up would be wrong: gross amount, refund amount, average order');
  expect(screen.queryByRole('note'), 'it is not a sample').toBeNull();
});

it('explains a number down to the last rows that may be shown, and says where it stops', async () => {
  await open(`table-${SALES}`);
  await user.click((await screen.findAllByRole('button', { name: 'Explain' }))[0] as HTMLElement);
  await waitFor(() => expect(text()).toContain('Added up from 2 rows of this table'));
  expect(asked.at(-1)?.body).toMatchObject({ labels: ['2026-06-01', 'BRL'] });
  expect(text()).toContain('Net amount: 75 = Gross amount 100 − Refund amount 25');
  expect(text()).toContain('counted from Orders and Refunds. We cannot show those rows here');
});

it('does not explain what the numbers do not prove', async () => {
  const [number] = ORIGIN.numbers;
  replies['api/query_engine/explain'] = { body: { ...ORIGIN, numbers: [{ ...number, parts: [] }] } };
  await open(`table-${SALES}`);
  await user.click((await screen.findAllByRole('button', { name: 'Explain' }))[0] as HTMLElement);
  await waitFor(() => expect(text()).toContain('Added up from'));
  expect(text()).toContain('Net amount: 75Added');
});

it('asks again when the choice changes, stops the older question, and never mixes the answers', async () => {
  await open(`table-${SALES}`);
  await waitFor(() => expect(text()).toContain('1,234.5'));
  const before = lastAsked();
  replies['api/query_engine/ask'] = 'never';
  await user.click(screen.getByRole('checkbox', { name: 'Total orders' }));
  expect(text()).not.toContain('1,234.5');
  expect(text()).toContain('Asking...');
  expect(before?.signal?.aborted).toBe(true);
  await waitFor(() => expect(lastAsked()?.body).toMatchObject({ measures: [{}, {}] }));
  const running = lastAsked();
  expect(running?.signal?.aborted).toBe(false);
  await act(async () => {
    location.hash = 'help';
  });
  await waitFor(() => expect(running?.signal?.aborted).toBe(true));
});

it('filters by the names that are in the table', async () => {
  await open(`table-${SALES}`);
  await user.selectOptions(screen.getByLabelText('Add a filter'), `${SALES}.country`);
  expect(text()).toContain('Give each filter a value');
  await waitFor(() => expect(screen.getByLabelText('Country: value').tagName).toBe('SELECT'));
  await user.selectOptions(screen.getByLabelText('Country: value'), 'BR');
  await waitFor(() =>
    expect(lastAsked()?.body).toMatchObject({
      filters: [{ column: `${SALES}.country`, is: 'is', value: 'BR' }],
    }),
  );
});

it('compares no two currencies in one picture', async () => {
  replies['api/query_engine/ask'] = {
    body: { rows: [...ROWS, ['2026-05-01', 'USD', 9]], more: true, sql: '' },
  };
  await open(`table-${SALES}`);
  const result = within(screen.getByRole('complementary', { name: 'Result' }));
  await waitFor(() => expect(result.getByRole('table')).toBeTruthy());
  expect(result.queryByRole('figure')).toBeNull();
  expect(text()).toContain('There are more rows than fit here');
});

it('says why there is no answer, and lets the person ask again', async () => {
  replies['api/query_engine/ask'] = {
    status: 503,
    body: { error: 'This takes too long, so it was stopped.' },
  };
  await open(`table-${SALES}`);
  await waitFor(() => expect(text()).toContain('This takes too long'));
  replies['api/query_engine/ask'] = { body: { rows: [], more: false, sql: '' } };
  await user.click(screen.getByRole('button', { name: 'Ask again' }));
  await waitFor(() => expect(text()).toContain('No row passes these filters.'));
});

it('without Trino the rest of the table stays, and nothing is asked', async () => {
  for (const [catalog, words] of [
    [{ ...withSales({ ask: undefined }), connections: tools() }, 'Not connected yet: the numbers'],
    [
      {
        ...withSales({ ask: undefined }),
        connections: tools([], { query_engine: 'The query engine does not answer.' }),
      },
      'Cannot be read now. The query engine does not answer.',
    ],
    [withSales({ ask: undefined, noAsk: 'It is not there yet.' }), 'cannot be asked now. It is not there'],
  ] as [Catalog, string][]) {
    await open(`table-${SALES}`, catalog);
    expect(text()).toContain(words);
    expect(text()).toContain('Sales of each day');
    cleanup();
  }
  await open('table-silver-shop-orders');
  expect(text()).not.toContain('Ask this table');
  expect(text()).not.toContain('Read it with SQL');
  expect(asked).toEqual([]);
});

it('says why combining tables is still a sample, and what works', async () => {
  await open('create-gold');
  expect(screen.getByRole('note').textContent).toContain('Sample.');
  expect(text()).toContain('Combining the real tables works when');
  expect(screen.getByRole('link', { name: 'Real sales' })).toBeTruthy();
});

const SHARE = {
  name: 'refunded_share',
  title: 'Share refunded',
  meaning: 'How much of it went back.',
  unit: 'share',
  owner: 'data-team',
  splitBy: ['day', 'currency'],
  file: 'analytics/metrics/shop/refunded_share.yaml',
  rule: { title: 'Refunds', text: [], file: 'docs/business-rules.md' },
};
const withShare = (more = {}) =>
  withSales({
    numbers: [SHARE],
    ask: {
      numbers: ['net', 'orders'],
      splits: ['day', 'currency', 'country'],
      money: ['net'],
      shared: [
        { name: SHARE.name, title: SHARE.title, unit: 'share', money: true, splits: ['day', 'currency'] },
      ],
      ...more,
    },
  });

it('asks a shared number by its name, and an empty one is not 0%', async () => {
  replies['api/query_engine/ask'] = {
    body: {
      rows: [
        ['2026-06-01', 'BRL', 0.0525],
        ['2026-05-01', 'BRL', null],
      ],
      more: false,
      sql: '',
    },
  };
  await open(`table-${SALES}`, withShare());
  await user.click(screen.getByRole('checkbox', { name: 'Total net amount' }));
  await user.click(screen.getByRole('checkbox', { name: 'Share refunded' }));
  await waitFor(() => expect(text()).toContain('5.3%'));
  expect(lastAsked()?.body).toMatchObject({
    measures: [{ operation: 'shared', column: `${SALES}.refunded_share` }],
  });
  expect(JSON.stringify(lastAsked()?.body)).not.toContain('nullif');
  expect(within(screen.getByRole('table', { name: 'Result' })).getByText('No value')).toBeTruthy();
  expect(text()).not.toMatch(/\b0%/);
});

it.each([
  [true, 'Made of refund amount 25 and gross amount 100.'],
  [false, 'These parts do not give this number, so do not rely on it.'],
])('shows what a shared number is made of (agrees: %s)', async (agrees, expected) => {
  replies['api/query_engine/ask'] = { body: { rows: [['2026-06-01', 'BRL', 0.25]], more: false, sql: '' } };
  const parts = [
    { sign: 1, column: 'refund', value: 25 },
    { sign: 1, column: 'gross', value: 100 },
  ];
  replies['api/query_engine/explain'] = {
    body: { ...ORIGIN, numbers: [{ column: SHARE.name, value: 0.25, parts, agrees }] },
  };
  await open(`table-${SALES}`, withShare());
  await user.click(screen.getByRole('checkbox', { name: 'Total net amount' }));
  await user.click(screen.getByRole('checkbox', { name: 'Share refunded' }));
  await user.click(await screen.findByRole('button', { name: 'Explain' }));
  await waitFor(() => expect(text()).toContain(expected));
  expect(text()).toContain('Share refunded: 25%');
  expect(text().includes('do not rely on it')).toBe(!agrees);
});

it('offers for a shared number only the splits of its file, and says which one is in the way', async () => {
  await open(`table-${SALES}`, withShare());
  const splits = () =>
    within(screen.getByLabelText('Add a split'))
      .getAllByRole('option')
      .map((option) => option.textContent);
  expect(splits()).toContain('Country');
  await user.selectOptions(screen.getByLabelText('Add a split'), 'Country');
  await user.click(screen.getByRole('checkbox', { name: 'Share refunded' }));
  expect(text()).toContain('Share refunded cannot be split or filtered by country. Remove it.');
  await user.click(screen.getByRole('button', { name: 'Remove Country' }));
  expect(text()).not.toContain('cannot be split');
  expect(splits()).not.toContain('Country');
});

it('does not call a column impossible that can be asked by its name', async () => {
  const wrong = /adding them up would be wrong:[^.]*orders/;
  const ask = { numbers: ['net'], splits: ['day', 'currency'], money: ['net'] };
  await open(`table-${SALES}`, withSales({ ask }));
  expect(text()).toMatch(wrong);
  cleanup();
  const orders = { ...SHARE, name: 'number_of_orders', title: 'Orders', unit: 'count' };
  const shared = [{ name: orders.name, title: orders.title, unit: 'count', money: true, splits: ['day'] }];
  await open(`table-${SALES}`, withSales({ numbers: [orders], ask: { ...ask, shared } }));
  expect(screen.getByRole('checkbox', { name: 'Orders' })).toBeTruthy();
  expect(text()).not.toMatch(wrong);
});

it('says why a shared number cannot be asked', async () => {
  const refused = [{ title: 'Share refunded', why: 'its file has a mistake: x' }];
  await open(`table-${SALES}`, withShare({ shared: undefined, refused }));
  expect(text()).toContain('Share refunded cannot be asked: its file has a mistake: x.');
  expect(screen.queryByRole('checkbox', { name: 'Share refunded' })).toBeNull();
});
