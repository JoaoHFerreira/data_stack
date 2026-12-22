import type { DataApi, Ref, Table } from '../types';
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

export type Health = 'good' | 'late' | 'broken' | 'building' | 'unknown';
const LIMIT = { 'Every hour': 2, 'Every day': 26, 'Every week': 170, Once: Infinity };

export function health(table: Table): Health {
  if (table.checks.some((check) => (check.failed ?? 0) > 0)) return 'broken';
  if (table.age === null) return table.requested ? 'building' : 'unknown';
  if (table.changesOnly) return 'unknown';
  return table.layer !== 'source' && table.age > LIMIT[table.refresh] ? 'late' : 'good';
}

/** Tables before this one that are late or broken: the reason a number may look wrong. */
export const troubleBefore = (id: string, tables: Tables): Table[] =>
  [...traceTable(id, tables, []).before]
    .flatMap((before) => tables.get(before) ?? [])
    .filter((table) => ['late', 'broken'].includes(health(table)));
