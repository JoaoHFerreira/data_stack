import type { SourceTable } from '../samples/sources';
import type { Column, Refresh, Row, Rule, Table } from '../types';

export type Privacy = 'keep' | 'mask' | 'leave out';

export interface PipelineOptions {
  /** Columns to copy, with what to do about personal data. A column that is missing is copied as it is. */
  privacy: Record<string, Privacy>;
  rules: Rule[];
  refresh: Refresh;
  readyBy: string;
  owner: string;
  meaning: string;
}

export const slug = (name: string) =>
  name
    .normalize('NFD')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_|_$/g, '');
export const tableId = (layer: string, name: string) => `${layer}-${name.replaceAll('_', '-')}`;

const PERSONAL = /(^|_)(e?mail|phone|full_name|first_name|last_name|birth|address|passport|tax_id|iban)/;
export const looksPersonal = (name: string) => PERSONAL.test(slug(name));

/** The rules that make sense for these columns. The person only switches them on or off. */
export function suggestRules(columns: Pick<Column, 'name' | 'type' | 'key'>[]): Rule[] {
  return columns.flatMap((column): Rule[] => {
    if (column.key) {
      return [
        { kind: 'unique', column: column.name },
        { kind: 'filled', column: column.name },
      ];
    }
    if (column.type === 'money') return [{ kind: 'not-negative', column: column.name }];
    if (/mail/.test(column.name)) return [{ kind: 'email', column: column.name }];
    return column.type === 'text' ? [{ kind: 'filled', column: column.name }] : [];
  });
}

export const sameRule = (a: Rule, b: Rule) => a.kind === b.kind && a.column === b.column;

export function ruleText(rule: Rule, titleOf: (column: string) => string): string {
  const title = titleOf(rule.column);
  switch (rule.kind) {
    case 'unique':
      return `Each ${title.toLowerCase()} appears once`;
    case 'filled':
      return `${title} is never empty`;
    case 'not-negative':
      return `${title} is never below zero`;
    case 'email':
      return `${title} is a valid address`;
  }
}

/** Splits rows into the ones that pass every rule and the ones each rule sets aside. */
export function applyRules(rows: Row[], rules: Rule[]): { kept: Row[]; aside: number[] } {
  const aside = rules.map(() => 0);
  const seen = rules.map(() => new Set<unknown>());
  const kept = rows.filter((row) => {
    const broken = rules.findIndex((rule, index) => {
      const value = row[rule.column] ?? null;
      if (rule.kind === 'filled') return value === null || value === '';
      if (rule.kind === 'not-negative') return value !== null && Number(value) < 0;
      if (rule.kind === 'email') return value !== null && !/^\S+@\S+\.\S+$/.test(String(value));
      return value !== null && seen[index]?.has(value);
    });
    if (broken >= 0) {
      aside[broken] = (aside[broken] ?? 0) + 1;
      return false;
    }
    rules.forEach((rule, index) => {
      if (rule.kind === 'unique') seen[index]?.add(row[rule.column]);
    });
    return true;
  });
  return { kept, aside };
}

/** What a reader sees in place of a personal value. */
export const maskValue = (value: unknown) => {
  const text = String(value);
  const at = text.indexOf('@');
  return at > 0 ? `${text[0]}•••${text.slice(at)}` : `${text[0]}•••`;
};

export function sourceTable(source: SourceTable, uploaded?: Row[]): Table {
  return {
    id: tableId('source', source.name),
    name: source.name,
    title: source.title,
    layer: 'source',
    domain: source.domain,
    owner: source.owner,
    meaning: source.meaning,
    system: source.system,
    refresh: 'Every hour',
    age: 0,
    checks: [],
    columns: source.columns.map((column) => ({ ...column, from: [] })),
    inputs: [],
    ...(uploaded && { uploaded }),
  };
}

/** The raw and the clean table that a pipeline makes from one source table. */
export function pipelineTables(source: SourceTable, options: PipelineOptions, uploaded?: Row[]): Table[] {
  const { rules, refresh, readyBy, owner, meaning } = options;
  const privacy = (name: string) => options.privacy[name] ?? 'keep';
  const columns = source.columns.filter((column) => privacy(column.name) !== 'leave out');
  const names = new Set(columns.map((column) => column.name));
  const [from, raw, clean] = ['source', 'bronze', 'silver'].map((layer) => tableId(layer, source.name)) as [
    string,
    string,
    string,
  ];
  const copy = (input: string): Column[] =>
    columns.map((column) => {
      const masked = privacy(column.name) === 'mask' ? { masked: true } : {};
      return { ...column, ...masked, from: [`${input}.${column.name}`] };
    });
  const restricted = columns.some((column) => column.personal && privacy(column.name) === 'keep');
  const shared = {
    name: source.name,
    title: source.title,
    domain: source.domain,
    owner,
    refresh,
    age: 4,
    ...(restricted && { restricted }),
    ...(uploaded && { uploaded }),
  };
  const kept = rules.filter((rule) => names.has(rule.column));
  const titleOf = (name: string) => columns.find((column) => column.name === name)?.title ?? name;
  return [
    {
      ...shared,
      id: raw,
      layer: 'bronze',
      meaning: `Exact copy of ${source.title.toLowerCase()} from ${source.system}, kept so that nothing is lost.`,
      checks: [],
      columns: copy(from),
      inputs: [from],
    },
    {
      ...shared,
      id: clean,
      layer: 'silver',
      meaning,
      readyBy,
      checks: kept.map((rule) => ({ text: ruleText(rule, titleOf), failed: 0 })),
      rules: kept,
      columns: copy(raw),
      inputs: [raw],
    },
  ];
}
