// @vitest-environment jsdom
import { act, cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../src/App';
import { broughtIn, databaseTables, findSources, rulesFor, rulesThatStartOff } from '../src/lib/sources';
import { PortalProvider } from '../src/state';
import type { Catalog, Column, Table } from '../src/types';
import { tools } from './tools';

const user = userEvent.setup();
const SHOP = 'PostgreSQL, database shop';
const STOCK = 'MySQL, database stock';
const column = (name: string, more: Partial<Column> = {}): Column => ({
  ...{ name, title: name.replaceAll('_', ' '), type: 'text', stored: 'varchar(40)', meaning: '', from: [] },
  ...more,
});
const table = (id: string, layer: Table['layer'], more: Partial<Table>): Table => ({
  ...{ id, layer, name: id, title: id, domain: 'Shop', owner: '', meaning: `The table ${id} of a database.` },
  ...{ refresh: 'Every day', age: null, checks: [], columns: [], inputs: [] },
  ...more,
});
const PEOPLE = table('source-shop-crm-people', 'source', {
  ...{ name: 'crm.people', title: 'People', system: SHOP, notBroughtIn: true },
  columns: [
    column('person_id', { type: 'number', stored: 'bigint', key: true, soundsPersonal: true }),
    column('email', { soundsPersonal: true, meaning: 'To sign in' }),
    column('nick', {}),
  ],
});
const CATALOG: Catalog = {
  connections: tools(['oltp']),
  owners: ['data-team'],
  domains: ['shop'],
  version: null,
  tables: [
    table('source-shop-sales-orders', 'source', {
      ...{ name: 'sales.orders', title: 'Orders', system: SHOP },
      columns: [column('order_id', { stored: 'bigint', key: true })],
    }),
    table('source-stock-items', 'source', { name: 'items', title: 'Items', system: STOCK }),
    table('bronze-shop-orders', 'bronze', { inputs: ['source-shop-sales-orders'] }),
    table('silver-shop-orders', 'silver', { title: 'Clean orders', inputs: ['bronze-shop-orders'] }),
  ],
  databases: [{ system: SHOP }, { system: STOCK }],
  sourceTables: [
    PEOPLE,
    table('source-stock-shelves', 'source', {
      ...{ name: 'shelves', title: 'Shelves', system: STOCK, notBroughtIn: true },
      columns: [column('shelf_id', { key: true }), column('room', {})],
    }),
  ],
  terms: [],
  problems: [],
};
const ONE_AWAY: Catalog = {
  ...CATALOG,
  databases: [{ system: SHOP }, { system: STOCK, away: 'The database stock does not answer.' }],
  sourceTables: [PEOPLE],
};
const ALL_AWAY: Catalog = {
  ...CATALOG,
  connections: tools([], { oltp: 'The database shop does not answer.' }),
  owners: ['data-team'],
  domains: ['shop'],
  tables: CATALOG.tables.map((item) => ({ ...item, columns: [] })),
  databases: undefined,
  sourceTables: undefined,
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
const next = () => user.click(screen.getByRole('button', { name: 'Next' }));

beforeEach(() => {
  vi.stubGlobal('scrollTo', () => {});
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('bring data in, with the source databases', () => {
  it('offers the real tables that are not here yet, and links to the others', async () => {
    await open('create-pipeline');
    expect(screen.getAllByRole('radio').length).toBe(2);
    const shop = screen.getByRole('group', { name: SHOP });
    expect(within(shop).getByRole('radio', { name: /People crm\.people/ })).toBeTruthy();
    expect(text()).toContain('3 columns, 2 may be personal');
    expect(text()).toContain('Already in the platform (1)');
    expect(screen.getByRole('link', { name: 'Clean orders' }).getAttribute('href')).toBe(
      '#table-silver-shop-orders',
    );
    expect(text(), 'nothing of the sample').not.toContain('Campaigns');
  });

  it('says which part is real', async () => {
    await open('create-pipeline');
    const note = screen.getByRole('note').textContent;
    expect(note).toContain('Partly real. The tables and columns of the company systems are real');
    expect(note).toContain('nobody receives what you send');
  });

  it('finds a table by the name of a column', async () => {
    await open('create-pipeline');
    await user.type(screen.getByLabelText('Search the tables of the company systems'), 'room');
    expect(screen.getAllByRole('radio').length).toBe(1);
    expect(screen.getByRole('radio', { name: /Shelves/ })).toBeTruthy();
  });

  it('goes on only after a person decided about each proposal and looked at the rest', async () => {
    await open('create-pipeline');
    await user.click(screen.getByRole('radio', { name: /People/ }));
    expect(location.hash).toBe('#create-pipeline-source-shop-crm-people');
    await next();
    await next();
    expect(screen.getByRole('alert').textContent).toContain('person id, email. It may be personal data');
    await user.selectOptions(screen.getByLabelText('person id'), 'Keep it: not about a person');
    await user.selectOptions(screen.getByLabelText('email'), 'Personal: mask it (a•••)');
    await user.selectOptions(screen.getByLabelText('nick'), 'Leave out');
    expect(screen.getByRole('alert').textContent).toContain('Look at every column');
    await user.click(screen.getByRole('checkbox', { name: /I looked at every column/ }));
    const preview = screen.getByLabelText('Preview').textContent;
    expect(preview).toContain('email varchar(40) Personal, masked');
    expect(preview).not.toContain('nick');
    await next();
    expect(screen.getByRole('checkbox', { name: /^Each person id appears once/ })).toBeTruthy();
    expect(text()).not.toMatch(/All rows pass|set aside now|\d rows/);
    await next();
    await user.selectOptions(screen.getByLabelText('Who owns it?'), 'Sales team');
    await user.type(screen.getByLabelText('What does one row mean?'), 'One person');
    await next();
    expect(text()).toContain('Not connected yet: sending. Nobody receives this request.');
    expect(text()).not.toContain('set aside today');
    await user.click(screen.getByRole('button', { name: 'Add to the sample requests' }));
    expect(screen.getByRole('note').textContent).toContain('Sample.');
    const request = screen.getByText('Pipeline for People').closest('details') as HTMLElement;
    expect(request.textContent).toContain('2 columns, 3 rules');
    expect(within(request).queryByRole('link'), 'the real table is not mixed into the sample').toBeNull();
  });

  it('asks again when an answer changes', async () => {
    await open('create-pipeline-source-stock-shelves');
    await next();
    const looked = screen.getByRole('checkbox', { name: /I looked at every column/ }) as HTMLInputElement;
    await user.click(looked);
    expect(looked.checked).toBe(true);
    await user.selectOptions(screen.getByLabelText('room'), 'Leave out');
    expect(looked.checked).toBe(false);
  });

  it('does not bring a table in twice', async () => {
    await open('create-pipeline-source-shop-sales-orders');
    await next();
    expect(screen.getByRole('alert').textContent).toContain('Orders is already in the platform');
  });

  it('still reads a CSV file', async () => {
    await open('create-pipeline');
    const file = new File(['lead_id,name\n1,Ada\n2,Bo\n'], 'leads.csv', { type: 'text/csv' });
    await user.upload(screen.getByLabelText('Or choose a CSV file from your computer'), file);
    expect(await screen.findByText('leads: 2 rows')).toBeTruthy();
    expect(screen.getByLabelText('Preview').textContent).toContain('2 rows');
  });
});

describe('a database that is away', () => {
  it('is named, and the tables of the other one are there', async () => {
    await open('create-pipeline', ONE_AWAY);
    expect(text()).toContain(`${STOCK}: cannot be read now. The database stock does not answer.`);
    expect(screen.getByRole('radio', { name: /People/ })).toBeTruthy();
    cleanup();
    await open('table-source-stock-items', ONE_AWAY);
    expect(text()).toContain('Cannot be read now. The database stock does not answer.');
    cleanup();
    await open('table-source-stock-shelves', ONE_AWAY);
    expect(text()).toContain('Its tables can be missing here');
  });

  it('leaves no sample table when all are away, and a file still works', async () => {
    await open('create-pipeline', ALL_AWAY);
    expect(text()).toContain('Cannot be read now. The database shop does not answer. Missing here:');
    expect(screen.queryAllByRole('radio')).toEqual([]);
    expect(screen.getByLabelText('Or choose a CSV file from your computer')).toBeTruthy();
    cleanup();
    await open('table-source-shop-sales-orders', ALL_AWAY);
    expect(text()).toContain('Cannot be read now. The database shop does not answer.');
  });
});

describe('a source table', () => {
  it('has its columns, and what only sounds personal is not said to be personal', async () => {
    await open('table-source-shop-crm-people');
    expect(text()).toContain('emailSounds personal');
    expect(text()).toContain('is a guess from the name of a column. A person decides.');
    expect(screen.getByRole('link', { name: 'Bring it in' }).getAttribute('href')).toBe(
      '#create-pipeline-source-shop-crm-people',
    );
  });

  it('says when its database does not have it any more', async () => {
    await open('table-source-stock-items');
    expect(text()).toContain('The database does not show this table.');
  });

  it('has all its columns, also when lineage names each of them', async () => {
    const seen = (more: Partial<Column>) => ({
      ...CATALOG,
      tables: CATALOG.tables.map((item) =>
        item.name === 'sales.orders'
          ? { ...item, columns: [column('order_id', { seenByLineage: true, ...more })] }
          : item,
      ),
    });
    await open('table-source-shop-sales-orders', seen({}));
    expect(text()).not.toContain('Only the columns that other tables use are listed');
    cleanup();
    await open('table-source-shop-sales-orders', {
      ...seen({ stored: undefined }),
      databases: [{ system: SHOP, away: 'The database shop does not answer.' }, { system: STOCK }],
    });
    expect(text()).toContain('Only the columns that other tables use are listed');
    expect(text()).toContain('The database shop does not answer. Missing here: the full list');
  });

  it('is in Data, but not in the picture of the platform, while nobody brought it in', async () => {
    await open('data');
    await user.click(screen.getByRole('button', { name: 'Company systems' }));
    expect(text()).toContain('PeopleThe table source-shop-crm-people of a database.SystemNot brought in yet');
    cleanup();
    for (const route of ['home', 'lineage']) {
      await open(route);
      expect(text(), route).toContain('Orders');
      expect(text(), route).not.toContain('People');
      cleanup();
    }
  });
});

describe('what the page works out itself', () => {
  const tables = new Map([...CATALOG.tables, PEOPLE].map((item) => [item.id, item]));

  it('finds the cleanest copy of a source table', () => {
    expect(broughtIn('source-shop-sales-orders', tables)?.id).toBe('silver-shop-orders');
    expect(broughtIn(PEOPLE.id, tables)).toBeUndefined();
  });

  it('needs every word of a search', () => {
    const sources = databaseTables(tables);
    expect(findSources(sources, 'people email').map(({ name }) => name)).toEqual([PEOPLE.id]);
    expect(findSources(sources, 'people room')).toEqual([]);
  });

  it('proposes no rule that a key of two columns breaks', () => {
    const [a, b, c] = [column('a', { key: true }), column('b', { key: true }), column('c')];
    expect(rulesFor([a, c]).map(({ kind }) => kind)).toEqual(['unique', 'filled', 'filled']);
    expect(rulesFor([a, b]).map(({ kind }) => kind)).toEqual(['filled', 'filled']);
    expect(rulesThatStartOff([a, c])).toEqual([{ kind: 'filled', column: 'c' }]);
  });
});
