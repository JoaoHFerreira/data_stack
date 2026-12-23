// @vitest-environment jsdom
// Real questions, asked of the real tables of this repository.
import { act, render, screen } from '@testing-library/react';
import { beforeAll, expect, it, vi } from 'vitest';
import { readCatalog } from '../src/connection';
import { searchTables, WORDS } from '../src/lib/search';
import { Home } from '../src/pages/Home';
import { PortalProvider } from '../src/state';
import type { Catalog } from '../src/types';

const SERVER = import.meta.env.VITE_PORTAL_URL as string;
let catalog: Catalog;

beforeAll(async () => {
  const ask = globalThis.fetch;
  vi.stubGlobal('fetch', (path: string) => ask(`${SERVER}/${path}`));
  catalog = await readCatalog();
});

const found = (question: string) => searchTables(catalog.tables, question, catalog.terms).map(({ id }) => id);

const QUESTIONS: Record<string, [question: string, first: string][]> = {
  'a business user': [
    ['late deliveries', 'gold-commerce-delivery-performance'],
    ['revenue', 'gold-commerce-daily-sales'],
    ['best products', 'gold-commerce-product-sales'],
    ['sales', 'gold-commerce-daily-sales'],
    ['turnover by country', 'gold-commerce-daily-sales'],
    ['how many orders per day?', 'gold-commerce-daily-sales'],
    ['which carrier is late', 'gold-commerce-delivery-performance'],
    ['delayed shipments', 'gold-commerce-delivery-performance'],
    ['top selling products', 'gold-commerce-product-sales'],
  ],
  'an analyst': [
    ['orders', 'silver-commerce-orders'],
    ['order items', 'silver-commerce-order-items'],
    ['product categories', 'silver-commerce-categories'],
    ['money back', 'silver-commerce-refunds'],
    ['coupon_code', 'silver-commerce-orders'],
    ['parcels', 'silver-commerce-shipment-events'],
    ['warehouses', 'silver-commerce-warehouses'],
    ['daily_sales', 'gold-commerce-daily-sales'],
    ['gross_amount', 'gold-commerce-daily-sales'],
    ['shipment_events', 'silver-commerce-shipment-events'],
    ['warehouse_code', 'gold-commerce-delivery-performance'],
  ],
  'a data scientist': [
    ['customers', 'silver-sales-customers'],
    ['delivery times', 'gold-commerce-delivery-performance'],
    ['courier', 'gold-commerce-delivery-performance'],
    ['payments', 'silver-sales-payments'],
    ['stock movements', 'silver-operations-stock-movements'],
  ],
};

for (const [who, questions] of Object.entries(QUESTIONS))
  it.each(questions)(`finds for ${who}: %s`, (question, first) => {
    expect(found(question)[0]).toBe(first);
  });

it.each(['weather', 'salary', 'profit', 'visits to our website', 'marketing campaigns', 'best employees'])(
  'finds nothing for %s',
  (question) => {
    expect(found(question)).toEqual([]);
  },
);

it('has every word that the search box of Home suggests among the questions', async () => {
  location.hash = 'home';
  await act(async () => {
    render(
      <PortalProvider catalog={catalog}>
        <Home />
      </PortalProvider>,
    );
  });
  const suggested = screen.getByLabelText('Search the data').getAttribute('placeholder') ?? '';
  const asked = Object.values(QUESTIONS)
    .flat()
    .map(([question]) => question);
  for (const words of suggested.replace('…', '').split(', ')) expect(asked).toContain(words);
});

/** Letters to change from one word to the other. */
function distance(a: string, b: string): number {
  let row = [...Array(b.length + 1).keys()];
  for (let i = 1; i <= a.length; i++) {
    const next = [i];
    for (let j = 1; j <= b.length; j++)
      next[j] = Math.min(
        (row[j] ?? 0) + 1,
        (next[j - 1] ?? 0) + 1,
        (row[j - 1] ?? 0) + (a[i - 1] === b[j - 1] ? 0 : 1),
      );
    row = next;
  }
  return row[b.length] ?? 0;
}

it('has only words in the list that lead to a table', () => {
  const titles = catalog.tables.map(({ title }) => title.toLowerCase());
  const nearest = (word: string) => [...titles].sort((a, b) => distance(word, a) - distance(word, b))[0];
  const mistakes = WORDS.entries.flatMap(({ line, finds }) =>
    finds
      .filter((word) => found(word).length === 0)
      .map(
        (word) =>
          `portal/search-words.txt line ${line}: no table has "${word}". The nearest name is "${nearest(word)}"`,
      ),
  );
  expect(mistakes).toEqual([]);
});
