// @vitest-environment jsdom
import { act, cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../src/App';
import { mayUse } from '../src/lib/lineage';
import { PortalProvider } from '../src/state';
import type { CardUse, Catalog, Column, Table } from '../src/types';
import { tools } from './tools';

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
  connections: tools(['lineage']),
  owners: ['data-team'],
  domains: ['shop'],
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

const LIVE = table('silver-live-orders', 'silver', 'Live orders', {
  inputs: ['source-shop-orders'],
  madeBy: { kind: 'change_stream', pipeline: 'cdc-applier shop', engine: 'cdc', file: 'values.yaml' },
  rowDeciders: [],
  columnsUnknown: 'only the lake says which ones have arrived',
});
const withLive = (more: Partial<Table> = {}): Catalog => {
  const [system, clean] = CATALOG.tables as [Table, Table];
  const columns = [...system.columns, column('note', { seenByLineage: true })];
  return { ...CATALOG, tables: [{ ...system, columns }, clean, { ...LIVE, ...more }] };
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

  it('says that an answer comes from the last run, and when that was', async () => {
    const [system, clean] = CATALOG.tables as [Table, Table];
    const code = column('code', {
      from: ['source-shop-orders.total', 'source-shop-orders.note'],
      how: 'turned into a code that hides it (sha256)',
      fromRun: '2026-12-23T02:19:05+00:00',
    });
    const tables = [
      { ...system, columns: [...system.columns, column('note'), column('new')] },
      { ...clean, columns: [code] },
    ];
    const known = { ...CATALOG, tables };
    for (const route of ['table-silver-shop-orders', 'lineage-silver-shop-orders']) {
      await open(route, known);
      if (route.startsWith('lineage')) await choose('code');
      expect(text()).toContain('Company systems: Orders total, note: turned into a code');
      expect(text()).toContain('the ones of the last run, which ended on 23 Dec 2026, 02:19 UTC');
      expect(text()).not.toContain('We cannot tell');
      cleanup();
    }
    await open('lineage-source-shop-orders', known);
    expect(await choose('note')).toContain('it also changes Clean: Clean orders code');
    // The next run may read a column that the last one did not have.
    expect(await choose('new')).toContain('We cannot tell whether anything uses it');
  });

  it('names the cards of dashboards, also for a column before the one on the card', async () => {
    const card = (name: string, use: CardUse['use'], dashboard = 'Shop') => ({ name, use, dashboard });
    const revenue = column('revenue', {
      from: ['silver-shop-orders.total'],
      cards: [
        card('Revenue', 'shows'),
        card('Best day', 'decides'),
        card('Odd', 'unknown'),
        card('Costs', 'shows', 'Money'),
      ],
    });
    const net = column('net', { cards: [card('Revenue', 'decides'), card('Odd', 'shows')] });
    const known: Catalog = {
      ...CATALOG,
      tables: CATALOG.tables.map((item) =>
        item.id === 'gold-shop-sales'
          ? {
              ...item,
              lineage: undefined,
              rowDeciders: [{ column: 'silver-shop-orders.written_at', why: 'a filter' }],
              dashboards: [{ name: 'Shop' }],
              columns: [revenue, { ...net, from: ['silver-shop-orders.total'] }],
            }
          : item,
      ),
    };
    await open('lineage-gold-shop-sales', known);
    const answer = await choose('revenue');
    expect(answer).toContain(
      'Dashboards show it, or a value that changes with it: Shop (Revenue), Money (Costs).',
    );
    expect(answer).toContain('it only decides which rows or values count: Shop (Best day).');
    expect(answer).toContain('We cannot tell whether these use it: Shop (Odd).');
    expect(answer).not.toContain('Nothing uses it');
    cleanup();
    await open('lineage-silver-shop-orders', known);
    const before = await choose('total');
    // The strongest use of all the ways to a card counts, and each card is named once.
    expect(before).toContain('changes with it: Shop (Revenue; Odd), Money (Costs).');
    expect(before).not.toContain('We cannot tell whether these');
    expect(await choose('written_at')).toContain(
      'rows are in Ready to use: Sales, and so in the dashboards Shop.',
    );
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

  it('does not claim that nothing uses a column which a live table may have', async () => {
    await open('lineage-source-shop-orders', withLive());
    const maybe = await choose('note');
    expect(maybe).toContain('We cannot tell whether anything uses it');
    expect(maybe).toContain('Live orders');
    cleanup();
    // The lake has named its columns: the live table has `total` and no `note`.
    const columns = [column('total', { from: ['source-shop-orders.total'], how: 'unchanged' })];
    await open('lineage-source-shop-orders', withLive({ columnsUnknown: undefined, columns }));
    expect(await choose('total')).toContain('Clean: Live orders total');
    expect(await choose('note')).not.toContain('Live orders');
  });

  it('does not doubt a copy that it can follow, when the table has columns that nobody named', async () => {
    const columns = [column('total', { from: ['source-shop-orders.total'], how: 'unchanged' })];
    const { tables } = withLive({ columns });
    const known = new Map(tables.map((item) => [item.id, item]));
    expect(mayUse('source-shop-orders.total', known).map(({ id }) => id)).toEqual(['silver-shop-orders']);
    expect(mayUse('source-shop-orders.note', known).map(({ id }) => id)).toContain('silver-live-orders');
  });

  it('says why the columns of a live table are not listed, and that its rows follow the system', async () => {
    for (const route of ['table-silver-live-orders', 'lineage-silver-live-orders']) {
      await open(route, withLive());
      expect(text()).toContain('Not every column is listed, because only the lake says which ones');
      expect(text()).toContain('taken out or marked as deleted here');
      expect(text()).not.toContain('Every row that comes in stays');
      expect(text()).not.toContain('not connected yet');
      cleanup();
    }
  });

  it('says when the tool cannot be read, and shows no origin', async () => {
    const away = {
      ...CATALOG,
      connections: tools([], { lineage: 'No pipeline can be read.' }),
    };
    await open('lineage-silver-shop-orders', away);
    expect(text()).toContain('Cannot be read now. No pipeline can be read.');
    expect(screen.queryByLabelText('Column')).toBeNull();
    cleanup();
    await open('table-silver-shop-orders', away);
    expect(text()).not.toMatch(/Comes from|Starts in|Which rows/);
  });
});
