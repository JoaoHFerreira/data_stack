// @vitest-environment jsdom
import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../src/App';
import { PortalProvider } from '../src/state';
import type { Catalog, Column, Preview, Proposal, Table, Value } from '../src/types';
import { tools } from './tools';

const user = userEvent.setup();
const column = (name: string, more: Partial<Column> = {}): Column => ({
  ...{ name, title: name.replaceAll('_', ' '), type: 'text', stored: 'varchar', meaning: '', from: [] },
  ...more,
});
const table = (id: string, layer: Table['layer'], more: Partial<Table>): Table => ({
  ...{ id, layer, name: id, title: id, domain: 'Shop', owner: 'data-team', meaning: 'A table.' },
  ...{ refresh: 'Every day', age: null, checks: [], columns: [], inputs: [] },
  ...more,
});
const PROPOSAL: Proposal = {
  ...{ id: 'people', title: 'Bring in people', state: 'waiting', where: 'portal/people' },
  ...{ sent: '2026-12-23T10:00:00Z', files: ['airflow/people.yaml'], link: null },
};
const OLD: Proposal[] = [
  { ...PROPOSAL, id: 'a', title: 'An accepted one', state: 'accepted', link: 'https://code.example/1' },
  { ...PROPOSAL, id: 'b', title: 'A refused one', state: 'refused' },
];
const CATALOG: Catalog = {
  connections: tools(['oltp', 'code_host']),
  ...{ owners: ['data-team'], domains: ['shop'], version: null, terms: [], problems: [] },
  databases: [{ system: 'PostgreSQL, database shop' }],
  proposals: OLD,
  tables: [
    table('silver-shop-orders', 'silver', {
      ...{ title: 'Orders', path: 'silver/shop/orders', format: 'parquet', described: true },
      columns: [
        column('order_id', { type: 'number', key: true }),
        column('customer_id', { type: 'number' }),
        column('placed_at', { type: 'date', title: 'Placed at' }),
        column('amount', { type: 'number' }),
        column('_ingested_at', { type: 'date', title: 'Ingested at' }),
      ],
    }),
    table('silver-shop-customers', 'silver', {
      ...{ title: 'Customers', path: 'silver/shop/customers', format: 'parquet', described: true },
      columns: [
        column('customer_id', { type: 'number', key: true }),
        column('country', { title: 'Country' }),
        column('email', { title: 'Email', personal: true }),
      ],
    }),
    table('silver-live-orders', 'silver', {
      title: 'Orders (live)',
      format: 'delta',
      path: 'silver/live/orders',
    }),
    table('gold-shop-sales', 'gold', { title: 'Sales', path: 'gold/shop/sales' }),
  ],
  sourceTables: [
    table('source-shop-crm-people', 'source', {
      ...{ name: 'crm.people', title: 'People', system: 'PostgreSQL, database shop', notBroughtIn: true },
      meaning: 'One person',
      columns: [
        column('person_id', { type: 'number', key: true, meaning: 'The person' }),
        column('email', { soundsPersonal: true }),
        column('nick'),
      ],
    }),
  ],
};
const PREVIEW: Preview = {
  title: 'Bring in people',
  files: [{ path: 'airflow/people.yaml', content: 'schedule: "0 5 * * *"' }],
  problems: [],
};

const ROWS = { rows: [['2026-06-01', 12]] as Value[][], more: false, sql: 'SELECT the_rows' };

type Reply = { status?: number; body: unknown };
/** The server of the portal. Every question is kept. */
type Path = 'preview' | 'propose' | 'catalog' | 'try';
function server(replies: Partial<Record<Path, Reply>> = {}) {
  const asked: [string, unknown][] = [];
  vi.stubGlobal('fetch', async (path: string, options?: RequestInit) => {
    asked.push([path, options?.body && JSON.parse(String(options.body))]);
    const name = path.split('/').at(-1) as Path;
    const known = {
      preview: { body: PREVIEW },
      propose: { body: PROPOSAL },
      try: { body: ROWS },
      catalog: { body: { ...CATALOG, proposals: [PROPOSAL, ...OLD] } },
    };
    const { status = 200, body }: Reply = replies[name] ?? known[name];
    return new Response(JSON.stringify(body), { status });
  });
  const bodies = (name: string) => asked.filter(([path]) => path.endsWith(name)).map(([, body]) => body);
  return { bodies };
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
const next = () => user.click(screen.getByRole('button', { name: 'Next' }));
const sendButton = () => screen.getByRole('button', { name: 'Send for review' }) as HTMLButtonElement;
const write = async (label: string | RegExp, value: string) => {
  await user.clear(screen.getByLabelText(label));
  if (value) await user.type(screen.getByLabelText(label), value);
};
const PEOPLE = 'create-pipeline-source-shop-crm-people';
async function toLastStep() {
  await next();
  await user.selectOptions(screen.getByLabelText('email'), 'Keep, personal');
  await user.type(screen.getByLabelText('What email means'), 'To sign in');
  await user.selectOptions(screen.getByLabelText('nick'), 'Leave out');
  await user.click(screen.getByRole('checkbox', { name: /I looked at every column/ }));
  await next();
  await next();
  await next();
}

beforeEach(() => {
  vi.stubGlobal('scrollTo', () => {});
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('bring data in, for real', () => {
  it('sends what the person chose, and shows the proposal', async () => {
    const { bodies } = server();
    await open(PEOPLE);
    expect(screen.queryByRole('note'), 'nothing here is a sample').toBeNull();
    await toLastStep();
    expect(await screen.findByText('1 new file')).toBeTruthy();
    expect(screen.getByText('schedule: "0 5 * * *"').closest('details')?.open).toBe(false);
    expect(text()).toContain('The files go on a new branch in GitHub. Nothing changes on the main branch.');
    expect(bodies('propose')).toEqual([]);
    await user.click(sendButton());
    const wanted = {
      ...{ version: 1, kind: 'bring-in', source: 'source-shop-crm-people', domain: 'shop', name: 'people' },
      ...{ owner: 'data-team', meaning: 'One person', refresh: 'Every day', readyBy: '06:00' },
      columns: [
        { name: 'person_id', keep: 'keep', personal: false, meaning: 'The person' },
        { name: 'email', keep: 'keep', personal: true, meaning: 'To sign in' },
        { name: 'nick', keep: 'leave out', personal: false, meaning: '' },
      ],
      rules: [
        { kind: 'unique', column: 'person_id' },
        { kind: 'filled', column: 'person_id' },
        { kind: 'email', column: 'email' },
      ],
    };
    expect(bodies('preview')).toEqual([wanted]);
    expect(bodies('propose')).toEqual([wanted]);
    expect(location.hash).toBe('#requests');
    expect(await screen.findByText('Bring in people')).toBeTruthy();
    expect(screen.getByRole('link', { name: /^Requests ?1$/ })).toBeTruthy();
  });

  it('offers no mask, and says why', async () => {
    server();
    await open(PEOPLE);
    await next();
    expect(screen.queryByRole('option', { name: /mask/i })).toBeNull();
    expect(text()).toContain('masking) is not possible yet');
  });

  it('does not take a name that is wrong or in use', async () => {
    server();
    await open(PEOPLE);
    await next();
    await user.selectOptions(screen.getByLabelText('email'), 'Leave out');
    await user.click(screen.getByRole('checkbox', { name: /I looked at every column/ }));
    await next();
    expect(text()).toContain('more than 1 in 100 rows');
    await next();
    await write('Name of the new table', 'My people');
    await next();
    expect(screen.getByRole('alert').textContent).toContain('only small letters');
    await write('Name of the new table', 'orders');
    expect(screen.getByRole('alert').textContent).toContain('already a table called orders in shop');
  });

  it('asks for a team and a domain when there are more', async () => {
    server();
    await open(PEOPLE, { ...CATALOG, owners: ['a-team', 'b-team'], domains: ['shop', 'stock'] });
    await toLastStep();
    expect(screen.getByRole('alert').textContent).toContain('Choose the domain');
    await user.selectOptions(screen.getByLabelText('Which domain is it part of?'), 'stock');
    expect(screen.getByRole('alert').textContent).toContain('Choose the team');
  });

  it('sends nothing while the files have a mistake', async () => {
    server({ preview: { body: { ...PREVIEW, problems: ['people.yaml: the image is not known.'] } } });
    await open(PEOPLE);
    await toLastStep();
    expect((await screen.findByRole('alert')).textContent).toContain('the image is not known');
    expect(sendButton().disabled).toBe(true);
  });

  it('shows the sentence of the server, and asks again', async () => {
    const { bodies } = server({ preview: { status: 422, body: { error: 'The table is gone.' } } });
    await open(PEOPLE);
    await toLastStep();
    expect((await screen.findByRole('alert')).textContent).toContain('The table is gone.');
    expect(sendButton().disabled).toBe(true);
    await user.click(screen.getByRole('button', { name: 'Ask again' }));
    await waitFor(() => expect(bodies('preview').length).toBe(2));
  });

  it('keeps the choices when it cannot be sent', async () => {
    server({ propose: { status: 422, body: { error: 'This was asked already.' } } });
    await open(PEOPLE);
    await toLastStep();
    await screen.findByText('1 new file');
    await user.click(sendButton());
    expect((await screen.findByRole('alert')).textContent).toContain('Not sent. This was asked already.');
    expect(location.hash).toBe(`#${PEOPLE}`);
    cleanup();
    await open(PEOPLE);
    expect(text()).toContain('people from People');
  });

  it('keeps a file with the sample', async () => {
    server();
    await open('create-pipeline');
    expect(screen.queryByLabelText(/CSV file/)).toBeNull();
    await user.click(screen.getByRole('link', { name: 'Try it with the sample' }));
    await act(async () => void dispatchEvent(new HashChangeEvent('hashchange')));
    expect(screen.getByRole('note').textContent).toContain('A file cannot be sent for real yet.');
    const file = new File(['lead_id,name\n1,Ada\n'], 'leads.csv', { type: 'text/csv' });
    await user.upload(screen.getByLabelText('Or choose a CSV file from your computer'), file);
    expect(await screen.findByText('leads: 1 row')).toBeTruthy();
    expect(screen.getByRole('note').textContent).toContain('Sample.');
  });
});

describe('combine tables, for real', () => {
  it('sends the recipe over real clean tables', async () => {
    const { bodies } = server();
    await open('create-gold');
    expect(screen.queryByRole('note')).toBeNull();
    const choices = within(screen.getByLabelText('What is your question about?')).getAllByRole('option');
    expect(choices.map((option) => option.textContent)).toEqual(['Choose a table', 'Orders', 'Customers']);
    await user.selectOptions(screen.getByLabelText('What is your question about?'), 'Orders');
    await user.click(screen.getByLabelText('Total amount'));
    await next();
    expect(screen.queryByRole('option', { name: /Email|Ingested/ })).toBeNull();
    await user.selectOptions(screen.getByLabelText('Add a split'), 'Placed at');
    await user.selectOptions(screen.getByLabelText('Add a filter'), 'Country (Customers)');
    await next();
    expect(screen.getByRole('alert').textContent).toContain('Give each filter a value');
    await user.type(screen.getByLabelText('Country: value'), 'NL');
    await next();
    await write('Name', 'Sales');
    await write('What do the numbers mean?', 'Orders per month');
    await next();
    expect(screen.getByRole('alert').textContent).toContain('already a table called sales in shop');
    await write('Name', 'Dutch orders');
    expect(text()).toContain('The table is called dutch_orders.');
    await next();
    await screen.findByText('1 new file');
    await user.click(sendButton());
    expect(bodies('propose')).toEqual([
      {
        ...{ version: 1, kind: 'build-gold', domain: 'shop', name: 'dutch_orders', owner: 'data-team' },
        meaning: 'Orders per month',
        recipe: {
          base: 'silver-shop-orders',
          measures: [{ operation: 'count' }, { operation: 'sum', column: 'silver-shop-orders.amount' }],
          groups: [{ column: 'silver-shop-orders.placed_at', by: 'month' }],
          filters: [{ column: 'silver-shop-customers.country', is: 'is', value: 'NL' }],
        },
      },
    ]);
  });

  it('says at the split what the server would refuse', async () => {
    const orders = CATALOG.tables.find(({ id }) => id === 'silver-shop-orders');
    if (!orders) throw new Error('No orders.');
    const named = (name: string, title: string) => ({
      ...{ name, title, type: 'text' as const, stored: 'varchar', meaning: '', from: [] },
    });
    const amount = { ...named('amount', 'Amount'), type: 'number' as const, stored: 'decimal(12,2)' };
    const others = orders.columns.filter(({ name }) => name !== 'amount');
    const changed = { ...orders, columns: [...others, amount, named('currency', 'Currency')] };
    const tables = CATALOG.tables.map((table) => (table === orders ? changed : table));
    await open('create-gold', { ...CATALOG, tables });
    await user.selectOptions(screen.getByLabelText('What is your question about?'), 'Orders');
    await user.click(screen.getByLabelText('Total amount'));
    await next();
    const splits = within(screen.getByLabelText('Add a split'));
    expect(splits.queryByRole('option', { name: 'Amount' })).toBeNull();
    expect(
      within(screen.getByLabelText('Add a filter')).getAllByRole('option', { name: 'Amount' }),
    ).toHaveLength(1);
    await next();
    expect(screen.getByRole('alert').textContent).toContain('Choose at least one split');
    await user.selectOptions(screen.getByLabelText('Add a split'), 'Placed at');
    await next();
    expect(screen.getByRole('alert').textContent).toContain('Amount is an amount: split by currency');
    await user.selectOptions(screen.getByLabelText('Add a split'), 'Currency');
    await next();
    expect(screen.getByLabelText('Name')).toBeTruthy();
  });

  describe('with a query engine', () => {
    const asking = { ...CATALOG, connections: tools(['oltp', 'code_host', 'query_engine']) };
    const base = 'silver-shop-orders';
    const byMonth = {
      ...{ base, measures: [{ operation: 'count' }], filters: [] },
      groups: [{ column: `${base}.placed_at`, by: 'month' }],
    };
    const split = async (name = 'Placed at') => {
      await open(`create-gold-${base}`, asking);
      await next();
      await user.selectOptions(screen.getByLabelText('Add a split'), name);
    };

    it('shows the first rows while somebody chooses', async () => {
      const { bodies } = server({ try: { body: { ...ROWS, more: true } } });
      await split();
      const table = await screen.findByRole('table', { name: 'The first rows, counted now' });
      expect(
        within(table)
          .getAllByRole('cell')
          .map((cell) => cell.textContent),
      ).toEqual(['2026-06', '12']);
      expect(text()).toContain('The table will have more rows than these.');
      expect(bodies('try')).toEqual([byMonth]);
    });

    it('asks nothing before the choice is complete', async () => {
      const { bodies } = server();
      await open(`create-gold-${base}`, asking);
      expect(text()).toContain(
        'The first rows appear here when the choice is complete. Choose at least one split',
      );
      await next();
      await user.selectOptions(screen.getByLabelText('Add a split'), 'Placed at');
      await screen.findByRole('table');
      await user.selectOptions(screen.getByLabelText('Add a filter'), 'Placed at');
      expect(screen.queryByRole('table')).toBeNull();
      expect(text()).toContain('Give each filter a value, or remove it.');
      expect(bodies('try')).toHaveLength(1);
    });

    it('never asks for rows made from a table with personal data, and says which', async () => {
      const { bodies } = server();
      await split('Country (Customers)');
      expect(text()).toContain('this needs Customers, with personal data. You can still ask for the table.');
      await new Promise((done) => setTimeout(done, 500));
      expect(bodies('try')).toEqual([]);
      await next();
      expect(screen.getByLabelText('Name')).toBeTruthy();
    });

    it('says that no row is left, and what is empty in a split', async () => {
      server({ try: { body: { ...ROWS, rows: [] } } });
      await split();
      expect(await screen.findByText(/No row passes these filters, so the table would never/)).toBeTruthy();
      cleanup();
      localStorage.clear();
      const columns = [
        ...(asking.tables[0]?.columns ?? []),
        column('floor', { type: 'number', title: 'Floor' }),
      ];
      const tables = asking.tables.map((table, index) => (index ? table : { ...table, columns }));
      server({
        try: {
          body: {
            ...ROWS,
            rows: [
              ['(empty)', 3],
              ['1200', 1],
            ],
          },
        },
      });
      await open(`create-gold-${base}`, { ...asking, tables });
      await next();
      await user.selectOptions(screen.getByLabelText('Add a split'), 'Floor');
      const cells = within(await screen.findByRole('table')).getAllByRole('cell');
      expect(cells.map((cell) => cell.textContent)).toEqual(['(empty)', '3', '1200', '1']);
    });

    it('can still send when the engine does not answer', async () => {
      server({ try: { status: 503, body: { error: 'The query engine does not answer.' } } });
      await split();
      expect((await screen.findByRole('alert')).textContent).toContain('The query engine does not answer.');
      expect(screen.getByRole('button', { name: 'Ask again' })).toBeTruthy();
      await next();
      expect(screen.getByLabelText('Name')).toBeTruthy();
    });
  });

  it('says without a query engine what is missing', async () => {
    const { bodies } = server();
    await open('create-gold-silver-shop-orders');
    expect(text()).toContain('Not connected yet: the first rows, while you choose.');
    expect(bodies('try')).toEqual([]);
  });

  it('starts from the page of a table that can be combined', async () => {
    await open('table-silver-shop-orders');
    expect(screen.getByRole('link', { name: 'Combine into a new table' })).toBeTruthy();
    cleanup();
    await open('table-silver-live-orders');
    expect(screen.queryByRole('link', { name: 'Combine into a new table' })).toBeNull();
  });
});

describe('requests', () => {
  it('lists the real ones first, and marks the sample', async () => {
    await open('requests', { ...CATALOG, proposals: [PROPOSAL, ...OLD] });
    const sample = screen.getByRole('region', { name: 'Sample requests' });
    expect(within(sample).getByRole('note').textContent).toContain('These are not real');
    const real = text().slice(0, text().indexOf('Sample requests'));
    expect(real).toContain('Bring in peopleWaits for a person');
    expect(real).toContain('Branch portal/people');
    expect(real).toContain('airflow/people.yaml');
    expect(real).toContain('An accepted oneIn the platform');
    expect(real).toContain('A refused oneRefused');
    await user.click(screen.getByText('An accepted one'));
    const link = screen.getByRole('link', { name: 'Open in GitHub' });
    expect(link.getAttribute('href')).toBe('https://code.example/1');
    expect(screen.getByRole('link', { name: /^Requests ?1$/ })).toBeTruthy();
  });

  it.each([
    ['running', 'Checks are running'],
    ['passed', 'Waits for a person'],
    ['failed', 'A check failed'],
  ] as const)('says that the checks of a request are %s', async (checks, words) => {
    await open('requests', { ...CATALOG, proposals: [{ ...PROPOSAL, checks }] });
    expect(text()).toContain(`Bring in people${words}`);
    expect(screen.getByRole('link', { name: /^Requests ?1$/ })).toBeTruthy();
  });

  it('looks again when somebody asks, and keeps what it knows when that fails', async () => {
    const answer = { body: { ...CATALOG, proposals: [{ ...PROPOSAL, state: 'accepted' }] } as unknown };
    const replies: Parameters<typeof server>[0] = { catalog: { status: 503, body: { error: 'No.' } } };
    server(replies);
    await open('requests', { ...CATALOG, proposals: [{ ...PROPOSAL, checks: 'running' }] });
    await user.click(screen.getByRole('button', { name: 'Look again' }));
    expect((await screen.findByRole('alert')).textContent).toBe('No. This is still what we saw before.');
    expect(text()).toContain('Checks are running');
    replies.catalog = answer;
    await user.click(screen.getByRole('button', { name: 'Look again' }));
    expect(await screen.findByText('In the platform')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Look again' })).toBeNull();
  });

  it('says that there are none', async () => {
    await open('requests', { ...CATALOG, proposals: [] });
    expect(text()).toContain('Nobody has asked for anything yet.');
  });

  it('shows the proposal also when the catalog cannot be read again', async () => {
    server({ catalog: { status: 503, body: { error: 'No.' } } });
    await open(PEOPLE);
    await toLastStep();
    await screen.findByText('1 new file');
    await user.click(sendButton());
    expect(await screen.findByText('Bring in people')).toBeTruthy();
  });
});

describe('a code host that is away', () => {
  it('leaves the sample, and says why', async () => {
    const away = { ...CATALOG, connections: tools(['oltp'], { code_host: 'It does not answer.' }) };
    for (const route of ['create', 'create-gold', 'requests']) {
      await open(route, away);
      expect(screen.getByRole('note').textContent, route).toContain(
        'Sample. Requests cannot be sent now. It does not answer.',
      );
      cleanup();
    }
    await open(PEOPLE, away);
    await next();
    for (const box of ['email', 'nick']) await user.selectOptions(screen.getByLabelText(box), 'Leave out');
    await user.click(screen.getByRole('checkbox', { name: /I looked at every column/ }));
    await next();
    await next();
    await user.selectOptions(screen.getByLabelText('Who owns it?'), 'Sales team');
    await next();
    expect(text()).toContain('Cannot be read now. It does not answer. Missing here: sending.');
  });
});
