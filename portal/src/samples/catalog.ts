import { recipeColumns, recipeInputs, type Tables } from '../lib/engine';
import { pipelineTables, sourceTable, suggestRules, tableId } from '../lib/pipeline';
import type { DataApi, PortalRequest, Recipe, Table } from '../types';
import { SOURCES } from './sources';

export const DOMAINS = ['Sales', 'Customers', 'Logistics', 'Finance', 'Marketing'] as const;
export const TEAMS = DOMAINS.map((domain) => `${domain === 'Customers' ? 'Customer' : domain} team`);

const NOT_COPIED_YET = ['campaigns', 'invoices', 'tickets'];

const plan = (name: string) => {
  const source = SOURCES.find((item) => item.name === name);
  if (!source) throw new Error(`No source table ${name}`);
  return pipelineTables(source, {
    privacy: {},
    rules: suggestRules(source.columns),
    refresh: 'Every day',
    readyBy: '06:00',
    owner: source.owner,
    meaning: source.meaning,
  });
};

const copied = SOURCES.filter((source) => !NOT_COPIED_YET.includes(source.name)).flatMap(({ name }) =>
  plan(name),
);

// A platform where everything is fine teaches nothing: one table is late and one has bad rows.
for (const table of copied) {
  if (table.name === 'shipments') table.age = 31;
  if (table.id === 'silver-shipments') table.badDays = [9];
  if (table.id === 'silver-refunds') {
    table.badDays = [0, 1];
    const check = table.checks.find(({ text }) => text.startsWith('Refund value'));
    if (check) check.failed = 3;
  }
}

export function goldTable(
  recipe: Recipe,
  about: Pick<Table, 'name' | 'title' | 'domain' | 'owner' | 'meaning' | 'refresh' | 'readyBy'>,
  tables: Tables,
): Table {
  const columns = recipeColumns(recipe, tables);
  return {
    ...about,
    id: tableId('gold', about.name),
    layer: 'gold',
    age: 3,
    checks: [
      { text: 'Totals are equal to the table they come from', failed: 0 },
      { text: 'No row appears twice', failed: 0 },
    ],
    columns,
    ...(columns.some((column) => column.personal) && { restricted: true }),
    inputs: recipeInputs(recipe, tables),
    recipe,
  };
}

const clean: Tables = new Map(copied.map((table) => [table.id, table]));
const notCancelled = { column: 'silver-orders.status', is: 'is not', value: 'cancelled' } as const;
const gold = [
  goldTable(
    {
      base: 'silver-orders',
      measures: [{ operation: 'sum', column: 'silver-orders.total' }, { operation: 'count' }],
      groups: [{ column: 'silver-orders.placed_on', by: 'day' }, { column: 'silver-orders.country' }],
      filters: [notCancelled],
    },
    {
      name: 'daily_sales',
      title: 'Daily sales',
      domain: 'Sales',
      owner: 'Sales team',
      meaning: 'What we sold each day in each country. Cancelled orders are not counted.',
      refresh: 'Every day',
      readyBy: '07:00',
    },
    clean,
  ),
  goldTable(
    {
      base: 'silver-order-items',
      measures: [
        { operation: 'sum', column: 'silver-order-items.line_total' },
        { operation: 'sum', column: 'silver-order-items.quantity' },
      ],
      groups: [{ column: 'silver-products.product_name' }, { column: 'silver-products.category' }],
      filters: [notCancelled],
    },
    {
      name: 'product_sales',
      title: 'Product sales',
      domain: 'Sales',
      owner: 'Sales team',
      meaning: 'Value and pieces sold for each product since 1 October. Cancelled orders are not counted.',
      refresh: 'Every day',
      readyBy: '07:00',
    },
    clean,
  ),
  goldTable(
    {
      base: 'silver-shipments',
      measures: [
        { operation: 'average', column: 'silver-shipments.delivery_days' },
        { operation: 'sum', column: 'silver-shipments.late_deliveries' },
        { operation: 'count' },
      ],
      groups: [
        { column: 'silver-shipments.shipped_on', by: 'week' },
        { column: 'silver-warehouses.warehouse_name' },
      ],
      filters: [],
    },
    {
      name: 'delivery_performance',
      title: 'Delivery performance',
      domain: 'Logistics',
      owner: 'Logistics team',
      meaning: 'How fast each warehouse delivers, week by week, and how many parcels were late.',
      refresh: 'Every day',
      readyBy: '07:00',
    },
    clean,
  ),
];

export const TABLES: Table[] = [...SOURCES.map((source) => sourceTable(source)), ...copied, ...gold];

export const APIS: DataApi[] = [
  {
    id: 'api-daily-sales',
    name: 'daily-sales',
    title: 'Daily sales for the finance app',
    table: 'gold-daily-sales',
    fields: ['order_date', 'country', 'total_order_value'],
    filters: ['country'],
    audience: 'Finance app',
    perMinute: 60,
  },
];

export const REQUESTS: PortalRequest[] = [
  {
    id: 'sample-campaigns',
    kind: 'pipeline',
    title: 'Pipeline for Campaigns',
    detail: ['From Online shop, every day by 06:00 UTC', 'Owner: Marketing team'],
    sent: '2026-12-21T09:20:00Z',
    stage: 'Being built',
    sample: true,
    checks: [
      { text: 'It has an owner', ok: true },
      { text: 'It says what the data means', ok: true },
      { text: 'Personal data is masked or left out', ok: true },
    ],
    tables: plan('campaigns'),
  },
  {
    id: 'sample-weather',
    kind: 'table',
    title: 'Table: Weather per city',
    detail: ['Where it lives: not known yet', 'Why: explain late deliveries', 'Asked by: Logistics team'],
    sent: '2026-12-20T14:05:00Z',
    stage: 'In review',
    sample: true,
  },
];

export const TERMS: { term: string; meaning: string; table?: string }[] = [
  {
    term: 'Sale',
    meaning: 'An order that was not cancelled. It counts on the day it was placed.',
    table: 'gold-daily-sales',
  },
  {
    term: 'Refund',
    meaning: 'Money given back. It counts on the day it was paid back, not on the day of the order.',
    table: 'silver-refunds',
  },
  {
    term: 'Late delivery',
    meaning: 'A parcel that needed more than 6 days to arrive.',
    table: 'gold-delivery-performance',
  },
  {
    term: 'Customer',
    meaning: 'A person with an account in the shop, with or without orders.',
    table: 'silver-customers',
  },
  { term: 'Day', meaning: 'Always a day in UTC, for every table.' },
];
