// @vitest-environment jsdom
import { act, cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../src/App';
import { readCatalog } from '../src/connection';
import { PortalProvider } from '../src/state';
import type { Catalog, Table } from '../src/types';
import { NoConnection } from '../src/ui/NoConnection';
import { tools } from './tools';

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
  connections: tools(),
  owners: ['data-team'],
  domains: ['shop'],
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
      madeBy: { kind: 'orchestrator', pipeline: 'shop__daily', engine: 'duckdb', file: 'daily.yaml' },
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
    const away = { ...CATALOG, connections: tools([], { lake: 'The lake does not answer.' }) };
    for (const route of ['home', 'table-silver-shop-orders']) {
      await open(route, away);
      expect(text()).toContain('Cannot be read now. The lake does not answer. Missing here:');
      expect(text()).not.toMatch(/Up to date|up to date|Not connected yet: (the rows|this page)/);
      cleanup();
    }
  });

  it('says that a table holds personal data, and only then', async () => {
    const holds = 'This table holds personal data.';
    await open('table-silver-shop-orders');
    expect(text()).toContain(holds);
    cleanup();
    await open('table-gold-shop-sales');
    expect(text()).not.toContain(holds);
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
    expect(text()).toContain('Not every file of the platform can be read');
    expect(text()).toContain('daily.yaml: broken');
  });
});

describe('with the lake and the quality results', () => {
  const answer = (body: unknown, ok = true) => {
    const fetched = vi.fn(async () => ({ ok, json: async () => body }));
    vi.stubGlobal('fetch', fetched);
    return fetched;
  };
  const rows = {
    columns: [{ name: 'order_id', title: 'Order id', type: 'number' }],
    rows: [{ order_id: 4711 }],
    hidden: 1,
    why: '',
    note: '',
  };
  const lake = (more: Partial<Table>): Catalog => ({
    ...CATALOG,
    connections: tools(['lake', 'quality']),
    tables: CATALOG.tables.map((item) => (item.id === 'silver-shop-orders' ? { ...item, ...more } : item)),
  });
  const loaded: Partial<Table> = {
    age: 30,
    lake: { format: 'parquet', rows: 1200, bytes: 2048, written: '2026-01-01T00:00:00+00:00', loaded: null },
    checks: [{ text: 'order_id: never empty', failed: 2, aside: false }],
    ranDays: [0, 3],
    badDays: [0],
    lastRun: {
      at: '2026-01-01T00:00:00+00:00',
      rowsIn: 10,
      rejected: 2,
      rowsOut: 8,
      stopped: true,
      why: 'check',
    },
  };

  it('says that rows are left out which the source deleted', async () => {
    answer({ ...rows, note: 'This table also keeps rows that were deleted in the source.' });
    await open('table-silver-shop-orders', lake(loaded));
    expect(text()).toContain('4711');
    expect(text()).toContain('also keeps rows that were deleted in the source');
  });

  it('shows rows, size, age, the last run, and the days without a result', async () => {
    const fetched = answer(rows);
    await open('table-silver-shop-orders', lake(loaded));
    expect(fetched).toHaveBeenCalledWith('api/lake/rows/silver-shop-orders', expect.anything());
    expect(text()).toContain('1,200 rows');
    expect(text()).toContain('2.0 KB');
    expect(text()).toContain('30 hours ago');
    expect(text()).toContain('4711');
    expect(text()).toContain('1 column not shown');
    expect(text()).toContain('2 rows broke this rule in the last run');
    expect(text()).toContain('2 rows of 10 rows rejected');
    expect(text()).toContain('A check stopped it');
    expect(text()).toContain('12 days with no result');
    expect(screen.getByTitle('1 day ago: no result').className).toBe('none');
    expect(screen.getByTitle('3 days ago: all passed').className).toBe('');
  });

  it('calls a late table late, and says for which tables it cannot tell', async () => {
    await open('home', lake({ ...loaded, checks: [] }));
    expect(text()).toContain('Loaded 30 hours ago');
    expect(text()).not.toContain('Everything is up to date');
    expect(text()).toContain('cannot tell for 2 tables');
  });

  it('does not ask for rows of a page that is not open', async () => {
    const fetched = answer(rows);
    await open('data', lake(loaded));
    expect(fetched).not.toHaveBeenCalled();
  });

  it('never calls a quiet live table late, or anything without a result good', async () => {
    answer(rows);
    await open('table-silver-shop-orders', lake({ age: 500, changesOnly: true }));
    expect(text()).not.toMatch(/Late|Up to date|Being built|all passed/);
  });

  it('says why there is nothing', async () => {
    answer({ error: 'The lake does not answer.' }, false);
    await open('table-silver-shop-orders', lake({ unread: 'Nothing in the lake yet.', noResults: 'None.' }));
    expect(text()).toContain('LoadedNothing in the lake yet.');
    expect(text()).toContain('The lake does not answer.');
    expect(text()).not.toMatch(/Being built|Up to date|all passed/);
  });

  it('shows what the checks of a gold table found, and says nothing about rejected rows', async () => {
    answer(rows);
    const found: Partial<Table> = {
      checks: [
        { text: 'day: never twice', failed: 0, aside: false },
        { text: 'units: at least 1', failed: 3, aside: false },
      ],
      ranDays: [0],
      badDays: [0],
      lastRun: {
        at: '2026-01-01T00:00:00+00:00',
        rowsIn: null,
        rejected: null,
        rowsOut: 90,
        stopped: true,
        why: 'check',
      },
    };
    const connected = lake({});
    const tables = connected.tables.map((item) => (item.layer === 'gold' ? { ...item, ...found } : item));
    await open('table-gold-shop-sales', { ...connected, tables });
    expect(text()).toContain('day: never twiceAll rows pass');
    expect(text()).toContain('units: at least 13 rows broke this rule in the last run');
    expect(text()).toContain('The checks read 90 rows. A check stopped it, so the table was not changed.');
    expect(text()).not.toContain('rejected');
    expect(screen.getByTitle('Today: a check failed').className).toBe('bad');
  });

  // As a real gold job stores it (server/integration/test_quality.py): no rows, and no rule is broken.
  const noRows: Partial<Table> = {
    age: 2,
    lake: { format: 'parquet', rows: 90, bytes: 2048, written: '2026-01-01T00:00:00+00:00', loaded: null },
    checks: [{ text: 'day: never twice', failed: 0, aside: false }],
    ranDays: [0],
    badDays: [0],
    stoppedDays: [0],
    lastRun: {
      at: '2026-01-01T00:00:00+00:00',
      rowsIn: null,
      rejected: null,
      rowsOut: 0,
      stopped: true,
      why: 'no rows',
    },
  };
  const gold = (more: Partial<Table>): Catalog => {
    const connected = lake({});
    const tables = connected.tables.map((item) => (item.layer === 'gold' ? { ...item, ...more } : item));
    return { ...connected, tables };
  };

  it('says that a run found no rows, and calls no rule passed and no table up to date', async () => {
    answer(rows);
    await open('table-gold-shop-sales', gold(noRows));
    expect(text()).toContain('Last run stopped');
    expect(text()).toContain('The run found no rows, so the table was not changed.');
    expect(text()).toContain('day: never twiceNo rows to check');
    expect(text()).not.toMatch(/Up to date|All rows pass|A check stopped|Bad rows/);
    expect(screen.getByTitle('Today: a run was stopped').className).toBe('bad');
    expect(text()).toContain('1 day with a failed check or a stopped run');
  });

  it('keeps a stopped table out of the good ones on Home, in the list and in the search', async () => {
    await open('home', gold(noRows));
    expect(text()).toContain('Real sales×Last run stopped');
    expect(text()).not.toContain('Everything is up to date');
    cleanup();
    await open('data', gold(noRows));
    await user.type(screen.getByRole('searchbox'), 'real sales');
    expect(text()).toContain('Last run stopped');
    expect(text()).not.toContain('Up to date');
  });

  it('names on Home only an owner that is known', async () => {
    await open('home', gold({ ...noRows, owner: 'Sales team' }));
    expect(text()).toContain('Sales team takes care of it.');
    cleanup();
    await open('home', gold({ ...noRows, owner: '' }));
    expect(text()).toContain('Real sales×Last run stopped');
    expect(text()).not.toContain('takes care of it');
  });

  it('warns on the tables after a stopped one', async () => {
    answer(rows);
    await open('table-gold-shop-sales', lake({ ...noRows, checks: [] }));
    expect(text()).toContain('Be careful with these numbers: Orders had its last run stopped.');
    cleanup();
    await open('home', lake({ ...noRows, checks: [] }));
    expect(text()).toContain('Can change Real sales.');
  });

  it('says that a limit stopped a silver run, and that no row was set aside', async () => {
    answer(rows);
    const lastRun = { ...loaded.lastRun, why: 'limit' } as Table['lastRun'];
    const checks = [{ text: 'order_id: never empty', failed: 2, aside: true }];
    await open('table-silver-shop-orders', lake({ ...loaded, age: 2, checks, lastRun }));
    expect(text()).toContain('More rows were rejected than the limit allows, so the table was not changed.');
    expect(text()).toContain('2 rows broke this rule in the last run');
    expect(text()).toContain('Last run stopped');
    expect(text()).not.toMatch(/set aside in|Up to date|found no rows/);
  });

  describe('a live table with checks beside it', () => {
    const REASON = 'Some are expected.';
    const live = (more: Partial<Table>) =>
      lake({
        format: 'delta',
        changesOnly: true,
        checks: [
          { text: 'order_id: never twice', failed: 0, aside: false },
          { text: 'Each order is in stock', failed: 2, aside: false, warning: true, reason: REASON },
        ],
        ranDays: [0],
        badDays: [],
        warnDays: [0],
        stoppedDays: [],
        lastRun: { at: '2026-01-01T00:00:00+00:00', beside: true, stopped: false, error: false },
        ...more,
      });

    it('shows a warning with its number and its reason, and stopped nothing', async () => {
      answer(rows);
      await open('table-silver-shop-orders', live({}));
      expect(text()).toContain(`Each order is in stock2 rows broke this rule in the last check${REASON}`);
      expect(text()).toContain('Last check: 1 Jan 2026.');
      expect(text()).not.toMatch(/stopped|found an error|read 0 rows|rejected|It should run|Bad rows found/);
      expect(text()).toContain('0 days with a failed check, 1 day with a warning');
      expect(document.querySelector('.checks li.warn')?.textContent).toContain('Each order is in stock');
    });

    it('says that the check found an error, and that the table goes on', async () => {
      answer(rows);
      const lastRun = { at: '2026-01-01T00:00:00+00:00', beside: true, stopped: false, error: true };
      await open('table-silver-shop-orders', live({ lastRun }));
      expect(text()).toContain('It found an error. The table goes on as it is.');
      expect(text()).not.toMatch(/stopped/);
    });

    it('says how old an old result is', async () => {
      answer(rows);
      await open('table-silver-shop-orders', live({ ranDays: [5, 9], warnDays: [5] }));
      expect(text()).toContain('5 days ago. It should run every night');
    });

    it('calls nothing passed without a result', async () => {
      answer(rows);
      const checks = [{ text: 'order_id: never twice', action: 'If not, the row is counted' }];
      await open('table-silver-shop-orders', live({ checks, ranDays: [], badDays: [], lastRun: undefined }));
      expect(text()).toContain('Not checked in the last 14 days.');
      expect(text()).not.toMatch(/All rows pass|all passed|Up to date/);
      expect(document.querySelector('.checks li')?.className).toBe('unknown');
    });
  });

  it('does not say why a run stopped when its result does not show it', async () => {
    answer(rows);
    const lastRun = { ...noRows.lastRun, rowsOut: 5, why: undefined } as Table['lastRun'];
    await open('table-gold-shop-sales', gold({ ...noRows, lastRun }));
    expect(text()).toContain('The run was stopped, so the table was not changed.');
    expect(text()).not.toMatch(/found no rows|A check stopped|the limit|Up to date/);
  });

  it('keeps "no stored results" apart from "nothing checks it"', async () => {
    answer(rows);
    const why = 'Tables that follow a database live have no stored results of checks.';
    await open('table-silver-shop-orders', lake({ checks: [], noResults: why }));
    expect(text()).toContain('ChecksNothing checks this table yet.');
    expect(text()).not.toContain('stored results');
    cleanup();
    await open('table-silver-shop-orders', lake({ noResults: why }));
    expect(text()).toContain(why);
    expect(text()).not.toContain('Nothing checks');
  });

  it('says that the results are away, and keeps the rest', async () => {
    answer(rows);
    const connections = tools(['lake'], { quality: 'The lake does not answer.' });
    await open('table-silver-shop-orders', { ...lake(loaded), connections });
    expect(text()).toContain('the results of these checks');
    expect(text()).toContain('1,200 rows');
    expect(screen.queryByTitle(/no result|all passed/)).toBeNull();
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

describe('with Prometheus', () => {
  const alert = {
    id: 'CdcApplierDown/applier=shop',
    name: 'CdcApplierDown',
    severity: 'critical',
    since: '2026-05-01T10:00:00Z',
    means: 'The program that writes live tables is not running.',
    todo: 'Tell the data team.',
    summary: 'The applier shop is not running.',
    steps: ['Look at its log.'],
    runbook: 'https://example.org/run#cdcapplierdown',
    tables: ['silver-live-orders'],
  };
  const watched: Catalog = {
    ...CATALOG,
    connections: tools(['monitoring']),
    monitoring: {
      alerts: [alert],
      unknown: [],
      dashboards: { title: 'Grafana', link: 'http://localhost:3001' },
    },
    tables: CATALOG.tables.map((item) =>
      item.id === 'silver-live-orders'
        ? {
            ...item,
            madeBy: {
              kind: 'change_stream',
              pipeline: 'cdc-applier shop',
              engine: 'cdc',
              file: 'values.yaml',
            },
            watch: { unknown: [], delaySeconds: 720, waiting: 3 },
          }
        : item.id === 'gold-shop-sales'
          ? { ...item, watch: { unknown: ['Prometheus has no data about the runs of shop__daily.'] } }
          : item,
    ),
  };

  it('says what is broken, since when, what to do, and how far live tables are behind', async () => {
    await open('home', watched);
    expect(text()).toContain('Urgent: The program that writes live tables is not running.');
    expect(text()).toContain('Since 1 May, 10:00 UTC. Tell the data team.');
    expect(text()).toContain('Changes have waited 12 minutes to reach this table');
    expect(screen.getByRole('link', { name: 'Open the dashboards in Grafana' })).toBeTruthy();
  });

  it('keeps an alarm at the table it names', async () => {
    await open('table-silver-live-orders', watched);
    expect(text()).toContain('Urgent: The program');
    cleanup();
    await open('table-gold-shop-sales', watched);
    expect(text()).not.toContain('Urgent');
    expect(text()).toContain('Unknown: Prometheus has no data about the runs of shop__daily.');
    expect(text()).not.toContain('No alarm names this table');
  });

  it('never calls a missing metric good', async () => {
    const blind = {
      ...watched,
      monitoring: { alerts: [], unknown: ['No delay is known for: shop: orders.'] },
    };
    await open('home', blind);
    expect(text()).toContain('No alarm fires, but not everything can be seen.');
    expect(text()).toContain('No delay is known for: shop: orders.');
    expect(screen.queryByRole('link', { name: 'Open the dashboards in Grafana' })).toBeNull();
  });

  it('says that Prometheus is away, and shows the rest', async () => {
    await open('home', {
      ...CATALOG,
      connections: tools([], { monitoring: 'Prometheus does not answer.' }),
    });
    expect(text()).toContain('Cannot be read now. Prometheus does not answer.');
    expect(text()).not.toContain('No alarm fires');
    expect(screen.getByRole('link', { name: 'Real sales' })).toBeTruthy();
  });
});

describe('with Metabase', () => {
  const dashboards = [
    { name: 'Sales and deliveries', link: 'http://localhost:3000/dashboard/7' },
    { name: 'Returns', link: null },
  ];
  const withDashboards = (more: Partial<Catalog>): Catalog => ({
    ...CATALOG,
    ...more,
    tables: CATALOG.tables.map((item) => (item.id === 'silver-shop-orders' ? { ...item, dashboards } : item)),
  });

  it('links each dashboard that reads the table, and says which is not in Metabase yet', async () => {
    await open('table-silver-shop-orders', withDashboards({ connections: tools(['dataviz']) }));
    expect(text()).toContain('Dashboards that use it');
    const link = screen.getByRole('link', { name: 'Open in Metabase' });
    expect(link.getAttribute('href')).toBe('http://localhost:3000/dashboard/7');
    expect(link.getAttribute('target')).toBe('_blank');
    expect(text()).toContain('Returns Not in Metabase yet');
  });

  it('names the dashboards without a link when Metabase is not connected', async () => {
    await open('table-silver-shop-orders', withDashboards({ connections: tools() }));
    expect(text()).toContain('Sales and deliveries');
    expect(screen.queryByRole('link', { name: 'Open in Metabase' })).toBeNull();
    expect(text()).toContain('Not connected yet: the links to these dashboards.');
  });

  it('says when Metabase is away, and shows no link', async () => {
    await open(
      'table-silver-shop-orders',
      withDashboards({ connections: tools([], { dataviz: 'Metabase does not answer.' }) }),
    );
    expect(text()).toContain('Cannot be read now. Metabase does not answer.');
    expect(screen.queryByRole('link', { name: 'Open in Metabase' })).toBeNull();
  });

  it('shows nothing about dashboards for a table that has none', async () => {
    await open('table-silver-live-orders', withDashboards({ connections: tools(['dataviz']) }));
    expect(text()).not.toContain('Dashboards that use it');
  });
});
