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

it('follows the grand total of the orders back to the shop, on the page', async () => {
  await open('lineage-silver-commerce-orders');
  const column = screen.getByLabelText('Column');
  await act(async () => {
    const { default: userEvent } = await import('@testing-library/user-event');
    await userEvent.setup().selectOptions(column, 'grand_total');
  });
  const answer = screen.getByRole('status').textContent ?? '';
  expect(answer).toContain('Clean: Orders grand_total comes from Raw copy: Orders grand_total');
  expect(answer).toContain('changed to the type decimal(12,2)');
  expect(answer).toContain('Company systems: Orders grand_total: unchanged');
  expect(answer).toContain('Starts in PostgreSQL, database commerce');
  // Gold is not followed: nobody may say that nothing uses the column.
  expect(answer).toContain('We cannot tell whether');
  expect(answer).not.toContain('Nothing uses it');
});

it('shows the same on the page of the table', async () => {
  await open('table-silver-commerce-orders');
  expect(text()).toContain('We cannot tell, because the job does not list the columns it keeps');
  expect(text()).toContain('a row that breaks the check range:grand_total is set aside');
});
