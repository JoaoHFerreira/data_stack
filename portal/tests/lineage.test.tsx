// @vitest-environment jsdom
import { act, cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../src/App';
import { PortalProvider } from '../src/state';
import type { Catalog, Column, Table } from '../src/types';

const user = userEvent.setup();
const column = (name: string, more: Partial<Column> = {}): Column => ({
  name,
  title: name,
  type: 'text',
  meaning: '',
  from: [],
  ...more,
});
const table = (id: string, layer: Table['layer'], title: string, more: Partial<Table>): Table => ({
  id,
  name: 'orders',
  title,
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
/** A copy of what the server answers with the lineage connection. */
const CATALOG: Catalog = {
  connected: ['files', 'lineage'],
  away: {},
  version: 'abc1234',
  terms: [],
  problems: [],
  tables: [
    table('source-shop-orders', 'source', 'Orders', {
      system: 'PostgreSQL, database shop',
      columns: [column('total', { seenByLineage: true })],
    }),
    table('silver-shop-orders', 'silver', 'Clean orders', {
      inputs: ['source-shop-orders'],
      rowDeciders: [{ column: 'source-shop-orders.total', why: 'a filter keeps only some rows' }],
      columns: [
        column('total', { from: ['source-shop-orders.total'], how: 'unchanged' }),
        column('status', { unknown: 'the job does not list the columns it keeps' }),
        column('written_at', { generated: true }),
      ],
    }),
    table('gold-shop-sales', 'gold', 'Sales', {
      inputs: ['silver-shop-orders'],
      lineage: 'the lineage tool does not follow this table',
      columns: [column('revenue')],
    }),
    table('gold-shop-orders-per-town', 'gold', 'Orders per town', {
      inputs: ['silver-shop-orders'],
      columns: [column('orders', { generated: true }), column('_gold_processed_at', { generated: true })],
    }),
  ],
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
async function choose(name: string) {
  await user.selectOptions(screen.getByLabelText('Column'), name);
  return screen.getByRole('status').textContent ?? '';
}

beforeEach(() => {
  vi.stubGlobal('scrollTo', () => {});
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('lineage with the real tables', () => {
  it('follows a column back, and does not claim that nothing uses it', async () => {
    await open('lineage-silver-shop-orders');
    const answer = await choose('total');
    expect(answer).toContain('Company systems: Orders total: unchanged');
    expect(answer).toContain('Starts in PostgreSQL, database shop');
    expect(answer).toContain('We cannot tell whether anything uses it');
    expect(answer).not.toContain('Nothing uses it');
  });

  it('never turns unknown into a start', async () => {
    await open('lineage-silver-shop-orders');
    const unknown = await choose('status');
    expect(unknown).toContain('We cannot tell, because the job does not list the columns it keeps.');
    expect(unknown).not.toContain('Starts');
    expect(await choose('written_at')).toContain('Added by the job, from no column');
    cleanup();
    await open('lineage-gold-shop-sales');
    const gold = await choose('revenue');
    expect(gold).toContain('We cannot tell, because the lineage tool does not follow this table.');
    expect(gold).not.toContain('Starts');
    const clean = screen.getAllByRole('button', { name: /^Clean orders/ })[0] as HTMLElement;
    expect(clean.className, 'it may be part of the way').not.toContain('off');
  });

  it('says that a count comes from the rows', async () => {
    await open('table-gold-shop-orders-per-town');
    expect(text()).toContain('A count of rows, or a fixed value: from no column');
    expect(text()).toContain('Added by the job, from no column');
  });

  it('says it per column, and which columns decide the rows', async () => {
    await open('table-silver-shop-orders');
    expect(text()).toContain('Company systems: Orders total: unchanged');
    expect(text()).toContain('We cannot tell, because the job does not list the columns it keeps.');
    expect(text()).toContain('a filter keeps only some rows');
    cleanup();
    await open('table-source-shop-orders');
    expect(text()).toContain('There may be more.');
    cleanup();
    await open('table-gold-shop-sales');
    expect(text()).toContain('Which rows are here: we cannot tell');
  });

  it('says when the tool cannot be read, and shows no origin', async () => {
    const away = {
      ...CATALOG,
      connected: ['files'] as Catalog['connected'],
      away: { lineage: 'No pipeline can be read.' },
    };
    await open('lineage-silver-shop-orders', away);
    expect(text()).toContain('Cannot be read now. No pipeline can be read.');
    expect(screen.queryByLabelText('Column')).toBeNull();
    cleanup();
    await open('table-silver-shop-orders', away);
    expect(text()).not.toMatch(/Comes from|Starts in|Which rows/);
  });
});
