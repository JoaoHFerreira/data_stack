// @vitest-environment jsdom
/** Who sees the page at all: before the catalog there is a sign-in, and then a role. */
import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { Start } from '../src/Start';
import type { Catalog, Monitoring, Person, Table } from '../src/types';
import { tools } from './tools';

const user = userEvent.setup();
const text = () => document.body.textContent ?? '';
const table = (id: string, more: Partial<Table>): Table => ({
  id,
  name: 'orders',
  title: id,
  layer: 'silver',
  path: 'silver/shop/orders',
  domain: 'Shop',
  owner: 'data-team',
  meaning: 'One row per order',
  refresh: 'Every day',
  age: null,
  checks: [],
  columns: [{ name: 'town', title: 'Town', type: 'text', meaning: '', from: [], unknown: 'it is hidden' }],
  inputs: [],
  rowDeciders: [],
  ...more,
});
const monitoring: Monitoring = { alerts: [], unknown: [], onlyYours: true };
const CATALOG: Catalog = {
  connections: tools(['sign_in', 'people', 'lineage', 'monitoring', 'code_host', 'oltp']),
  owners: [],
  domains: ['shop'],
  version: null,
  terms: [],
  problems: [],
  monitoring,
  proposals: [],
  tables: [
    table('silver-shop-orders', { alsoFrom: true, alsoUsedBy: true }),
    table('silver-shop-towns', {}),
    table('source-shop-orders', { layer: 'source', path: undefined, system: 'PostgreSQL' }),
  ],
};
const ANA: Person = { number: 1, id: 'ana', name: 'Ana Example', roles: [] };
let me: Person | null;
let catalog: [status: number, body: unknown];

beforeEach(() => {
  me = null;
  catalog = [401, { error: 'Sign in first.' }];
  location.hash = 'home';
  document.documentElement.dataset.server = 'yes';
  window.scrollTo = () => undefined;
  globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input);
    if (path === 'api/catalog') return new Response(JSON.stringify(catalog[1]), { status: catalog[0] });
    if (path === 'api/sign_in/end') {
      me = null;
      catalog = [401, { error: 'Sign in first.' }];
    }
    if (path === 'api/people/roles')
      return new Response(JSON.stringify({ roles: [], domains: ['*', 'shop'] }));
    if (path === 'api/people/without_role') return new Response(JSON.stringify({ people: [] }));
    return new Response(JSON.stringify({ person: me }));
  });
});
afterEach(() => {
  cleanup();
  delete document.documentElement.dataset.server;
});

async function open(hash = 'home') {
  location.hash = hash;
  await act(async () => {
    render(<Start />);
  });
}

it('asks somebody to sign in, says what is kept, and shows no sample', async () => {
  await open();
  expect(screen.getByRole('link', { name: 'Sign in' }).getAttribute('href')).toBe('api/sign_in/start');
  expect(text()).toContain('The portal keeps your id and your name.');
  expect(screen.queryByRole('navigation')).toBeNull();
});

it('tells somebody without a role their id, and lets them try again', async () => {
  me = ANA;
  catalog = [403, { error: 'You have no role that lets you see tables.' }];
  await open();
  expect(text()).toContain('You have no role that lets you see tables.');
  expect(text()).toContain('Ana Example, with the id ana');
  expect(screen.queryByRole('heading', { name: 'Give a role' })).toBeNull();
  catalog = [200, CATALOG];
  await user.click(screen.getByRole('button', { name: 'Try again' }));
  await screen.findByRole('navigation', { name: 'Pages' });
});

it('lets an admin who may see no table give roles', async () => {
  me = { ...ANA, roles: [{ role: 'admin', domain: '*' }] };
  catalog = [403, { error: 'You have no role that lets you see tables.' }];
  await open();
  await waitFor(() =>
    expect(vi.mocked(fetch).mock.calls.map(([path]) => path)).toContain('api/people/roles'),
  );
});

it('leaves no table on the page after signing out', async () => {
  me = { ...ANA, roles: [{ role: 'reader', domain: 'shop' }] };
  catalog = [200, CATALOG];
  await open('table-silver-shop-orders');
  expect(text()).toContain('silver-shop-orders');
  await user.click(screen.getByRole('button', { name: 'Sign out' }));
  await screen.findByRole('heading', { name: 'Sign in to see the data' });
  expect(text()).not.toContain('silver-shop-orders');
});

it('shows another error as it is, without asking to sign in', async () => {
  catalog = [503, { error: 'The database of the people does not answer.' }];
  await open();
  expect(text()).toContain('The database of the people does not answer.');
  expect(screen.queryByRole('link', { name: 'Sign in' })).toBeNull();
});

it('says that something is hidden, where "nothing" would be wrong', async () => {
  me = { ...ANA, roles: [{ role: 'reader', domain: 'shop' }] };
  catalog = [200, CATALOG];
  await open('table-silver-shop-orders');
  expect(text()).toContain('It is also made from something that you may not see.');
  expect(text()).toContain('No table that you may see');
  cleanup();
  await open('table-silver-shop-towns');
  expect(text()).toContain('No other table');
  expect(text()).not.toContain('that you may not see');
  cleanup();
  await open('table-source-shop-orders');
  expect(text()).toContain('Only a builder sees the full list of columns');
  cleanup();
  await open('home');
  expect(text()).toContain('You see only the alarms about tables that you may see.');
  expect(text()).toContain('not everything can be seen');
  cleanup();
  await open('lineage-silver-shop-orders');
  await user.selectOptions(screen.getByLabelText('Column'), 'town');
  expect(text()).toContain('Something that you may not see may use it too.');
  expect(text()).not.toContain('Nothing uses it after this.');
});

it('tells a reader that they cannot send a request, and a builder not', async () => {
  me = { ...ANA, roles: [{ role: 'reader', domain: 'shop' }] };
  catalog = [200, CATALOG];
  await open('create-gold');
  await screen.findByText(/Only somebody with the role builder can send a request/);
  cleanup();
  me = { ...ANA, roles: [{ role: 'builder', domain: 'shop' }] };
  await open('create-gold');
  expect(text()).toContain('Ana Example');
  expect(text()).not.toContain('Only somebody with the role builder');
});
