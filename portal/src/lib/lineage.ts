import type { CardUse, DataApi, Ref, Table } from '../types';
import { splitRef, type Tables } from './engine';

type Links = Map<string, string[]>;

function follow(start: string, links: Links): Set<string> {
  const found = new Set<string>();
  const queue = [start];
  for (let id = queue.shift(); id !== undefined; id = queue.shift()) {
    for (const next of links.get(id) ?? []) {
      if (!found.has(next)) {
        found.add(next);
        queue.push(next);
      }
    }
  }
  return found;
}

function reverse(links: Links): Links {
  const back: Links = new Map();
  for (const [id, sources] of links) {
    for (const source of sources) back.set(source, [...(back.get(source) ?? []), id]);
  }
  return back;
}

export interface Trace {
  before: Set<string>;
  after: Set<string>;
}
const trace = (start: string, links: Links): Trace => ({
  before: follow(start, links),
  after: follow(start, reverse(links)),
});

/** Every table and API that feeds `id`, and every one that uses it. */
export function traceTable(id: string, tables: Tables, apis: DataApi[]): Trace {
  const links: Links = new Map([...tables.values()].map((table) => [table.id, table.inputs]));
  for (const api of apis) links.set(api.id, [api.table]);
  return trace(id, links);
}

/** The same for one column. */
export function traceColumn(ref: Ref, tables: Tables, apis: DataApi[]): Trace {
  const links: Links = new Map();
  for (const table of tables.values()) {
    for (const column of table.columns) links.set(`${table.id}.${column.name}`, column.from);
  }
  for (const api of apis)
    for (const field of api.fields) links.set(`${api.id}.${field}`, [`${api.table}.${field}`]);
  return trace(ref, links);
}

export const columnsIn = (refs: Iterable<Ref>, table: string) =>
  [...refs].filter((ref) => splitRef(ref)[0] === table).map((ref) => splitRef(ref)[1]);

export type Health = 'good' | 'late' | 'stopped' | 'broken' | 'building' | 'unknown';
const LIMIT = { 'Every hour': 2, 'Every day': 26, 'Every week': 170, Once: Infinity };

export function health(table: Table): Health {
  // Also when no row broke a rule, and before the age: the table is not the one that run would have made.
  if (table.lastRun?.stopped) return 'stopped';
  if (table.checks.some((check) => !check.warning && (check.failed ?? 0) > 0)) return 'broken';
  if (table.age === null) return table.requested ? 'building' : 'unknown';
  if (table.changesOnly) return 'unknown';
  return table.layer !== 'source' && table.age > LIMIT[table.refresh] ? 'late' : 'good';
}

/** Something a person has to know before they use a number of this table. */
export const inTrouble = (table: Table) => ['late', 'stopped', 'broken'].includes(health(table));

/** Tables before this one that are in trouble: the reason a number may look wrong. */
export const troubleBefore = (id: string, tables: Tables): Table[] =>
  [...traceTable(id, tables, []).before].flatMap((before) => tables.get(before) ?? []).filter(inTrouble);

/** One column on the way back, as far as lineage knows it. */
export interface Step {
  ref: Ref;
  table: Table;
  column: Table['columns'][number] | undefined;
}

/** The column and everything before it, nearest first. */
export function chainBefore(ref: Ref, tables: Tables): Step[] {
  return [ref, ...traceColumn(ref, tables, []).before].flatMap((item) => {
    const [id, name] = splitRef(item);
    const table = tables.get(id);
    return table ? [{ ref: item, table, column: table.columns.find((column) => column.name === name) }] : [];
  });
}

/** Why nobody can tell where this column comes from; null when we can, also when it starts here. */
export function whyUnknown(table: Table, column: Step['column']): string | null {
  if (column?.unknown) return column.unknown;
  if (table.layer === 'source' || column?.generated || (column?.from.length ?? 0) > 0) return null;
  return table.lineage ?? 'nothing says which column it is made from';
}

/** Tables after this column where a column, or the choice of rows, may use it without us knowing. */
export function mayUse(ref: Ref, tables: Tables): Table[] {
  // A column that nobody named is a copy: it is only in doubt where this one was not followed.
  const followed = new Set([...traceColumn(ref, tables, []).after].map((after) => splitRef(after)[0]));
  return [...traceTable(splitRef(ref)[0], tables, []).after]
    .flatMap((after) => tables.get(after) ?? [])
    .filter(
      (table) =>
        table.lineage ||
        table.rowsUnknown ||
        // What the last run read is no promise: the next one may read a column that is new.
        ((table.columnsUnknown || table.columns.some((column) => column.fromRun)) &&
          !followed.has(table.id)) ||
        table.columns.some((column) => whyUnknown(table, column)),
    );
}

/** The cards of dashboards that use the column, or one that is made from it: each once, under its strongest use. */
export function cardsOf(ref: Ref, tables: Tables): Record<CardUse['use'], CardUse[]> {
  const cards = chainAfter(ref, tables).flatMap((column) => column.cards ?? []);
  const seen = new Set<string>();
  const pick = (use: CardUse['use']) =>
    cards.filter((card) => {
      const key = `${card.dashboard}/${card.name}`;
      return card.use === use && !seen.has(key) && seen.add(key);
    });
  return { shows: pick('shows'), decides: pick('decides'), unknown: pick('unknown') };
}

const chainAfter = (ref: Ref, tables: Tables) =>
  [ref, ...traceColumn(ref, tables, []).after].flatMap((item) => {
    const [id, name] = splitRef(item);
    return tables.get(id)?.columns.find((column) => column.name === name) ?? [];
  });
