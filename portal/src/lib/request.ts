import type { SourceTable } from '../samples/sources';
import type { BringIn, BuildGold, Recipe, Rule, Table } from '../types';
import type { Tables } from './engine';
import { sameRule, slug } from './pipeline';
import { type Answer, rulesFor } from './sources';

/** Where a new table goes, and who answers for it. */
export interface Place {
  domain: string;
  /** Small letters, digits and _. */
  name: string;
  owner: string;
}
type Refresh = BringIn['refresh'];

export interface BringInChoice extends Place {
  meaning: string;
  answers: Record<string, Answer>;
  /** What a person wrote about a column. The others have the words of the database. */
  meanings: Record<string, string>;
  /** The rules that somebody switched off. */
  off: Rule[];
  refresh: Refresh;
  readyBy: string;
}

const LONGEST_NAME = 60;
/** The last part of a name, as the platform writes names: `crm.People` is `people`. */
export const plainName = (name: string) => slug(name.split('.').at(-1) ?? '').slice(0, LONGEST_NAME);

/** What is wrong with the name of a new table, in words. */
export function nameProblem({ name, domain }: Place, layers: Table['layer'][], tables: Tables): string {
  if (!name) return 'Give the table a name.';
  if (!/^[a-z][a-z0-9_]*$/.test(name))
    return 'Start the name with a letter, and use only small letters, digits and _.';
  if (name.length > LONGEST_NAME) return `Use a name of at most ${LONGEST_NAME} letters.`;
  const paths = layers.map((layer) => `${layer}/${domain}/${name}`);
  const taken = [...tables.values()].some(({ path }) => path !== undefined && paths.includes(path));
  return taken ? `There is already a table called ${name} in ${domain}. Choose another name.` : '';
}

/** The columns that a person kept, and the rules that fit them. */
export function keptOf(source: SourceTable, answers: Record<string, Answer>) {
  const kept = source.columns.filter((column) => answers[column.name] !== 'leave out');
  return {
    kept,
    /** Their names sound personal, and nobody said yet if they are. */
    open: kept.filter((column) => column.soundsPersonal && !answers[column.name]),
    suggested: rulesFor(kept),
  };
}

export function bringIn(source: SourceTable, choice: BringInChoice): BringIn {
  const { domain, name, owner, meaning, answers, meanings, off, refresh, readyBy } = choice;
  const rules = keptOf(source, answers).suggested;
  return {
    ...{ version: 1, kind: 'bring-in', source: source.name },
    ...{ domain, name, owner, meaning: meaning.trim(), refresh },
    ...(refresh === 'Every day' && { readyBy }),
    columns: source.columns.map((column) => ({
      name: column.name,
      keep: answers[column.name] === 'leave out' ? 'leave out' : 'keep',
      personal: answers[column.name] === 'keep',
      meaning: (meanings[column.name] ?? column.meaning).trim(),
    })),
    rules: rules.filter((rule) => !off.some((other) => sameRule(other, rule))),
  };
}

export const buildGold = (place: Place, meaning: string, recipe: Recipe): BuildGold => ({
  ...{ version: 1, kind: 'build-gold' },
  ...{ domain: place.domain, name: place.name, owner: place.owner },
  ...{ meaning: meaning.trim(), recipe },
});

/** A gold table is made of clean tables that somebody described, and that a pipeline writes. A live table changes
 * while it is read. */
export const canCombine = (table: Table) =>
  table.layer === 'silver' && table.format === 'parquet' && table.described === true;

/** What a new gold table can be made of. Columns that the platform adds itself say nothing about the business. */
export const cleanTables = (tables: Tables): Tables =>
  new Map(
    [...tables].flatMap(([id, table]) =>
      canCombine(table)
        ? [[id, { ...table, columns: table.columns.filter(({ name }) => !name.startsWith('_')) }]]
        : [],
    ),
  );
