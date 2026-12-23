import { describe, expect, it } from 'vitest';
import { lookups } from '../src/lib/engine';
import {
  type BringInChoice,
  bringIn,
  buildGold,
  canCombine,
  cleanTables,
  nameProblem,
  plainName,
} from '../src/lib/request';
import type { SourceTable } from '../src/samples/sources';
import type { Column, Table } from '../src/types';

const column = (name: string, more: Partial<Column> = {}): Column => ({
  ...{ name, title: name, type: 'text', meaning: '', from: [] },
  ...more,
});
const clean = (name: string, more: Partial<Table> = {}): Table => ({
  ...{ id: `silver-shop-${name}`, name, title: name, layer: 'silver', domain: 'Shop', owner: 'data-team' },
  ...{ meaning: '', refresh: 'Every day', age: null, checks: [], columns: [], inputs: [] },
  ...{ path: `silver/shop/${name}`, format: 'parquet', described: true },
  ...more,
});
const mapOf = (...tables: Table[]) => new Map(tables.map((table) => [table.id, table]));

describe('the name of a new table', () => {
  it('starts as the name in the database, without its schema', () => {
    expect(plainName('crm.addresses')).toBe('addresses');
    expect(plainName('Sales.Order Lines')).toBe('order_lines');
    expect(plainName('')).toBe('');
  });

  it('can be used by the platform, and is new', () => {
    const tables = mapOf(clean('orders'));
    const problem = (name: string, domain = 'shop') =>
      nameProblem({ name, domain, owner: 'data-team' }, ['bronze', 'silver'], tables);
    expect(problem('people')).toBe('');
    expect(problem('')).toContain('Give the table a name');
    for (const wrong of ['2024', 'My table', 'a-b', '_x', 'é'])
      expect(problem(wrong), wrong).toContain('letter');
    expect(problem('a'.repeat(61))).toContain('at most 60');
    expect(problem('orders')).toContain('already a table called orders in shop');
    expect(problem('orders', 'stock')).toBe('');
  });
});

describe('a request to bring a table in', () => {
  const source: SourceTable = {
    ...{
      name: 'source-shop-crm-people',
      title: 'People',
      system: 'A',
      domain: 'Shop',
      owner: '',
      meaning: '',
    },
    columns: [
      column('person_id', { key: true, meaning: 'The person' }),
      column('email', { soundsPersonal: true }),
      column('nick'),
    ],
  };
  const choice: BringInChoice = {
    ...{ domain: 'shop', name: 'people', owner: 'data-team', meaning: ' One person ', refresh: 'Every day' },
    answers: { email: 'keep', nick: 'leave out' },
    ...{ meanings: { email: 'To sign in ' }, readyBy: '06:00' },
    off: [{ kind: 'email', column: 'email' }],
  };

  it('names every column, also the ones to leave out, and no rule about those', () => {
    expect(bringIn(source, choice)).toEqual({
      version: 1,
      kind: 'bring-in',
      source: 'source-shop-crm-people',
      domain: 'shop',
      name: 'people',
      owner: 'data-team',
      meaning: 'One person',
      refresh: 'Every day',
      readyBy: '06:00',
      columns: [
        { name: 'person_id', keep: 'keep', personal: false, meaning: 'The person' },
        { name: 'email', keep: 'keep', personal: true, meaning: 'To sign in' },
        { name: 'nick', keep: 'leave out', personal: false, meaning: '' },
      ],
      rules: [
        { kind: 'unique', column: 'person_id' },
        { kind: 'filled', column: 'person_id' },
      ],
    });
  });

  it('has a time only when it runs once a day', () => {
    expect(bringIn(source, { ...choice, refresh: 'Every hour' })).not.toHaveProperty('readyBy');
  });
});

describe('a request for a gold table', () => {
  it('has the recipe, and no word about how it is made', () => {
    const recipe = {
      base: 'silver-shop-orders',
      measures: [{ operation: 'count' as const }],
      groups: [],
      filters: [],
    };
    const place = { domain: 'shop', name: 'busy_days', owner: 'data-team' };
    expect(buildGold(place, 'Orders ', recipe)).toEqual({
      ...{ version: 1, kind: 'build-gold', domain: 'shop', name: 'busy_days', owner: 'data-team' },
      ...{ meaning: 'Orders', recipe },
    });
  });

  it('is made of described tables that a pipeline writes, without the columns of the platform', () => {
    expect(canCombine(clean('orders'))).toBe(true);
    expect(canCombine(clean('live', { format: 'delta' }))).toBe(false);
    expect(canCombine(clean('new', { described: false }))).toBe(false);
    expect(canCombine(clean('raw', { layer: 'bronze' }))).toBe(false);
    const orders = clean('orders', { columns: [column('status'), column('_ingested_at')] });
    const found = cleanTables(mapOf(orders, clean('live', { format: 'delta' })));
    expect([...found.keys()]).toEqual(['silver-shop-orders']);
    expect(found.get('silver-shop-orders')?.columns.map(({ name }) => name)).toEqual(['status']);
  });

  it('never goes by one column of a key of two: it would count rows twice', () => {
    const parcels = clean('parcels', { columns: [column('parcel_id')] });
    const events = clean('events', {
      columns: [column('parcel_id', { key: true }), column('time', { key: true })],
    });
    expect([...lookups(parcels.id, mapOf(parcels, events)).keys()]).toEqual([parcels.id]);
    const boxes = clean('boxes', { columns: [column('parcel_id', { key: true })] });
    expect([...lookups(parcels.id, mapOf(parcels, events, boxes)).keys()]).toEqual([parcels.id, boxes.id]);
  });
});
