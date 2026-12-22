import { describe, expect, it } from 'vitest';
import { readFile } from '../src/lib/csv';
import {
  columnOf,
  lookups,
  periodStart,
  recipeInputs,
  rowsOf,
  run,
  toSql,
  visibleRows,
} from '../src/lib/engine';
import { health, traceColumn, traceTable, troubleBefore } from '../src/lib/lineage';
import { applyRules, looksPersonal, pipelineTables, suggestRules } from '../src/lib/pipeline';
import { APIS, REQUESTS, TABLES } from '../src/samples/catalog';
import { SAMPLE_ROWS } from '../src/samples/rows';
import { SOURCES } from '../src/samples/sources';
import type { Row, Table } from '../src/types';

const tables = new Map(TABLES.map((table) => [table.id, table]));
const table = (id: string) => tables.get(id) as Table;
const total = (rows: Row[], name: string) => rows.reduce((sum, row) => sum + Number(row[name] ?? 0), 0);

describe('catalog', () => {
  it('names only columns that exist', () => {
    const refs = [...TABLES, ...(REQUESTS[0]?.tables ?? [])].flatMap((t) => t.columns.flatMap((c) => c.from));
    expect(refs.length).toBeGreaterThan(100);
    const all = new Map([...tables, ...(REQUESTS[0]?.tables ?? []).map((t) => [t.id, t] as const)]);
    expect(refs.filter((ref) => !columnOf(ref, all))).toEqual([]);
    for (const api of APIS)
      for (const field of api.fields) expect(columnOf(`${api.table}.${field}`, tables)).toBeDefined();
  });

  it('has sample rows with exactly the columns of each source', () => {
    for (const source of SOURCES) {
      const rows = SAMPLE_ROWS[source.name] ?? [];
      expect(rows.length, source.name).toBeGreaterThan(0);
      expect(Object.keys(rows[0] as Row).sort()).toEqual(source.columns.map((c) => c.name).sort());
    }
  });
});

describe('gold tables', () => {
  const sold = (SAMPLE_ROWS.orders ?? []).filter((order) => order.status !== 'cancelled');

  it('adds up to the orders that were not cancelled', () => {
    const rows = rowsOf(table('gold-daily-sales'), tables);
    expect(total(rows, 'total_order_value')).toBeCloseTo(total(sold, 'total'), 2);
    expect(total(rows, 'number_of_orders')).toBe(sold.length);
  });

  it('never counts a row twice when tables are combined over two steps', () => {
    const ids = new Set(sold.map((order) => order.order_id));
    const lines = (SAMPLE_ROWS.order_items ?? []).filter((line) => ids.has(line.order_id ?? null));
    expect(total(rowsOf(table('gold-product-sales'), tables), 'total_line_value')).toBeCloseTo(
      total(lines, 'line_total'),
      2,
    );
  });

  it('offers only tables that give one row for each row', () => {
    expect([...lookups('silver-orders', tables).keys()]).toEqual(['silver-orders', 'silver-customers']);
    expect([...lookups('silver-order-items', tables).keys()]).toContain('silver-customers');
  });

  it('keeps the rows behind each number', () => {
    const recipe = table('gold-daily-sales').recipe;
    if (!recipe) throw new Error('no recipe');
    const { rows, behind } = run(recipe, tables);
    rows.forEach((row, index) => {
      expect(total(behind[index] ?? [], 'total')).toBeCloseTo(Number(row.total_order_value), 2);
    });
  });

  it('ignores empty values in an average, and gives nothing when all are empty', () => {
    const recipe = {
      base: 'silver-shipments',
      measures: [{ operation: 'average' as const, column: 'silver-shipments.delivery_days' }],
      groups: [{ column: 'silver-orders.status' }],
      filters: [],
    };
    const rows = run(recipe, tables).rows;
    expect(rows.find((row) => row.order_status === 'shipped')?.average_delivery_days).toBeNull();
    expect(
      Number(rows.find((row) => row.order_status === 'delivered')?.average_delivery_days),
    ).toBeGreaterThan(1);
  });

  it('starts a week on Monday', () => {
    expect(periodStart('2026-10-04', 'week')).toBe('2026-09-28');
    expect(periodStart('2026-10-05', 'week')).toBe('2026-10-05');
    expect(periodStart('2026-10-05', 'month')).toBe('2026-10');
  });

  it('filters numbers as numbers', () => {
    const recipe = {
      base: 'silver-orders',
      measures: [{ operation: 'count' as const }],
      groups: [],
      filters: [{ column: 'silver-orders.total', is: 'at least' as const, value: '100' }],
    };
    const expected = (SAMPLE_ROWS.orders ?? []).filter((order) => Number(order.total) >= 100).length;
    expect(run(recipe, tables).rows[0]?.number_of_orders).toBe(expected);
  });

  it('writes SQL with each join after the table it needs, and safe text', () => {
    const recipe = {
      base: 'silver-order-items',
      measures: [{ operation: 'count' as const }],
      groups: [{ column: 'silver-customers.segment' }],
      filters: [{ column: 'silver-orders.country', is: 'is' as const, value: "Cote d'Ivoire" }],
    };
    expect(recipeInputs(recipe, tables)).toContain('silver-orders');
    expect(toSql(recipe, tables)).toBe(
      [
        'SELECT\n  customers.segment AS segment,\n  count(*) AS number_of_order_lines',
        'FROM silver.order_items',
        'LEFT JOIN silver.orders ON orders.order_id = order_items.order_id',
        'LEFT JOIN silver.customers ON customers.customer_id = orders.customer_id',
        "WHERE orders.country = 'Cote d''Ivoire'",
        'GROUP BY 1',
      ].join('\n'),
    );
  });
});

describe('lineage', () => {
  it('follows a table to its sources and its users', () => {
    const { before, after } = traceTable('silver-orders', tables, APIS);
    expect([...before].sort()).toEqual(['bronze-orders', 'source-orders']);
    expect([...after]).toEqual(
      expect.arrayContaining(['gold-daily-sales', 'gold-product-sales', 'api-daily-sales']),
    );
  });

  it('follows one column, and not its neighbours', () => {
    const { before, after } = traceColumn('silver-orders.total', tables, APIS);
    expect([...before]).toEqual(['bronze-orders.total', 'source-orders.total']);
    expect([...after]).toEqual(['gold-daily-sales.total_order_value', 'api-daily-sales.total_order_value']);
  });

  it('says which earlier table is the reason for a late number', () => {
    expect(health(table('gold-delivery-performance'))).toBe('good');
    expect(troubleBefore('gold-delivery-performance', tables).map((t) => t.id)).toContain('silver-shipments');
    expect(troubleBefore('gold-daily-sales', tables)).toEqual([]);
  });
});

describe('pipelines', () => {
  const tickets = SOURCES.find((source) => source.name === 'tickets');
  const customers = SOURCES.find((source) => source.name === 'customers');
  if (!tickets || !customers) throw new Error('missing source');
  const options = { refresh: 'Every day', readyBy: '06:00', owner: 'x', meaning: 'y' } as const;

  it('sets bad rows aside and counts each one once', () => {
    const rows = SAMPLE_ROWS.tickets ?? [];
    const rules = suggestRules(tickets.columns);
    const { kept, aside } = applyRules(rows, rules);
    expect(kept.length + aside.reduce((a, b) => a + b, 0)).toBe(rows.length);
    expect(aside).toEqual([2, 0, 1]);
  });

  it('masks, leaves out, and asks for access only when personal data stays readable', () => {
    const privacy = { full_name: 'leave out', email: 'mask', phone: 'mask' } as const;
    const [, clean] = pipelineTables(customers, {
      ...options,
      rules: suggestRules(customers.columns),
      privacy,
    });
    expect(clean?.restricted).toBeUndefined();
    expect(clean?.columns.map((column) => column.name)).not.toContain('full_name');
    expect(clean?.rules?.some((rule) => rule.column === 'full_name')).toBe(false);
    expect(rowsOf(clean as Table)[0]?.email).toBe('a•••@example.com');
    expect(table('silver-customers').restricted).toBe(true);
  });

  it('hides personal values from people without access', () => {
    const { columns } = table('silver-customers');
    const rows = rowsOf(table('silver-customers'));
    expect(visibleRows(rows, columns, false)[0]?.full_name).toBe('A•••');
    expect(visibleRows(rows, columns, true)[0]?.full_name).toBe('Ana A.');
  });

  it('knows personal columns by name', () => {
    expect(['Email', 'customer_phone', 'Home address', 'birth date'].map(looksPersonal)).toEqual([
      true,
      true,
      true,
      true,
    ]);
    expect(['product_name', 'total', 'country'].map(looksPersonal)).toEqual([false, false, false]);
  });
});

describe('uploaded files', () => {
  it('finds types, the key and personal columns', () => {
    const { source, rows } = readFile(
      'Store targets.csv',
      'Store;Email;Target value;From\n1;"a@b.co";10.5;2026-01-01\n2;;"20";2026-02-01\n',
    );
    expect(source.name).toBe('store_targets');
    expect(source.columns.map((c) => [c.name, c.type, c.key, c.personal])).toEqual([
      ['store', 'number', true, false],
      ['email', 'text', false, true],
      ['target_value', 'money', false, false],
      ['from', 'date', false, false],
    ]);
    expect(rows[1]).toEqual({ store: 2, email: null, target_value: 20, from: '2026-02-01' });
  });

  it('keeps commas, quotes and line breaks inside quotes', () => {
    expect(readFile('a.csv', 'a,b\r\n1,"x, ""y""\nz"').rows[0]?.b).toBe('x, "y"\nz');
  });

  it('explains what is wrong with a file', () => {
    expect(() => readFile('a.csv', 'a,b\n1')).toThrow('Row 2 has 1 values');
    expect(() => readFile('a.csv', 'a,A\n1,2')).toThrow('Two columns');
    expect(() => readFile('a.csv', 'a,b')).toThrow('at least one row');
  });
});
