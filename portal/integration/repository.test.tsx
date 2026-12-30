// @vitest-environment jsdom
import { act, cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeAll, beforeEach, expect, it, vi } from 'vitest';
import { App } from '../src/App';
import { readCatalog } from '../src/connection';
import { PortalProvider } from '../src/state';
import type { Catalog } from '../src/types';

const SERVER = import.meta.env.VITE_PORTAL_URL as string;
let catalog: Catalog;

beforeAll(async () => {
  const ask = globalThis.fetch;
  vi.stubGlobal('fetch', (path: string) => ask(`${SERVER}/${path}`));
  catalog = await readCatalog();
});
beforeEach(() => {
  globalThis.scrollTo = () => {};
  localStorage.clear();
});
afterEach(cleanup);

async function open(route: string) {
  location.hash = route;
  await act(async () => {
    render(
      <PortalProvider catalog={catalog}>
        <App />
      </PortalProvider>,
    );
  });
  return screen.getByRole('main').textContent ?? '';
}

it('sends the built page, which asks the server and nobody else', async () => {
  const page = await (await fetch('')).text();
  expect(page).toContain('<html data-server="yes"');
  expect(page).toContain('api/catalog');
});

it('has every layer, and each table is made from tables that exist', () => {
  const ids = new Set(catalog.tables.map(({ id }) => id));
  expect(new Set(catalog.tables.map(({ layer }) => layer))).toEqual(
    new Set(['source', 'bronze', 'silver', 'gold']),
  );
  expect(catalog.problems).toEqual([]);
  for (const table of catalog.tables) {
    for (const input of table.inputs) expect(ids, `${table.id} reads ${input}`).toContain(input);
    if (table.layer !== 'source') expect(table.inputs, table.id).not.toEqual([]);
  }
});

it('opens every table with its real columns and rules', async () => {
  for (const table of catalog.tables) {
    const text = await open(`table-${table.id}`);
    expect(text, table.id).toContain(table.meaning);
    for (const { name, meaning } of table.columns) {
      expect(text, `${table.id}.${name}`).toContain(name);
      expect(text, `${table.id}.${name}`).toContain(meaning);
    }
    for (const check of table.checks) expect(text, table.id).toContain(check.text);
    if (table.checks.length === 0) {
      expect(text, table.id).toMatch(/Nothing (here )?checks this table/);
      expect(text, table.id).not.toMatch(/\bchecked\b|without repeats/i);
    } else expect(text, table.id).not.toMatch(/Nothing (here )?checks/);
    expect(screen.queryByRole('note'), table.id).toBeNull();
    cleanup();
  }
});

it('shows the numbers with one meaning at their table', async () => {
  const tables = catalog.tables.filter(({ numbers }) => numbers);
  expect(tables.map(({ id }) => id)).toContain('gold-commerce-delivery-performance');
  for (const { id, numbers } of tables) {
    const text = await open(`table-${id}`);
    for (const { title, meaning, rule } of numbers ?? [])
      for (const part of [title, meaning, rule.title]) expect(text, id).toContain(part);
    cleanup();
  }
});

it('opens every API, with the meaning of each number', async () => {
  const apis = catalog.apis ?? [];
  expect(apis.map(({ name }) => name)).toContain('commerce/sales');
  for (const { id, meaning, owner, columnsUnknown, versions } of apis) {
    const text = await open(id);
    expect(columnsUnknown, id).toBeUndefined();
    const numbers = versions.filter(({ ended }) => !ended).flatMap((version) => version.numbers);
    for (const part of [meaning, owner, ...numbers.map((number) => number.meaning ?? 'no meaning')])
      expect(text, id).toContain(part);
    cleanup();
  }
});

it('draws all tables in the lineage, and lists them at home', async () => {
  for (const route of ['lineage', 'home']) {
    const text = await open(route);
    for (const { title } of catalog.tables) expect(text).toContain(title);
    cleanup();
  }
});
