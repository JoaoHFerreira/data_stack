export type Layer = 'source' | 'bronze' | 'silver' | 'gold';
export type ColumnType = 'text' | 'number' | 'money' | 'date' | 'share';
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
  /** The type in the files of the lake. */
  stored?: string;
  meaning: string;
  key?: boolean;
  personal?: boolean;
  /** Only its name says so: a proposal, until a person decides. */
  soundsPersonal?: boolean;
  /** Personal, and stored so that nobody can be recognised. */
  masked?: boolean;
  /** The columns it is made from, one step back. */
  from: Ref[];
  /** Written down for this table, but not in its files. */
  missing?: boolean;
  // The rest only comes from the lineage connection.
  /** What was done to the values on the way from `from`, in plain words. */
  how?: string;
  /** The files do not say `from`: the record of the last run does. When that run ended. */
  fromRun?: string;
  /** Why nobody can tell what it is made from. */
  unknown?: string;
  /** It comes from no column: the job adds it, or it counts rows. */
  generated?: boolean;
  /** The cards of dashboards that use it. Only for tables that dashboards read. */
  cards?: CardUse[];
  /** Only lineage knows this column: the table may have more. */
  seenByLineage?: boolean;
}

/** `shows`: a number or a name on the card is made of the column. `decides`: only which ones, or which rows count.
 * `unknown`: nobody can tell; without a dashboard, `name` is a file that cannot be read. */
export interface CardUse {
  dashboard?: string;
  name: string;
  use: 'shows' | 'decides' | 'unknown';
}

export interface Check {
  text: string;
  /** Rows that broke the rule in the last run. Absent: we do not know. */
  failed?: number;
  /** What happens to a row that breaks it. */
  action?: string;
  /** False: rows that broke it in the last run were not taken out. */
  aside?: boolean;
  /** Something to know, not an error: a table is not in trouble because of it. */
  warning?: boolean;
  /** Why some rows are known to break it. */
  reason?: string;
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
export type Operation = 'count' | 'sum' | 'average' | 'shared';
/** `shared`: `column` ends in the name of a number of analytics/metrics, not of a column. */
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

/** A number of analytics/metrics: one definition for everybody who shows it. */
export interface SharedNumber {
  name: string;
  title: string;
  meaning: string;
  /** share, count or amount. */
  unit: string;
  owner: string;
  /** Names of columns of its table. */
  splitBy: string[];
  /** Its file in the repository. */
  file: string;
  /** The heading that defines it, its paragraphs, and the file they are in. */
  rule: { title: string; text: string[]; file: string };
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
  /** It is made from a table, or used by one or by a dashboard, that this person may not see. */
  alsoFrom?: boolean;
  alsoUsedBy?: boolean;
  rules?: Rule[];
  recipe?: Recipe;
  /** Rows of a file somebody uploaded. */
  uploaded?: Row[];
  // The rest only comes from the server (portal/server).
  /** When it is loaded, in words. */
  schedule?: string;
  /** Where it is in the lake. */
  path?: string;
  /** What its files are, as the job that writes them says. */
  format?: 'parquet' | 'delta';
  /** Whether the results of its checks are kept. */
  checksStored?: boolean;
  /** A file with checks could not be read, so nobody can say whether something checks this table. */
  checksUnread?: boolean;
  madeBy?: {
    /** `change_stream`: it follows a database, so it has no runs. */
    kind: 'orchestrator' | 'change_stream';
    pipeline: string;
    engine: string;
    file: string;
    task?: string;
  };
  /** From the orchestrator: the step that makes this table, in the last run. */
  step?: Step;
  sql?: string;
  /** False: nobody has written down what it means yet. */
  described?: boolean;
  /** A table of a source database that no pipeline reads. */
  notBroughtIn?: boolean;
  // From the lake (connections/lake.py).
  lake?: {
    format: 'parquet' | 'delta';
    rows: number | null;
    bytes: number;
    written: string | null;
    /** When all its rows were copied from the company system: a raw and a clean table with the same time hold the
     * same load. Null: not one time, or not known. */
    loaded: string | null;
  };
  /** Why the lake has nothing to say about it, in words. */
  unread?: string;
  /** It follows a database, and is only written when that changes: an old load is not a late one. */
  changesOnly?: boolean;
  // From the quality results (connections/quality.py).
  /** How many days ago there was a result, for the last 14 days. */
  ranDays?: number[];
  /** Days with a warning and no error. Only for checks beside a live table. */
  warnDays?: number[];
  /** Days with a run that was stopped. They are among `badDays`. */
  stoppedDays?: number[];
  /** A gold job rejects no row: `rowsIn` and `rejected` are null. `rowsOut`: the rows it made. */
  lastRun?: {
    at: string;
    rowsIn?: number | null;
    rejected?: number | null;
    rowsOut?: number | null;
    /** The checks run beside a live table: they stop nothing, and count only the wrong rows. */
    beside?: boolean;
    /** They found an error, not only something to know. */
    error?: boolean;
    stopped: boolean;
    /** Why it was stopped. Absent: its result does not show it. */
    why?: 'check' | 'limit' | 'no rows';
  };
  /** Why this table has no results of checks. */
  noResults?: string;
  /** Why lineage has no answer for this table. */
  lineage?: string;
  /** Why it may have more columns than the ones listed. */
  columnsUnknown?: string;
  /** Columns that give no value here, but decide which rows are there. Empty: every row stays. */
  rowDeciders?: { column: Ref; why: string }[];
  /** Why there may be more of them. */
  rowsUnknown?: string[];
  /** From the query engine: what may be asked about this gold table. */
  ask?: Ask;
  /** Why it cannot be asked. */
  noAsk?: string;
  /** From the monitoring tool. Absent: it has no part in watching this table. */
  watch?: Watch;
  /** The dashboards of analytics/dashboards that read this table, from the files. */
  dashboards?: Dashboard[];
  /** The numbers that are defined once, from analytics/metrics. */
  numbers?: SharedNumber[];
  /** A file with a number of this domain could not be read: one may be missing. */
  numbersUnread?: boolean;
}

/** A dashboard that reads a table. `link`: its address in the dataviz tool; null: the tool does not have it; absent: not asked. */
export interface Dashboard {
  name: string;
  link?: string | null;
}

export interface Ask {
  /** Columns that may be added up: its SQL proves it. */
  numbers: string[];
  /** Columns to split and filter by. */
  splits: string[];
  /** Numbers in a currency: never added up over two of them. */
  money: string[];
  /** The numbers of analytics/metrics that may be asked, each with the only columns to split it by. */
  shared?: { name: string; title: string; unit: string; money: boolean; splits: string[] }[];
  /** Those that may not, and why. */
  refused?: { title: string; why: string }[];
}

export interface Watch {
  /** What the monitoring tool cannot tell about this table now. */
  unknown: string[];
  /** A live table: how long a change has waited to reach it. */
  delaySeconds?: number;
  /** A live table: changes that are not written to it yet. */
  waiting?: number;
}

/** An alert that fires, in words. k8s/charts/observability has the rules. */
export interface Alert {
  id: string;
  name: string;
  severity: string;
  since: string;
  means: string;
  todo: string;
  summary: string;
  /** How it is repaired, from the runbook. */
  steps: string[];
  runbook: string;
  /** The tables that the alert names for certain. */
  tables: string[];
}

export interface Monitoring {
  alerts: Alert[];
  /** What cannot be told now, so that no alert about it means nothing. */
  unknown: string[];
  /** This person sees only the alerts about their tables: there can be others. */
  onlyYours?: boolean;
  /** Where a person sees more. */
  dashboards?: { title: string; link: string };
}

/** From the orchestrator. Times are ISO; null when it has not happened. */
export interface Run {
  state: 'waiting' | 'running' | 'done' | 'failed';
  started: string | null;
  ended: string | null;
}
export interface Step extends Omit<Run, 'state'> {
  name: string;
  /** `blocked`: a step before it failed. `retry`: it failed, and waits to try again. */
  state: Run['state'] | 'blocked' | 'retry' | 'skipped';
  tries: number;
  allowed: number;
}
export interface Pipeline {
  id: string;
  paused: boolean;
  /** The last run; null when it has never run. */
  run: Run | null;
  /** How the run before ended, when the last one has not ended. */
  before?: Run['state'];
  /** The steps that failed, and those that wait to try again. */
  failed?: string[];
  retrying?: string[];
  next?: string;
  /** When a run should have started. */
  late?: string;
  /** Why the portal does not know its runs. */
  unknown?: string;
}

export interface Term {
  term: string;
  meaning: string;
  table?: string;
}

/** What a tool is for. A page asks for a kind, and never for a tool: portal/server/src/portal_server/connectors. */
export type Kind =
  | 'files'
  | 'lake'
  | 'quality'
  | 'lineage'
  | 'oltp'
  | 'orchestrator'
  | 'monitoring'
  | 'dataviz'
  | 'query_engine'
  | 'code_host'
  | 'sign_in'
  | 'people';
/** The one who is signed in. With people and roles (`people`) also the id and the roles. */
export interface Person {
  name: string;
  number?: number;
  id?: string;
  roles?: { role: string; domain: string }[];
}
export interface Connection {
  kind: Kind;
  /** The name of the tool, such as Airflow. */
  title: string;
  /** `away`: it should answer and did not. */
  state: 'connected' | 'away';
  /** Why it is away, in words. */
  why?: string;
}
export interface Catalog {
  /** The tools that somebody connected. A kind that is not here is not connected. */
  connections: Connection[];
  /** The commit of the repository that was read. */
  version: string | null;
  tables: Table[];
  terms: Term[];
  /** Files that could not be read. */
  problems: string[];
  /** The source databases, named like `system` of their tables. `away`: why one cannot be read now. */
  databases?: { system: string; away?: string }[];
  /** Their tables that no pipeline reads. */
  sourceTables?: Table[];
  /** From the monitoring tool. */
  monitoring?: Monitoring;
  /** From the orchestrator. */
  pipelines?: Pipeline[];
  /** From analytics/apis, by title. */
  apis?: PublishedApi[];
  /** The teams and the domains that a new table can have. */
  owners: string[];
  domains: string[];
  /** From the code host: what this portal proposed, the newest first. */
  proposals?: Proposal[];
}

/** What the pages send: portal/server/src/portal_server/requests.py. */
interface AskedTable {
  version: 1;
  domain: string;
  /** Small letters, digits and _. */
  name: string;
  /** What one row is. */
  meaning: string;
  owner: string;
}
export interface BringIn extends AskedTable {
  kind: 'bring-in';
  /** The id of the source table. */
  source: string;
  refresh: (typeof REFRESHES)[number];
  /** In UTC, for "Every day". */
  readyBy?: string;
  /** Every column of the table, also those to leave out. */
  columns: { name: string; keep: 'keep' | 'leave out'; personal: boolean; meaning: string }[];
  rules: Rule[];
}
export interface BuildGold extends AskedTable {
  kind: 'build-gold';
  recipe: Recipe;
}
/** A new API: shared numbers of a gold table, for applications. */
export interface GiveData extends AskedTable {
  kind: 'give-data';
  /** The id of the table. */
  table: string;
  title: string;
  numbers: string[];
  splitBy: string[];
  /** Only for the person who reviews it. */
  purpose: string;
}
/** The answer of `POST api/code_host/preview`: what would be proposed, and what is wrong with it. */
export interface Preview {
  title: string;
  files: { path: string; content: string }[];
  problems: string[];
  /** What to know before it is sent. It can be sent all the same. */
  warnings?: string[];
}
/** The answer of `POST api/code_host/propose`. */
export interface Proposal {
  id: string;
  title: string;
  state: 'waiting' | 'accepted' | 'refused';
  /** Where a person finds it, such as the name of a branch. */
  where: string;
  /** ISO time. */
  sent: string;
  files: string[];
  /** What the automatic checks say to one that waits. Nothing: they did not start, or nobody can see them. */
  checks?: 'running' | 'passed' | 'failed' | null;
  link?: string | null;
}

/** One API that is real: a file of analytics/apis. `DataApi` is one of the sample, or its box in the graph. */
export interface PublishedApi {
  id: string;
  /** Its place, such as `commerce/sales`. */
  name: string;
  file: string;
  title: string;
  meaning: string;
  owner: string;
  /** The id of its table, which may be gone when the API has ended. */
  table: string;
  path: string;
  /** The newest first. */
  versions: ApiVersion[];
  /** The columns of the table that it needs, and whether there may be more. */
  columns: string[];
  columnsUnknown?: boolean;
  /** Why it gives no data for now. */
  stopped?: string;
  /** The name of the API to use when this one ends. */
  instead?: string;
  insteadHidden?: boolean;
  /** An address that works, without the computer. */
  example?: string;
}
export interface ApiVersion {
  version: number;
  numbers: { name: string; title: string; meaning?: string; unit?: string }[];
  splitBy: string[];
  /** Both together: when it ends. */
  oldSince?: string;
  lastDay?: string;
  ended: boolean;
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
