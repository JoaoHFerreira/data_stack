export type Layer = 'source' | 'bronze' | 'silver' | 'gold';
export type ColumnType = 'text' | 'number' | 'money' | 'date';
export type Value = string | number | null;
export type Row = Record<string, Value>;

/** A column of one table, written `table-id.column`. */
export type Ref = string;

export const REFRESHES = ['Every hour', 'Every day', 'Every week'] as const;
/** An uploaded file is loaded once. */
export type Refresh = (typeof REFRESHES)[number] | 'Once';

export interface Column {
  name: string;
  title: string;
  type: ColumnType;
  meaning: string;
  key?: boolean;
  personal?: boolean;
  /** Personal, and stored so that nobody can be recognised. */
  masked?: boolean;
  /** The columns it is made from, one step back. */
  from: Ref[];
}

export interface Check {
  text: string;
  /** Rows that broke the rule in the last run. */
  failed: number;
}

export type Rule =
  | { kind: 'unique'; column: string }
  | { kind: 'filled'; column: string }
  | { kind: 'not-negative'; column: string }
  | { kind: 'email'; column: string };

/** A gold table, as the person described it. Columns are written as in `Ref`. */
export interface Recipe {
  /** The table whose rows are counted. */
  base: string;
  measures: Measure[];
  groups: Group[];
  filters: Filter[];
}
export type Operation = 'count' | 'sum' | 'average';
export interface Measure {
  operation: Operation;
  column?: Ref;
}
export type Period = 'day' | 'week' | 'month';
export interface Group {
  column: Ref;
  by?: Period;
}
export interface Filter {
  column: Ref;
  is: 'is' | 'is not' | 'at least' | 'at most';
  value: string;
}

export interface Table {
  id: string;
  name: string;
  title: string;
  layer: Layer;
  domain: string;
  owner: string;
  meaning: string;
  /** For a source table: the system it lives in. */
  system?: string;
  refresh: Refresh;
  /** The time it is promised for, in UTC. */
  readyBy?: string;
  /** Hours since the last load; null when it has not been built yet. */
  age: number | null;
  /** Personal or sensitive: people ask before they read it. */
  restricted?: boolean;
  requested?: boolean;
  checks: Check[];
  /** How many days ago a check failed, for the last 14 days. */
  badDays?: number[];
  columns: Column[];
  inputs: string[];
  rules?: Rule[];
  recipe?: Recipe;
  /** Rows of a file somebody uploaded. */
  uploaded?: Row[];
}

export interface DataApi {
  id: string;
  name: string;
  title: string;
  table: string;
  fields: string[];
  filters: string[];
  audience: string;
  perMinute: number;
  requested?: boolean;
}

export type RequestKind = 'pipeline' | 'gold' | 'api' | 'table' | 'access';
export const STAGES = ['Sent', 'In review', 'Being built', 'Ready'] as const;
export type Stage = (typeof STAGES)[number];

export interface PortalRequest {
  id: string;
  kind: RequestKind;
  title: string;
  detail: string[];
  /** ISO time. */
  sent: string;
  stage: Stage;
  sample?: boolean;
  /** Checked by the portal before a person looks at it. */
  checks?: { text: string; ok: boolean }[];
  /** For access: the table, and the last day of it. */
  table?: string;
  until?: string;
  /** What will exist when the request is done. */
  tables?: Table[];
  api?: DataApi;
}

export type Role = 'business' | 'analyst' | 'scientist';
