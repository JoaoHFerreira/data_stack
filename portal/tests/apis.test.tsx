// @vitest-environment jsdom
import { act, cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { App } from '../src/App';
import { PortalProvider } from '../src/state';
import type { Catalog, PublishedApi, Table } from '../src/types';
import { tools } from './tools';

const user = userEvent.setup();
const table = (more: Partial<Table>): Table => ({
  ...{ id: 'gold-shop-sales', name: 'sales', title: 'Sales table', layer: 'gold', domain: 'Shop' },
  ...{ owner: 'data-team', meaning: 'Money per day', refresh: 'Every day', age: null },
  ...{ path: 'gold/shop/sales', described: true, checks: [], inputs: [], columns: [], ...more },
});
const from = (name: string, ...refs: `${string}.${string}`[]) =>
  ({ name, title: name, type: 'number', meaning: '', from: refs }) as const;
const SALES = table({
  inputs: ['silver-shop-orders'],
  columns: [from('gross', 'silver-shop-orders.price'), from('tax', 'silver-shop-orders.tax')],
  rowDeciders: [{ column: 'silver-shop-orders.state', why: 'a filter' }],
});
const ORDERS = table({
  ...{
    id: 'silver-shop-orders',
    name: 'orders',
    title: 'Orders',
    layer: 'silver',
    path: 'silver/shop/orders',
  },
  columns: ['price', 'tax', 'state'].map((name) => ({ ...from(name), generated: true })),
  rowDeciders: [],
});
const VERSION = {
  version: 1,
  numbers: [{ name: 'net', title: 'Net sales', meaning: 'What is left after refunds.', unit: 'amount' }],
  splitBy: ['day', 'currency'],
  ended: false,
};
const API: PublishedApi = {
  ...{ id: 'api-shop-sales', name: 'shop/sales', file: 'analytics/apis/shop/sales.yaml', title: 'Sales' },
  ...{ meaning: 'What was sold.', owner: 'data-team', table: 'gold-shop-sales', path: 'gold/shop/sales' },
  ...{ versions: [VERSION], columns: ['gross'] },
  example: '/data/shop/sales/v1?numbers=net&split=day:month,currency',
};
const NEXT: PublishedApi = { ...API, id: 'api-shop-next', name: 'shop/next', title: 'Better sales' };
const ENDED = { ...VERSION, oldSince: '2026-06-01', lastDay: '2026-09-30', ended: true };

async function open(route: string, ...apis: PublishedApi[]) {
  location.hash = route;
  const catalog: Catalog = {
    ...{ connections: tools(['lineage']), version: 'abc', owners: [], domains: [] },
    ...{ tables: [SALES, ORDERS], terms: [], problems: [], apis },
  };
  await act(async () => {
    render(
      <PortalProvider catalog={catalog}>
        <App />
      </PortalProvider>,
    );
  });
  return screen.getByRole('main').textContent ?? '';
}

beforeEach(() => {
  vi.stubGlobal('scrollTo', () => {});
  localStorage.clear();
  sessionStorage.clear();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it('is found on the home page, in the search and on its table', async () => {
  expect(await open('home', API)).not.toContain('Sample.');
  expect(screen.getByRole('link', { name: 'Sales' }).getAttribute('href')).toBe('#api-shop-sales');
  cleanup();
  await open('data', API);
  const list = () => screen.queryByRole('heading', { name: 'APIs for programs' })?.closest('section');
  expect(
    within(list() as HTMLElement)
      .getByRole('link')
      .getAttribute('href'),
  ).toBe('#api-shop-sales');
  await user.type(screen.getByRole('searchbox'), 'refunds');
  expect(list(), 'by what a number means').toBeTruthy();
  await user.type(screen.getByRole('searchbox'), ' nowhere');
  expect(list()).toBeUndefined();
  cleanup();
  const text = await open('table-gold-shop-sales', API);
  expect(text).toContain('Used bySales (API)');
  expect(text).toContain('APIs that use it');
});

it('says what it gives, who can ask, and how', async () => {
  const text = await open('api-shop-sales', API);
  for (const part of [
    '/data/shop/sales',
    'What was sold.',
    'data-team',
    'Version 1',
    'What is left after refunds.',
  ])
    expect(text).toContain(part);
  expect(text).toContain('Only programs on the computer where it runs.');
  expect(text).toContain('http://localhost:8200/data/shop/sales/v1?numbers=net&split=day:month,currency');
  await user.click(screen.getByRole('button', { name: 'Python' }));
  expect(screen.getByRole('main').textContent).toContain('"split": "day:month,currency",');
  expect(text).not.toMatch(/Ends on|Stopped|Ended/);
});

it('does not look as if somebody could already ask for one', async () => {
  expect(await open('home', API)).toContain('A sample: nobody can ask for one yet');
  cleanup();
  expect(await open('create-api', API)).toContain('Sample. Nobody can ask for an API or a key here yet.');
});

it('says why it is stopped, when it ends and what takes its place', async () => {
  const last = { ...ENDED, ended: false };
  const text = await open(
    'api-shop-sales',
    { ...API, versions: [last], stopped: 'Wrong.', instead: 'shop/next' },
    NEXT,
  );
  expect(text).toContain('Stopped for now. It gives no data. Why: Wrong. And it ends on 30 Sept 2026.');
  expect(screen.getByRole('link', { name: 'Better sales' }).getAttribute('href')).toBe('#api-shop-next');
  cleanup();
  const ended = {
    ...API,
    versions: [ENDED],
    example: undefined,
    columns: [],
    table: 'gold-shop-gone',
    path: 'gold/shop/gone',
  };
  const after = await open('api-shop-sales', ended);
  expect(after).toContain('Ended on 30 Sept 2026. Nothing takes its place. Ask data-team.');
  expect(after).toContain('gold/shop/gone');
  expect(after).not.toContain('Ask it');
  cleanup();
  expect(await open('api-shop-sales', { ...ended, insteadHidden: true })).toContain(
    'Something that you may not see takes its place: ask data-team.',
  );
  cleanup();
  expect(await open('home', ended)).toContain('No API yet');
  cleanup();
  expect(await open('api-shop-other', API)).toContain('This API does not exist.');
});

it('warns whoever changes a column that an API needs', async () => {
  const ask = async (column: string, api: PublishedApi, id = 'silver-shop-orders') => {
    cleanup();
    await open(`lineage-${id}`, api);
    await user.selectOptions(screen.getByLabelText('Column'), column);
    return screen.getByRole('status').textContent;
  };
  const gets = 'Programs get it, or a number that changes with it, from the APIs Sales.';
  expect(await ask('price', API)).toContain(gets);
  expect(await ask('gross', API, 'gold-shop-sales')).toContain(gets);
  expect(await ask('gross', API, 'gold-shop-sales')).not.toContain('Nothing uses it');
  expect(await ask('tax', API)).not.toContain('Programs');
  expect(await ask('state', API)).toContain(
    'which rows are in Ready to use: Sales table, and so in the APIs Sales.',
  );
  const unsure = 'We cannot tell whether these APIs use it: Sales.';
  expect(await ask('tax', { ...API, columnsUnknown: true }, 'gold-shop-sales')).toContain(unsure);
  expect(await ask('tax', { ...API, versions: [ENDED] }, 'gold-shop-sales')).toContain(
    'Nothing uses it after this.',
  );
});
