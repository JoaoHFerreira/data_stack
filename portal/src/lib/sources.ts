import type { SourceTable } from '../samples/sources';
import type { Column, Rule, Table } from '../types';
import type { Tables } from './engine';
import { traceTable } from './lineage';
import { type Privacy, suggestRules } from './pipeline';

/** For a real column nobody knows if it is about a person until somebody says so. */
export type Answer = Privacy | 'not personal';
type SourceColumn = Omit<Column, 'from'>;

/** The tables of the source databases. `name` is the id, because two databases can use the same name. */
export const databaseTables = (tables: Tables): SourceTable[] =>
  [...tables.values()]
    .filter((table) => table.layer === 'source' && table.columns.length > 0)
    .map(({ id, title, system = '', domain, meaning, columns }) => ({
      ...{ name: id, title, system, domain, owner: '', columns },
      // The sentence that the server writes when the database says nothing explains no row.
      meaning: meaning.startsWith('The table ') ? '' : meaning,
    }));

/** Where a source table can be read in the platform: the cleanest copy. Undefined: nobody brought it in. */
export function broughtIn(id: string, tables: Tables): Table | undefined {
  const source = tables.get(id);
  if (!source || source.notBroughtIn) return undefined;
  const after = [...traceTable(id, tables, []).after].flatMap((other) => tables.get(other) ?? []);
  return after.find(({ layer }) => layer === 'silver') ?? after.find(({ layer }) => layer === 'bronze');
}

/** What a person says about a column wins from how its name sounds. */
export const decided = (column: SourceColumn, answer: Answer | undefined): SourceColumn => ({
  ...column,
  personal: answer === 'mask' || answer === 'keep',
});
export const toPrivacy = (answers: Record<string, Answer>): Record<string, Privacy> =>
  Object.fromEntries(
    Object.entries(answers).map(([name, answer]) => [name, answer === 'not personal' ? 'keep' : answer]),
  );

/** The rules for a table whose rows we cannot see. Only a key of one column is unique by itself. */
export function rulesFor(columns: SourceColumn[]): Rule[] {
  const keys = columns.filter((column) => column.key).length;
  return suggestRules(columns).filter((rule) => rule.kind !== 'unique' || keys === 1);
}
/** An empty text is often right, and the names of the columns do not say when. */
export const rulesThatStartOff = (columns: SourceColumn[]): Rule[] => {
  const keys = new Set(columns.filter((column) => column.key).map((column) => column.name));
  return rulesFor(columns).filter((rule) => rule.kind === 'filled' && !keys.has(rule.column));
};

export function findSources(sources: SourceTable[], text: string): SourceTable[] {
  const words = text.toLowerCase().split(/\s+/).filter(Boolean);
  return sources.filter(({ name, title, meaning, columns }) => {
    const all = [name, title, meaning, ...columns.map((column) => `${column.name} ${column.title}`)];
    return words.every((word) => all.join(' ').toLowerCase().includes(word));
  });
}
