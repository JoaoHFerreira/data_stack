// @vitest-environment jsdom
import { act, cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../src/App';
import { readCatalog } from '../src/connection';
import { PortalProvider } from '../src/state';
import type { Catalog, Table } from '../src/types';
import { NoConnection } from '../src/ui/NoConnection';

const user = userEvent.setup();
const table = (id: string, layer: Table['layer'], more: Partial<Table>): Table => ({
  id,
  name: 'orders',
  title: 'Orders',
  layer,
  domain: 'Shop',
  owner: 'data-team',
  meaning: 'One row per order',
  refresh: 'Every day',
  schedule: 'Every day at 02:17 UTC',
  age: null,
  checks: [],
  columns: [],
  inputs: [],
  ...more,
});
const CATALOG: Catalog = {
  connected: ['files'],
  away: {},
  version: 'abc1234',
  tables: [
    table('source-shop-orders', 'source', { owner: '', system: 'PostgreSQL, database shop' }),
    table('silver-shop-orders', 'silver', {
      described: true,
      checks: [{ text: 'order_id: never empty', action: 'If not, the row is set aside' }],
      columns: [
        {
          name: 'town',
          title: 'Town',
          type: 'text',
          stored: 'varchar',
          meaning: 'Where',
          personal: true,
          from: [],
        },
      ],
      inputs: ['source-shop-orders'],
    }),
    table('silver-live-orders', 'silver', {
      title: 'Orders (live)',
      owner: '',
      described: false,
      inputs: ['source-shop-orders'],
    }),
    table('gold-shop-sales', 'gold', {
      title: 'Real sales',
      sql: 'SELECT 1 AS answer',
      madeBy: { pipeline: 'shop__daily', engine: 'duckdb', file: 'daily.yaml' },
      inputs: ['silver-shop-orders'],
    }),
  ],
  terms: [{ term: 'A cancelled order is not a sale', meaning: 'It is in no measure.' }],
  problems: [],
};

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

beforeEach(() => {
  vi.stubGlobal('scrollTo', () => {});
  localStorage.clear();
  sessionStorage.clear();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('with the real catalog', () => {
  it('lists the real tables, and none of the sample', async () => {
    await open('data');
    await user.selectOptions(screen.getByLabelText('I am a'), 'scientist');
    for (const kind of ['Clean', 'Company systems'])
      await user.click(screen.getByRole('button', { name: kind }));
    const names = within(screen.getByRole('main'))
      .getAllByRole('link')
      .map((link) => link.textContent);
    expect(names).toEqual(['Real sales', 'Orders', 'Orders (live)', 'Orders']);
  });

  it('never says that a table is fresh, or that its checks passed', async () => {
    for (const route of ['home', 'data', 'table-silver-shop-orders', 'table-gold-shop-sales']) {
      await open(route);
      expect(text()).not.toMatch(/Up to date|up to date|All rows pass|Being built|just now|ago/);
      cleanup();
    }
  });

  it('shows what a table is, and says what is not connected', async () => {
    await open('table-silver-shop-orders');
    expect(text()).toContain('Every day at 02:17 UTC');
    expect(text()).toContain('order_id: never emptyIf not, the row is set aside');
    expect(text()).toContain('Personal');
    expect(screen.getByText('order_id: never empty').className).toBe('unknown');
    expect(text()).toContain('Used byReal sales');
    expect(text()).toContain('Not connected yet: the rows');
    expect(screen.queryByRole('link', { name: 'Combine into a new table' })).toBeNull();
  });

  it('says that a tool is away, and not that it was never connected', async () => {
    const away = { ...CATALOG, away: { lake: 'The lake does not answer.' } };
    for (const route of ['home', 'table-silver-shop-orders']) {
      await open(route, away);
      expect(text()).toContain('Cannot be read now. The lake does not answer. Missing here:');
      expect(text()).not.toMatch(/Up to date|up to date|Not connected yet: (the rows|this page)/);
      cleanup();
    }
  });

  it('says when nobody has described a table', async () => {
    await open('table-silver-live-orders');
    expect(text()).toContain('Nobody has written down yet');
    expect(text()).toContain('OwnerNot written down yet');
  });

  it('shows the query that makes a gold table', async () => {
    await open('table-gold-shop-sales');
    await user.click(screen.getByText('The SQL that makes it'));
    expect(text()).toContain('SELECT 1 AS answer');
    expect(text()).toContain('Made by shop__daily with duckdb');
  });

  it('marks a page that still works with the sample', async () => {
    for (const route of ['create', 'create-gold', 'create-pipeline', 'requests', 'table-gold-daily-sales']) {
      await open(route);
      expect(screen.getByRole('note').textContent).toContain('Sample.');
      cleanup();
    }
    for (const route of ['home', 'data', 'lineage', 'help', 'table-gold-shop-sales', 'table-nothing']) {
      await open(route);
      expect(screen.queryByRole('note')).toBeNull();
      cleanup();
    }
  });

  it('follows a real table back to its system', async () => {
    await open('lineage-gold-shop-sales');
    const box = screen.getAllByRole('button', { name: /^Orders \(live\)/ })[0] as HTMLElement;
    expect(box.className).toContain('off');
    expect(screen.queryByLabelText('Column')).toBeNull();
  });

  it('uses the words the owner decided', async () => {
    await open('help');
    expect(text()).toContain('It is in no measure.');
    expect(text()).not.toContain('A parcel that needed more than 6 days');
  });

  it('counts no request of the sample', async () => {
    await open('home');
    expect(screen.getByRole('link', { name: 'Requests' }).textContent).toBe('Requests');
  });

  it('says that a file could not be read', async () => {
    await open('home', { ...CATALOG, problems: ['daily.yaml: broken'] });
    expect(text()).toContain('1 file of the platform cannot be read');
    expect(text()).toContain('daily.yaml: broken');
  });
});

describe('the server', () => {
  const answer = (body: unknown, ok = true) =>
    vi.stubGlobal('fetch', async () => ({ ok, status: ok ? 200 : 503, json: async () => body }));

  it('gives the catalog', async () => {
    answer(CATALOG);
    expect(await readCatalog()).toEqual(CATALOG);
  });

  it('explains why there is none', async () => {
    answer({ error: 'It has no pipelines' }, false);
    await expect(readCatalog()).rejects.toThrow('It has no pipelines');
    answer(null, false);
    await expect(readCatalog()).rejects.toThrow('answered with an error (503)');
    vi.stubGlobal('fetch', async () => Promise.reject(new TypeError('Failed to fetch')));
    await expect(readCatalog()).rejects.toThrow('does not answer');
  });

  it('is asked again by the person, and no sample is shown meanwhile', async () => {
    const again = vi.fn();
    render(<NoConnection reason="It does not answer." onRetry={again} />);
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    expect(again).toHaveBeenCalledOnce();
    expect(screen.queryByText('Daily sales')).toBeNull();
  });
});
