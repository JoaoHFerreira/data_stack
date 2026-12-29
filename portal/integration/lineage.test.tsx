// @vitest-environment jsdom
import { act, cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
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
  globalThis.scrollTo = () => {};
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
}
const text = () => screen.getByRole('main').textContent ?? '';

async function choose(name: string) {
  const { default: userEvent } = await import('@testing-library/user-event');
  await act(() => userEvent.setup().selectOptions(screen.getByLabelText('Column'), name));
  return screen.getByRole('status').textContent ?? '';
}

it('follows the grand total of the orders back to the shop, on the page', async () => {
  await open('lineage-silver-commerce-orders');
  const answer = await choose('grand_total');
  expect(answer).toContain('Clean: Orders grand_total comes from Raw copy: Orders grand_total');
  expect(answer).toContain('changed to the type decimal(12,2)');
  expect(answer).toContain('Company systems: Orders grand_total: unchanged');
  expect(answer).toContain('Starts in PostgreSQL, database commerce');
  // Every table after it is followed: the queries of gold use the parts of the total, not the total.
  expect(answer).toContain('Nothing uses it after this.');
});

it('follows the sales of a day back through the clean orders', async () => {
  await open('lineage-gold-commerce-daily-sales');
  const answer = await choose('gross_amount');
  expect(answer).not.toContain('We cannot tell');
  expect(answer).toContain('Clean: Orders subtotal comes from Raw copy: Orders subtotal');
  expect(answer).toContain('Company systems: Orders subtotal: unchanged');
});

it('follows a column of the shop to the live table too', async () => {
  await open('lineage-source-commerce-sales-orders');
  const answer = await choose('subtotal');
  expect(answer).toContain('Ready to use: Daily sales');
  expect(answer).toContain('it also changes Clean: Orders (live) subtotal');
  expect(answer).not.toMatch(/We cannot tell whether anything else uses it.*Clean: Orders \(live\)/);
  expect(answer).not.toContain('Raw copy: Orders.');
});

it('says on the page of a table what cannot be known', async () => {
  // Bronze copies the products whole: nothing says which columns there are.
  await open('table-silver-commerce-products');
  expect(text()).toContain(
    'We cannot tell, because it is made from every column, and not all of them are known',
  );
  cleanup();
  // Of the orders it names every column.
  await open('table-silver-commerce-orders');
  expect(text()).not.toContain('We cannot tell');
  expect(text()).toContain('a row that breaks the check range:grand_total is set aside');
});

it('shows what a live table means, that it holds personal data, and where each column comes from', async () => {
  await open('table-silver-sales-orders');
  expect(text()).toContain('For reports, use Orders. For the state of this minute, use Orders (live).');
  expect(text()).toContain('This table holds personal data.');
  expect(text()).toContain('Company systems: Orders coupon_code: unchanged');
  expect(text()).not.toContain('Not every column is listed');
  expect(text()).not.toContain('Nobody has written down yet');
});

it('says nothing about personal data where a live table has none', async () => {
  await open('table-silver-sales-order-items');
  expect(text()).not.toContain('personal data');
});
