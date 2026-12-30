// @vitest-environment jsdom
import { act, cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { App } from '../src/App';
import { PortalProvider } from '../src/state';
import type { Catalog, Column, SharedNumber, Table } from '../src/types';
import { tools } from './tools';

const user = userEvent.setup();
const column = (name: string, more: Partial<Column> = {}): Column => ({
  ...{ name, title: name, type: 'text', stored: 'varchar', meaning: '', from: [], ...more },
});
const number = (name: string, unit: string, splitBy: string[]): SharedNumber => ({
  ...{ name, title: `The ${name}`, meaning: `What ${name} is`, unit, owner: 'data-team', splitBy },
  ...{ file: `analytics/metrics/shop/${name}.yaml`, rule: { title: '', text: [], file: '' } },
});
const table = (id: string, more: Partial<Table>): Table => ({
  ...{ id, name: id, title: id, layer: 'gold', domain: 'Shop', owner: 'data-team', meaning: 'A table.' },
  ...{ refresh: 'Every day', age: null, checks: [], columns: [], inputs: [], described: true, ...more },
});
const SALES = table('gold-shop-sales', {
  ...{ title: 'Sales', path: 'gold/shop/sales' },
  columns: [
    column('day', { type: 'date', stored: 'date', key: true }),
    column('paid_on', { type: 'date', stored: 'date' }),
    column('currency'),
    column('country'),
    column('email', { personal: true }),
    column('net', { type: 'number', stored: 'decimal(18,2)' }),
  ],
  numbers: [
    number('money', 'amount', ['day', 'paid_on', 'currency', 'email']),
    number('orders', 'count', ['day', 'paid_on', 'currency', 'country', 'email']),
  ],
});
const CATALOG: Catalog = {
  connections: tools(['code_host']),
  ...{ owners: ['data-team'], domains: ['shop'], version: null, terms: [], problems: [], proposals: [] },
  tables: [
    SALES,
    table('gold-shop-bare', { title: 'Without numbers', path: 'gold/shop/bare' }),
    table('silver-shop-orders', { title: 'Orders', layer: 'silver', path: 'silver/shop/orders' }),
  ],
  apis: [
    {
      ...{ id: 'api-shop-taken', name: 'shop/taken', file: 'x', title: 'Taken', meaning: '', owner: '' },
      ...{ table: 'gold-shop-sales', path: 'gold/shop/sales', versions: [], columns: [] },
    },
  ],
};
const PROPOSAL = {
  ...{ id: 'a', title: 'New API: Money', state: 'waiting', where: 'portal/a', files: ['a.yaml'] },
  sent: '2026-12-30T10:00:00Z',
};

function server(preview: object) {
  const asked: [string, unknown][] = [];
  vi.stubGlobal('fetch', async (path: string, options?: RequestInit) => {
    asked.push([path, options?.body && JSON.parse(String(options.body))]);
    const body = path.endsWith('preview') ? preview : path.endsWith('propose') ? PROPOSAL : CATALOG;
    return new Response(JSON.stringify(body));
  });
  return (name: string) => asked.filter(([path]) => path.endsWith(name)).map(([, body]) => body);
}
async function open(route: string, catalog: Catalog = CATALOG) {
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
const tick = (name: string | RegExp) => user.click(screen.getByRole('checkbox', { name }));
const next = () => user.click(screen.getByRole('button', { name: 'Next' }));
const write = (label: string, value: string) => user.type(screen.getByLabelText(label), value);
const send = () => screen.getByRole('button', { name: 'Send for review' }) as HTMLButtonElement;
const FILE = { path: 'analytics/apis/shop/money_per_day.yaml', content: 'title: Money per day' };

beforeEach(() => {
  vi.stubGlobal('scrollTo', () => {});
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

async function toLastStep() {
  await open('create-api-gold-shop-sales');
  await tick(/The money/);
  await next();
  await tick('day');
  await tick('currency');
  await next();
  await write('Name', 'Money per day');
  await write('What does it give?', 'Money of each day');
  await write('What is it for?', 'The website');
  await next();
}

it('sends the choices, and no file', async () => {
  const asked = server({ title: 'New API', files: [FILE], problems: [], warnings: ['It can be one order.'] });
  await toLastStep();
  expect(await screen.findByText('1 new file')).toBeTruthy();
  expect(screen.queryByRole('note'), 'nothing here is a sample').toBeNull();
  expect(text()).toContain('It can be one order.');
  expect(text()).toContain('there are no keys yet');
  expect(text(), 'an API has no pipeline').not.toContain('pipeline on once');
  expect(asked('propose')).toEqual([]);
  await user.click(send());
  const wanted = {
    ...{ version: 1, kind: 'give-data', table: 'gold-shop-sales', domain: 'shop', name: 'money_per_day' },
    ...{ title: 'Money per day', meaning: 'Money of each day', owner: 'data-team' },
    ...{ numbers: ['money'], splitBy: ['day', 'currency'], purpose: 'The website' },
  };
  expect(asked('preview')).toEqual([wanted]);
  expect(asked('propose')).toEqual([wanted]);
  expect(location.hash).toBe('#requests');
});

it('sends nothing when the check finds a mistake', async () => {
  const asked = server({ title: 'New API', files: [FILE], problems: ['money needs a currency'] });
  await toLastStep();
  expect(await screen.findByText('money needs a currency')).toBeTruthy();
  expect(send().disabled).toBe(true);
  expect(asked('propose')).toEqual([]);
});

it('offers only what an API can give', async () => {
  server({});
  await open('create-api');
  const tables = screen.getByLabelText('Which table?') as HTMLSelectElement;
  expect([...tables.options].map(({ label }) => label)).toEqual(['Choose a table', 'Sales']);
  await user.selectOptions(tables, 'Sales');
  await next();
  expect(text()).toContain('Choose at least one number.');
  await tick(/The orders/);
  await tick(/The money/);
  await next();
  // Not the country, which the money may not be split by, and never something about a person.
  expect(screen.getAllByRole('checkbox').map((box) => box.closest('label')?.textContent)).toEqual([
    ...['day', 'paid_on', 'currency'],
  ]);
  await tick('day');
  await next();
  expect(text()).toContain('Choose the currency too');
  await tick('currency');
  await tick('paid_on');
  await next();
  expect(text()).toContain('Choose only one date.');
  await tick('paid_on');
  await next();
  expect(text()).toContain('becomes public');
  await write('Name', 'Taken');
  await next();
  expect(text()).toContain('There is already an API with this name');
});

it('says what follows after it was accepted', async () => {
  const accepted = { ...PROPOSAL, state: 'accepted', files: [FILE.path] };
  await open('requests', { ...CATALOG, proposals: [accepted] } as Catalog);
  expect(text()).toContain('The API has a page under Data');
  expect(text()).not.toContain('switched its pipeline on');
});

it('is offered at a table with shared numbers, and only when somebody receives it', async () => {
  const button = () => screen.queryByRole('link', { name: 'Give it to an app' });
  await open('table-gold-shop-sales');
  expect(button()).toBeTruthy();
  cleanup();
  await open('table-gold-shop-bare');
  expect(button()).toBeNull();
  cleanup();
  await open('home');
  expect(text()).toContain('Choose the numbers, and a person reviews it');
  cleanup();
  const without = { ...CATALOG, connections: tools(['lineage']) };
  await open('table-gold-shop-sales', without);
  expect(button()).toBeNull();
  cleanup();
  await open('create-api-gold-shop-sales', without);
  expect(text()).toContain('Sample.');
});
