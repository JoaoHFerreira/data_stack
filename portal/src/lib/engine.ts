import { SAMPLE_ROWS } from '../samples/rows';
import type { Column, Filter, Group, Measure, Recipe, Ref, Row, SharedNumber, Table, Value } from '../types';
import { applyRules, maskValue, slug } from './pipeline';

export type Tables = ReadonlyMap<string, Table>;

export function splitRef(ref: Ref): [table: string, column: string] {
  const dot = ref.indexOf('.');
  return [ref.slice(0, dot), ref.slice(dot + 1)];
}

export function columnOf(ref: Ref, tables: Tables): Column | undefined {
  const [table, name] = splitRef(ref);
  return tables.get(table)?.columns.find((column) => column.name === name);
}

/**
 * The tables that can add a label to each row of `base`, with the way to reach them.
 *
 * Only ways that give at most one row are followed (a customer number leads to one customer). So
 * combining tables can never count a row twice, which is the usual mistake with sales and refunds.
 * One column of a key of two is no such way: several rows have the same value there.
 */
export function lookups(base: string, tables: Tables): Map<string, Ref[]> {
  const found = new Map<string, Ref[]>([[base, []]]);
  const clean = [...tables.values()].filter((table) => table.layer === 'silver' && !table.requested);
  for (const [id, path] of found) {
    for (const column of tables.get(id)?.columns ?? []) {
      if (column.key) continue;
      const target = clean.find((table) => keyOf(table) === column.name);
      if (target && !found.has(target.id)) found.set(target.id, [...path, `${id}.${column.name}`]);
    }
  }
  return found;
}

/** The column that names each row by itself. */
function keyOf(table: Table): string | undefined {
  const keys = table.columns.filter((column) => column.key);
  return keys.length === 1 ? keys[0]?.name : undefined;
}

const indexes = new WeakMap<Row[], Map<Value, Row>>();
function rowByKey(table: Table, key: string, value: Value): Row | undefined {
  const rows = rowsOf(table);
  let index = indexes.get(rows);
  if (!index) {
    index = new Map(rows.map((row) => [row[key] ?? null, row]));
    indexes.set(rows, index);
  }
  return index.get(value);
}

function reader(recipe: Recipe, tables: Tables): (row: Row, ref: Ref) => Value {
  const ways = lookups(recipe.base, tables);
  return (row, ref) => {
    const [target, name] = splitRef(ref);
    let current: Row | undefined = row;
    const steps = ways.get(target) ?? [];
    steps.forEach((step, index) => {
      const next = steps[index + 1];
      const table = tables.get(next ? splitRef(next)[0] : target);
      const key = splitRef(step)[1];
      current = current && table && rowByKey(table, key, current[key] ?? null);
    });
    return current?.[name] ?? null;
  };
}

export function periodStart(date: string, by: Group['by']): string {
  if (by === 'month') return date.slice(0, 7);
  if (by !== 'week') return date;
  const day = new Date(`${date}T00:00:00Z`);
  day.setUTCDate(day.getUTCDate() - ((day.getUTCDay() + 6) % 7));
  return day.toISOString().slice(0, 10);
}

function passes(value: Value, filter: Filter): boolean {
  if (filter.is === 'is') return String(value ?? '') === filter.value;
  if (filter.is === 'is not') return String(value ?? '') !== filter.value;
  if (value === null) return false;
  // Dates are written year first, so the order of the text is the order of time.
  const [left, right] = typeof value === 'number' ? [value, Number(filter.value)] : [value, filter.value];
  return filter.is === 'at least' ? left >= right : left <= right;
}

/** The shared number that a measure names. */
export const sharedOf = ({ operation, column }: Measure, tables: Tables): SharedNumber | undefined => {
  if (operation !== 'shared') return undefined;
  const [table, name] = splitRef(column ?? '');
  return tables.get(table)?.numbers?.find((number) => number.name === name);
};

export function measureTitle({ operation, column }: Measure, recipe: Recipe, tables: Tables): string {
  if (operation === 'count') return `Number of ${tables.get(recipe.base)?.title.toLowerCase() ?? 'rows'}`;
  if (operation === 'shared') return sharedOf({ operation, column }, tables)?.title ?? '';
  const title = columnOf(column ?? '', tables)?.title.toLowerCase() ?? '';
  return operation === 'sum' ? `Total ${title}` : `Average ${title}`;
}
export function groupTitle({ column, by }: Group, tables: Tables): string {
  const title = columnOf(column, tables)?.title ?? '';
  return by && by !== 'day' ? `${title} (${by})` : title;
}

export const lowerFirst = (text: string) => text.charAt(0).toLowerCase() + text.slice(1);

/** Column names follow the titles, so that people and SQL use the same words. */
export const measureName = (measure: Measure, recipe: Recipe, tables: Tables) =>
  slug(measureTitle(measure, recipe, tables));
export const groupName = (group: Group, tables: Tables) => slug(groupTitle(group, tables));

export interface Result {
  rows: Row[];
  /** For each row of the result, the rows of the base table behind it. */
  behind: Row[][];
}

export function run(recipe: Recipe, tables: Tables): Result {
  const base = tables.get(recipe.base);
  if (!base) return { rows: [], behind: [] };
  const read = reader(recipe, tables);
  const buckets = new Map<string, { labels: Row; members: Row[] }>();
  for (const row of rowsOf(base)) {
    if (!recipe.filters.every((filter) => passes(read(row, filter.column), filter))) continue;
    const labels: Row = {};
    for (const group of recipe.groups) {
      const value = read(row, group.column);
      labels[groupName(group, tables)] =
        group.by && value !== null ? periodStart(String(value), group.by) : value;
    }
    const id = JSON.stringify(labels);
    const bucket = buckets.get(id) ?? { labels, members: [] };
    bucket.members.push(row);
    buckets.set(id, bucket);
  }
  const sorted = [...buckets.values()].sort((a, b) => compareRows(a.labels, b.labels));
  return {
    rows: sorted.map(({ labels, members }) => {
      const row = { ...labels };
      for (const measure of recipe.measures) {
        row[measureName(measure, recipe, tables)] = calculate(
          measure,
          members.map((member) => (measure.column ? read(member, measure.column) : null)),
        );
      }
      return row;
    }),
    behind: sorted.map(({ members }) => members),
  };
}

function calculate({ operation }: Measure, all: Value[]): Value {
  if (operation === 'count') return all.length;
  const values = all.filter((value) => value !== null).map(Number);
  if (values.length === 0) return null;
  const sum = values.reduce((total, value) => total + value, 0);
  return Math.round((operation === 'sum' ? sum : sum / values.length) * 100) / 100;
}

/** Newest date first, then by name. */
function compareRows(a: Row, b: Row): number {
  for (const name of Object.keys(a)) {
    const [left, right] = [String(a[name] ?? ''), String(b[name] ?? '')];
    if (left !== right)
      return /^\d{4}-\d\d/.test(left) ? right.localeCompare(left) : left.localeCompare(right);
  }
  return 0;
}

export function recipeColumns(recipe: Recipe, tables: Tables): Column[] {
  const key = lookups(recipe.base, tables);
  const via = (ref: Ref) => [ref, ...(key.get(splitRef(ref)[0]) ?? [])];
  const groups = recipe.groups.map((group): Column => {
    const source = columnOf(group.column, tables);
    return {
      name: groupName(group, tables),
      title: groupTitle(group, tables),
      // A month has no day, so it is a label.
      type: group.by === 'month' ? 'text' : (source?.type ?? 'text'),
      meaning: source?.meaning ?? '',
      ...(source?.personal && { personal: true }),
      from: via(group.column),
    };
  });
  const base = tables.get(recipe.base);
  const measures = recipe.measures.map((measure): Column => {
    const source = measure.column ? columnOf(measure.column, tables) : undefined;
    const title = measureTitle(measure, recipe, tables);
    const id = base?.columns.find((column) => column.key);
    const shared = sharedOf(measure, tables);
    if (shared) {
      const type = shared.unit === 'share' ? 'share' : 'number';
      return { name: shared.name, title, type, meaning: shared.meaning, from: [] };
    }
    return {
      name: measureName(measure, recipe, tables),
      title,
      type: source?.type ?? 'number',
      meaning: source ? `${title}: ${lowerFirst(source.meaning)}` : title,
      from: measure.column ? via(measure.column) : id ? [`${recipe.base}.${id.name}`] : [],
    };
  });
  return [...groups, ...measures];
}

export function recipeInputs(recipe: Recipe, tables: Tables): string[] {
  const ways = lookups(recipe.base, tables);
  const used = [
    ...recipe.groups.map((group) => group.column),
    ...recipe.filters.map((filter) => filter.column),
    ...recipe.measures.flatMap((measure) => measure.column ?? []),
  ];
  const ids = used.flatMap((ref) => [
    splitRef(ref)[0],
    ...(ways.get(splitRef(ref)[0]) ?? []).map((r) => splitRef(r)[0]),
  ]);
  return [...new Set([recipe.base, ...ids])];
}

/** The same question in SQL, for people who prefer to read that. */
export function toSql(recipe: Recipe, tables: Tables): string {
  const nameOf = (id: string) => tables.get(id)?.name ?? id;
  const sql = (ref: Ref) => `${nameOf(splitRef(ref)[0])}.${splitRef(ref)[1]}`;
  const ways = lookups(recipe.base, tables);
  const labels = recipe.groups.map((group) => {
    const column =
      group.by && group.by !== 'day' ? `date_trunc('${group.by}', ${sql(group.column)})` : sql(group.column);
    return `${column} AS ${groupName(group, tables)}`;
  });
  const numbers = recipe.measures.map((measure) => {
    const call = { count: 'count', sum: 'sum', average: 'avg', shared: 'metric' }[measure.operation];
    return `${call}(${measure.column ? sql(measure.column) : '*'}) AS ${measureName(measure, recipe, tables)}`;
  });
  const joins = recipeInputs(recipe, tables)
    .slice(1)
    .sort((a, b) => (ways.get(a)?.length ?? 0) - (ways.get(b)?.length ?? 0))
    .map((id) => {
      const step = ways.get(id)?.at(-1) ?? '.';
      return `LEFT JOIN silver.${nameOf(id)} ON ${nameOf(id)}.${splitRef(step)[1]} = ${sql(step)}`;
    });
  const signs = { is: '=', 'is not': 'IS DISTINCT FROM', 'at least': '>=', 'at most': '<=' };
  const where = recipe.filters.map((filter) => {
    const number = ['number', 'money'].includes(columnOf(filter.column, tables)?.type ?? '');
    const value = number ? String(Number(filter.value)) : `'${filter.value.replaceAll("'", "''")}'`;
    return `${sql(filter.column)} ${signs[filter.is]} ${value}`;
  });
  return [
    `SELECT\n  ${[...labels, ...numbers].join(',\n  ')}`,
    `FROM silver.${nameOf(recipe.base)}`,
    ...joins,
    ...(where.length ? [`WHERE ${where.join('\n  AND ')}`] : []),
    ...(labels.length ? [`GROUP BY ${labels.map((_, index) => index + 1).join(', ')}`] : []),
  ].join('\n');
}

const cache = new WeakMap<Table, Row[]>();
/** The rows of a table, as they are stored. Sample data: the portal is not connected to a lake yet. */
export function rowsOf(table: Table, tables?: Tables): Row[] {
  if (table.recipe) return tables ? run(table.recipe, tables).rows : [];
  let rows = cache.get(table);
  if (!rows) {
    const stored = table.uploaded ?? SAMPLE_ROWS[table.name] ?? [];
    const kept = table.rules ? applyRules(stored, table.rules).kept : stored;
    rows = kept.map((row) =>
      Object.fromEntries(
        table.columns.map((column) => {
          const value = row[column.name] ?? null;
          return [column.name, column.masked && value !== null ? maskValue(value) : value];
        }),
      ),
    );
    cache.set(table, rows);
  }
  return rows;
}

/** What this person may see: personal columns stay hidden until access is given. */
export function visibleRows(rows: Row[], columns: Column[], allowed: boolean): Row[] {
  const hidden = allowed ? [] : columns.filter((column) => column.personal && !column.masked);
  if (hidden.length === 0) return rows;
  return rows.map((row) => {
    const copy = { ...row };
    for (const { name } of hidden) if (copy[name] != null) copy[name] = maskValue(copy[name]);
    return copy;
  });
}
